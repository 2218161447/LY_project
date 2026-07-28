from __future__ import annotations

import base64
import binascii
import json
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Iterable

from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    DataModel,
    DataModelVersion,
    ImportBatch,
    ImportError,
    ImportLayer,
    ManagedTable,
    ModelField,
    Workspace,
    utc_now,
)
from app.schemas import DesignerFilterRule
from app.services.database_catalog_service import (
    DatabaseCatalogError,
    SYSTEM_COLUMNS,
    create_empty_target_table,
    create_target_table,
    database_engine,
    drop_created_table,
    get_table_columns,
    mapping_suggestion,
    new_table_plan,
    quote_column,
    quote_identifier,
    schema_fingerprint,
    table_exists,
    table_is_initializable,
    table_is_protected,
    validate_identifier,
    validate_mapping,
)
from app.services.gdb_service import FIELD_ALIASES, SEMANTIC_FIELDS, iter_layer_features
from app.services.dictionary_service import dictionary_value_labels, enrich_columns, value_label_maps
from app.services.field_dictionary_binding_service import sync_table_bindings
from app.services.platform_service import PlatformConflict, PlatformError, PlatformNotFound
from app.services.physical_table_service import list_table_distinct_value_labels


def _get_layer_context(session: Session, layer_id: int) -> tuple[ImportLayer, ImportBatch, Workspace]:
    layer = session.get(ImportLayer, layer_id)
    if layer is None:
        raise PlatformNotFound(f"导入图层不存在: {layer_id}")
    batch = session.get(ImportBatch, layer.batch_id)
    if batch is None:
        raise PlatformNotFound(f"导入批次不存在: {layer.batch_id}")
    workspace = session.get(Workspace, batch.workspace_id)
    if workspace is None or workspace.status == "deleted":
        raise PlatformNotFound(f"资料库不存在: {batch.workspace_id}")
    if not workspace.database_name:
        raise PlatformError("当前资料库尚未绑定真实 MySQL 数据库")
    return layer, batch, workspace


def get_target_mapping_suggestion(
    session: Session,
    *,
    layer_id: int,
    table_name: str,
) -> dict[str, Any]:
    layer, _, workspace = _get_layer_context(session, layer_id)
    try:
        table = validate_identifier(table_name, "数据表名称")
        database = str(workspace.database_name)
        if table_is_initializable(database, table):
            plan = new_table_plan(layer.inspection)
            source_fields = list(layer.inspection.get("fields", []))
            rows = [
                {
                    "target_name": target,
                    "target_type": next(
                        (
                            str(item.get("data_type") or "string")
                            for item in source_fields
                            if item.get("source_name") == source
                        ),
                        str(layer.geometry_type or "geometry"),
                    ),
                    "target_category": "geometry" if source == "__geometry__" else next(
                        (
                            str(item.get("data_type") or "string")
                            for item in source_fields
                            if item.get("source_name") == source
                        ),
                        "string",
                    ),
                    "required": False,
                    "source_name": source,
                    "source_type": "geometry" if source == "__geometry__" else next(
                        (
                            str(item.get("data_type") or "string")
                            for item in source_fields
                            if item.get("source_name") == source
                        ),
                        "string",
                    ),
                    "match_method": "initialize",
                    "compatible": True,
                }
                for target, source in plan["mapping"].items()
            ]
            result = {
                "initializable": True,
                "source_fields": [
                    {
                        "source_name": item["source_name"],
                        "label": item.get("label") or item["source_name"],
                        "data_type": item.get("data_type") or "string",
                    }
                    for item in source_fields
                ],
                "rows": rows,
                "matched": len(rows),
                "missing": 0,
                "required_missing": 0,
                "incompatible": 0,
                "compatible": True,
            }
        else:
            columns = get_table_columns(database, table)
            result = mapping_suggestion(
                list(layer.inspection.get("fields", [])),
                columns,
                source_geometry=layer.geometry_type,
            )
            result["initializable"] = False
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    result.update(
        {
            "layer_id": layer.id,
            "database_name": workspace.database_name,
            "table_name": table,
        }
    )
    return result


def _target_model_code(fingerprint: str) -> str:
    return f"target_{fingerprint[:24]}"


def _ensure_target_model(
    session: Session,
    *,
    database_name: str,
    table_name: str,
    columns: list[dict[str, Any]],
) -> DataModelVersion:
    fingerprint = schema_fingerprint(columns)
    existing = session.scalar(
        select(DataModelVersion)
        .where(
            DataModelVersion.fingerprint == fingerprint,
            DataModelVersion.status == "published",
        )
        .order_by(DataModelVersion.id.desc())
    )
    if existing is not None:
        return existing
    code = _target_model_code(fingerprint)
    model = session.scalar(select(DataModel).where(DataModel.code == code))
    if model is None:
        model = DataModel(
            code=code,
            name=f"{database_name}.{table_name}",
            description="由目标数据表结构自动生成的内部字段白名单",
        )
        session.add(model)
        try:
            session.flush()
        except IntegrityError as exc:
            session.rollback()
            raise PlatformConflict(f"目标表字段白名单创建冲突: {table_name}") from exc
    version = DataModelVersion(
        model_id=model.id,
        version=1,
        fingerprint=fingerprint,
        geometry_type=next(
            (item["data_type"] for item in columns if item["category"] == "geometry"),
            None,
        ),
        source_srid=None,
    )
    session.add(version)
    session.flush()
    ordinal = 0
    for column in columns:
        name = str(column["name"])
        if name.casefold() in SYSTEM_COLUMNS or column["category"] == "geometry":
            continue
        ordinal += 1
        data_type = str(column["category"])
        if data_type not in {"string", "integer", "number", "date", "datetime", "time", "boolean", "binary"}:
            data_type = "string"
        canonical_name = name.upper()
        session.add(
            ModelField(
                model_version_id=version.id,
                source_name=canonical_name if canonical_name in FIELD_ALIASES else name,
                target_name=name,
                label=FIELD_ALIASES.get(canonical_name, name),
                source_type=str(column["column_type"]),
                data_type=data_type,
                ordinal=ordinal,
                nullable=bool(column["nullable"]),
                semantic_key=SEMANTIC_FIELDS.get(canonical_name),
                reportable=data_type != "binary",
            )
        )
    session.flush()
    return version


def configure_target_layer(
    session: Session,
    *,
    layer_id: int,
    target_table: str,
    target_table_mode: str,
    field_mapping: dict[str, str] | None = None,
    geometry_column: str | None = None,
) -> ImportLayer:
    layer, _, workspace = _get_layer_context(session, layer_id)
    try:
        table = validate_identifier(target_table, "数据表名称")
        if target_table_mode == "create":
            if table_exists(str(workspace.database_name), table):
                raise DatabaseCatalogError(f"数据表已经存在: {table}")
            plan = new_table_plan(layer.inspection)
            mapping = dict(plan["mapping"])
            target_geometry = plan["geometry_column"]
        elif target_table_mode == "existing":
            if table_is_protected(str(workspace.database_name), table):
                raise DatabaseCatalogError(f"目标表受只读保护，禁止导入: {table}")
            database = str(workspace.database_name)
            if table_is_initializable(database, table):
                plan = new_table_plan(layer.inspection)
                mapping = dict(plan["mapping"])
                target_geometry = plan["geometry_column"]
                target_table_mode = "initialize"
            else:
                columns = get_table_columns(database, table)
                mapping = dict(field_mapping or {})
                if geometry_column:
                    mapping[geometry_column] = "__geometry__"
                if not mapping:
                    raise DatabaseCatalogError("请至少配对一个来源字段和目标字段")
                mapping = validate_mapping(
                    list(layer.inspection.get("fields", [])),
                    columns,
                    mapping,
                    source_geometry=layer.geometry_type,
                )
                target_geometry = next(
                    (
                        target
                        for target, source in mapping.items()
                        if source == "__geometry__"
                    ),
                    None,
                )
                layer.model_version_id = _ensure_target_model(
                    session,
                    database_name=database,
                    table_name=table,
                    columns=columns,
                ).id
        else:
            raise DatabaseCatalogError("目标表方式必须是 create 或 existing")
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    layer.storage_mode = "target_table"
    layer.target_database = workspace.database_name
    layer.target_table = table
    layer.target_table_mode = target_table_mode
    layer.target_geometry_column = target_geometry
    layer.field_mapping = mapping
    layer.status = "ready"
    layer.error_message = None
    session.flush()
    return layer


def _coerce_value(value: Any, category: str) -> Any:
    if value is None:
        return None
    if category == "string":
        if isinstance(value, (date, datetime, time)):
            return value.isoformat()
        return str(value)
    if category == "integer":
        return int(value)
    if category == "number":
        return float(value)
    if category == "json":
        return json.dumps(value, ensure_ascii=False, default=str)
    if category == "binary":
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value)
        if (
            isinstance(value, dict)
            and value.get("encoding") == "base64"
            and isinstance(value.get("value"), str)
        ):
            try:
                return base64.b64decode(value["value"], validate=True)
            except (binascii.Error, ValueError) as exc:
                raise DatabaseCatalogError("二进制字段的 Base64 内容无效") from exc
        if isinstance(value, str):
            return value.encode("utf-8")
        raise DatabaseCatalogError(f"不支持的二进制字段值类型: {type(value).__name__}")
    return value


def _insert_sql(
    table_name: str,
    columns: list[dict[str, Any]],
    mapping: dict[str, str],
    *,
    source_srid: int | None,
) -> tuple[Any, list[tuple[str, str, str]]]:
    lookup = {str(item["name"]): item for item in columns}
    bindings: list[tuple[str, str, str]] = []
    names = []
    values = []
    for ordinal, (target, source) in enumerate(mapping.items()):
        column = lookup[target]
        parameter = f"value_{ordinal}"
        names.append(quote_column(target))
        if source == "__geometry__":
            # SQLite stores portable OGC WKB directly. Geometry type and SRID
            # remain in platform_import_layers metadata.
            values.append(f":{parameter}")
        else:
            values.append(f":{parameter}")
        bindings.append((parameter, source, str(column["category"])))
    for system_name, parameter in (
        ("_platform_batch_id", "platform_batch_id"),
        ("_source_fid", "platform_source_fid"),
    ):
        if system_name in lookup and system_name not in mapping:
            names.append(quote_column(system_name))
            values.append(f":{parameter}")
    if not names:
        raise DatabaseCatalogError("没有可写入的目标字段")
    statement = text(
        f"INSERT INTO {quote_identifier(table_name, '数据表名称')} "
        f"({', '.join(names)}) VALUES ({', '.join(values)})"
    )
    return statement, bindings


def _table_setup_layers(layers: list[ImportLayer]) -> list[ImportLayer]:
    grouped: dict[str, list[ImportLayer]] = {}
    for layer in layers:
        grouped.setdefault(str(layer.target_table).casefold(), []).append(layer)

    setup_layers = []
    for grouped_layers in grouped.values():
        ddl_layers = [
            layer
            for layer in grouped_layers
            if layer.target_table_mode in {"create", "initialize"}
        ]
        if not ddl_layers:
            continue
        modes = {str(layer.target_table_mode) for layer in grouped_layers}
        if len(modes) != 1:
            raise PlatformError(
                f"同一目标表的建表状态不一致，请重新检查: {grouped_layers[0].target_table}"
            )
        setup_layers.append(ddl_layers[0])
    return setup_layers


def _publish_import_progress(
    session: Session,
    batch: ImportBatch,
    layer: ImportLayer,
    *,
    completed_before_layer: int,
    layer_imported: int,
) -> None:
    layer.imported_features = layer_imported
    batch.imported_features = completed_before_layer + layer_imported
    session.commit()


def import_batch_to_target(
    session: Session,
    batch_id: int,
    *,
    chunk_size: int = 500,
) -> ImportBatch:
    batch = session.get(ImportBatch, batch_id)
    if batch is None or batch.status == "deleted":
        raise PlatformNotFound(f"导入批次不存在: {batch_id}")
    workspace = session.get(Workspace, batch.workspace_id)
    if workspace is None or not workspace.database_name:
        raise PlatformError("资料库尚未绑定目标数据库")
    layers = list(
        session.scalars(
            select(ImportLayer).where(ImportLayer.batch_id == batch.id).order_by(ImportLayer.id)
        )
    )
    if not layers or any(
        layer.status != "ready" or not layer.target_table for layer in layers
    ):
        raise PlatformError("所有图层都必须先选择目标表并完成字段配对")
    setup_layers = _table_setup_layers(layers)

    batch.status = "importing"
    batch.imported_features = 0
    batch.failed_features = 0
    batch.error_message = None
    for layer in layers:
        layer.status = "importing"
        layer.imported_features = 0
        layer.failed_features = 0
        layer.error_message = None
    session.execute(delete(ImportError).where(ImportError.batch_id == batch.id))
    session.commit()

    created_tables: list[str] = []
    initialized_tables: list[str] = []
    total_imported = 0
    database_name = str(workspace.database_name)
    target_connection = None
    transaction = None
    try:
        for layer in setup_layers:
            if layer.target_table_mode == "create":
                create_target_table(
                    database_name,
                    str(layer.target_table),
                    layer.inspection,
                )
                created_tables.append(str(layer.target_table))
            elif layer.target_table_mode == "initialize":
                table_name = str(layer.target_table)
                if not table_is_initializable(database_name, table_name):
                    raise DatabaseCatalogError(f"空白表状态已变化，请重新检查: {table_name}")
                drop_created_table(database_name, table_name)
                initialized_tables.append(table_name)
                create_target_table(
                    database_name,
                    table_name,
                    layer.inspection,
                )

        target_connection = database_engine(database_name).connect()
        transaction = target_connection.begin()
        layer_columns: dict[int, list[dict[str, Any]]] = {}
        for layer in layers:
            columns = get_table_columns(database_name, str(layer.target_table))
            layer_columns[layer.id] = columns
            mapping = validate_mapping(
                list(layer.inspection.get("fields", [])),
                columns,
                dict(layer.field_mapping or {}),
                source_geometry=layer.geometry_type,
            )
            statement, bindings = _insert_sql(
                str(layer.target_table),
                columns,
                mapping,
                source_srid=layer.source_srid,
            )
            buffer = []
            layer_imported = 0
            for feature in iter_layer_features(Path(batch.source_path), layer.source_name):
                parameters = {
                    "platform_batch_id": batch.id,
                    "platform_source_fid": feature.get("source_fid"),
                }
                properties = feature.get("properties") or {}
                for parameter, source, category in bindings:
                    value = (
                        feature.get("geometry_wkb")
                        if source == "__geometry__"
                        else properties.get(source)
                    )
                    try:
                        parameters[parameter] = _coerce_value(value, category)
                    except Exception as exc:
                        raise DatabaseCatalogError(
                            f"图层 {layer.source_name}，FID {feature.get('source_fid')}，"
                            f"字段 {source} 转换失败: {exc}"
                        ) from exc
                buffer.append(parameters)
                if len(buffer) >= chunk_size:
                    target_connection.execute(statement, buffer)
                    layer_imported += len(buffer)
                    buffer.clear()
                    _publish_import_progress(
                        session,
                        batch,
                        layer,
                        completed_before_layer=total_imported,
                        layer_imported=layer_imported,
                    )
            if buffer:
                target_connection.execute(statement, buffer)
                layer_imported += len(buffer)
                _publish_import_progress(
                    session,
                    batch,
                    layer,
                    completed_before_layer=total_imported,
                    layer_imported=layer_imported,
                )
            layer.imported_features = layer_imported
            total_imported += layer_imported

        transaction.commit()
        transaction = None
        for layer in layers:
            columns = layer_columns[layer.id]
            layer.model_version_id = _ensure_target_model(
                session,
                database_name=database_name,
                table_name=str(layer.target_table),
                columns=columns,
            ).id
            sync_table_bindings(
                session,
                database_name=database_name,
                table_name=str(layer.target_table),
                field_mapping=dict(layer.field_mapping or {}),
                source_fields=list(layer.inspection.get("fields", [])),
            )
            layer.status = "completed"
            if layer.target_table_mode == "initialize":
                managed = session.scalar(
                    select(ManagedTable).where(
                        ManagedTable.database_name == database_name,
                        ManagedTable.table_name == str(layer.target_table),
                        ManagedTable.status == "active",
                    )
                )
                if managed is not None:
                    managed.schema_initialized = True
        batch.imported_features = total_imported
        batch.failed_features = 0
        batch.status = "completed"
        batch.completed_at = utc_now()
        session.commit()
        return batch
    except Exception as exc:
        if transaction is not None and transaction.is_active:
            transaction.rollback()
        session.rollback()
        for table_name in reversed(created_tables):
            try:
                drop_created_table(database_name, table_name)
            except Exception:
                pass
        for table_name in reversed(initialized_tables):
            try:
                if table_exists(database_name, table_name):
                    drop_created_table(database_name, table_name)
                create_empty_target_table(database_name, table_name)
            except Exception:
                pass
        batch = session.get(ImportBatch, batch_id)
        if batch is not None:
            batch.status = "failed"
            batch.imported_features = 0
            batch.failed_features = batch.total_features
            batch.error_message = str(exc)
            session.add(
                ImportError(
                    batch_id=batch.id,
                    message=f"整批已回滚: {exc}",
                    details={"database": database_name},
                )
            )
            for layer in session.scalars(
                select(ImportLayer).where(ImportLayer.batch_id == batch.id)
            ):
                layer.status = "failed"
                layer.imported_features = 0
                layer.failed_features = layer.feature_count
                layer.error_message = str(exc)
            session.commit()
        raise PlatformError(f"导入失败，整批数据未写入: {exc}") from exc
    finally:
        if target_connection is not None:
            target_connection.close()


def target_layer_fields(session: Session, layer_id: int) -> list[dict[str, Any]]:
    layer, _, workspace = _get_layer_context(session, layer_id)
    if not layer.target_table:
        raise PlatformError("图层尚未选择目标数据表")
    try:
        columns = enrich_columns(
            get_table_columns(str(workspace.database_name), str(layer.target_table)),
            database_name=str(workspace.database_name),
            table_name=str(layer.target_table),
        )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    return [
        {
            "id": None,
            "source_name": item["name"],
            "target_name": item["name"],
            "label": item.get("label") or item["name"],
            "source_type": item["column_type"],
            "data_type": item["category"],
            "ordinal": item["ordinal"],
            "length": None,
            "precision": None,
            "scale": None,
            "nullable": item["nullable"],
            "semantic_key": None,
            "unit": None,
            "reportable": item["category"] not in {"binary", "geometry"},
            "comment": item.get("comment", ""),
            "description": item.get("description", ""),
            "dictionary_type": item.get("dictionary_type"),
            "dictionary_name": item.get("dictionary_name"),
            "dictionaries": item.get("dictionaries", []),
            "has_value_dictionary": item.get("has_value_dictionary", False),
            "dictionary_candidates": item.get("dictionary_candidates", []),
            "dictionary_binding_status": item.get("dictionary_binding_status", "unmatched"),
            "dictionary_binding_method": item.get("dictionary_binding_method", "none"),
            "dictionary_binding_persisted": item.get("dictionary_binding_persisted", False),
            "dictionary_binding_manual": item.get("dictionary_binding_manual", False),
        }
        for item in columns
        if str(item["name"]).casefold() not in SYSTEM_COLUMNS
        and item["category"] != "geometry"
    ]


def _target_filter_sql(
    rules: list[DesignerFilterRule],
    allowed: set[str],
) -> tuple[list[str], dict[str, Any]]:
    clauses = []
    parameters: dict[str, Any] = {}
    for ordinal, rule in enumerate(rules):
        if rule.field not in allowed:
            raise PlatformError(f"筛选字段不在目标表白名单中: {rule.field}")
        column = quote_column(rule.field)
        key = f"filter_{ordinal}"
        if rule.op == "eq":
            clauses.append(f"{column} = :{key}")
            parameters[key] = rule.value
        elif rule.op == "neq":
            clauses.append(f"{column} <> :{key}")
            parameters[key] = rule.value
        elif rule.op == "starts_with":
            clauses.append(f"CAST({column} AS CHAR) LIKE :{key}")
            parameters[key] = f"{rule.value}%"
        elif rule.op == "not_starts_with":
            clauses.append(f"CAST({column} AS CHAR) NOT LIKE :{key}")
            parameters[key] = f"{rule.value}%"
        elif rule.op == "contains":
            clauses.append(f"CAST({column} AS CHAR) LIKE :{key}")
            parameters[key] = f"%{rule.value}%"
        elif rule.op == "is_null":
            clauses.append(f"{column} IS NULL")
        elif rule.op == "not_null":
            clauses.append(f"{column} IS NOT NULL")
        elif rule.op == "in":
            if not isinstance(rule.value, list) or not rule.value:
                raise PlatformError(f"字段 {rule.field} 的 in 条件必须提供非空数组")
            item_keys = []
            for item_ordinal, value in enumerate(rule.value):
                item_key = f"{key}_{item_ordinal}"
                item_keys.append(f":{item_key}")
                parameters[item_key] = value
            clauses.append(f"{column} IN ({', '.join(item_keys)})")
        else:
            raise PlatformError(f"不支持的筛选条件: {rule.op}")
    return clauses, parameters


def _output_value(value: Any) -> Any:
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        return f"[二进制数据：{len(value)} 字节]"
    return value


def list_target_records(
    session: Session,
    *,
    layer_id: int,
    page: int,
    page_size: int,
    selected_fields: list[str] | None = None,
    filters: list[DesignerFilterRule] | None = None,
) -> dict[str, Any]:
    layer, batch, workspace = _get_layer_context(session, layer_id)
    if not layer.target_table:
        raise PlatformError("图层尚未选择目标数据表")
    columns = enrich_columns(
        get_table_columns(str(workspace.database_name), str(layer.target_table)),
        database_name=str(workspace.database_name),
        table_name=str(layer.target_table),
    )
    lookup = {
        str(item["name"]): item
        for item in columns
        if str(item["name"]).casefold() not in SYSTEM_COLUMNS
        and item["category"] != "geometry"
    }
    names = selected_fields or list(lookup)[:20]
    unknown = sorted(set(names) - set(lookup))
    if unknown:
        raise PlatformError(f"字段不在目标表白名单中: {', '.join(unknown)}")
    clauses, parameters = _target_filter_sql(filters or [], set(lookup))
    column_names = {str(item["name"]) for item in columns}
    if "_platform_batch_id" in column_names:
        clauses.append("`_platform_batch_id` = :platform_batch_id")
        parameters["platform_batch_id"] = batch.id
    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    id_column = (
        "`_platform_id`"
        if "_platform_id" in column_names
        else next((quote_column(item["name"]) for item in columns if item["primary_key"]), "NULL")
    )
    source_column = "`_source_fid`" if "_source_fid" in column_names else "NULL"
    selected_sql = ", ".join(
        f"{quote_column(name)} AS {quote_column(f'_value_{ordinal}')}"
        for ordinal, name in enumerate(names)
    )
    table_sql = quote_identifier(str(layer.target_table), "数据表名称")
    count_statement = text(f"SELECT COUNT(*) FROM {table_sql}{where_sql}")
    select_statement = text(
        f"SELECT {id_column} AS `_record_id`, {source_column} AS `_record_source_fid`"
        f"{', ' if selected_sql else ''}{selected_sql} FROM {table_sql}{where_sql} "
        "LIMIT :limit OFFSET :offset"
    )
    query_parameters = {
        **parameters,
        "limit": page_size,
        "offset": (page - 1) * page_size,
    }
    with database_engine(str(workspace.database_name)).connect() as connection:
        total = int(connection.execute(count_statement, parameters).scalar_one())
        records = connection.execute(select_statement, query_parameters).mappings().all()
    rows = []
    for record in records:
        item = {
            "id": record["_record_id"],
            "source_fid": record["_record_source_fid"],
        }
        for ordinal, name in enumerate(names):
            item[name] = _output_value(record[f"_value_{ordinal}"])
        rows.append(item)
    value_labels = value_label_maps(rows, [lookup[name] for name in names])
    for name in names:
        if name.upper() != "DLBM" and not name.upper().endswith(("DM", "_CODE")):
            continue
        source_labels = list_table_distinct_value_labels(
            str(workspace.database_name),
            str(layer.target_table),
            name,
            values=(row.get(name) for row in rows),
            limit=page_size,
        )
        if source_labels:
            value_labels.setdefault(name, {}).update(source_labels)
    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "fields": [
            {
                "name": name,
                "label": lookup[name].get("label") or name,
                "data_type": lookup[name]["category"],
                "dictionary_type": lookup[name].get("dictionary_type"),
            }
            for name in names
        ],
        "rows": rows,
        "value_labels": value_labels,
        "scope": "batch" if "_platform_batch_id" in column_names else "table",
    }


def list_target_distinct_values(
    session: Session,
    *,
    layer_id: int,
    field_name: str,
    limit: int = 200,
) -> list[Any]:
    layer, batch, workspace = _get_layer_context(session, layer_id)
    columns = enrich_columns(
        get_table_columns(str(workspace.database_name), str(layer.target_table)),
        database_name=str(workspace.database_name),
        table_name=str(layer.target_table),
    )
    names = {str(item["name"]) for item in columns if item["category"] != "geometry"}
    if field_name not in names or field_name.casefold() in SYSTEM_COLUMNS:
        raise PlatformError(f"字段不在目标表白名单中: {field_name}")
    clauses = [f"{quote_column(field_name)} IS NOT NULL"]
    parameters: dict[str, Any] = {"limit": limit}
    if "_platform_batch_id" in names:
        clauses.append("`_platform_batch_id` = :batch_id")
        parameters["batch_id"] = batch.id
    statement = text(
        f"SELECT DISTINCT {quote_column(field_name)} "
        f"FROM {quote_identifier(str(layer.target_table))} "
        f"WHERE {' AND '.join(clauses)} ORDER BY {quote_column(field_name)} LIMIT :limit"
    )
    with database_engine(str(workspace.database_name)).connect() as connection:
        return list(connection.execute(statement, parameters).scalars())


def _display_dictionary_value(value: Any, labels: dict[str, str]) -> Any:
    if value is None:
        return None
    raw = str(value)
    label = labels.get(raw)
    return f"{label}（{raw}）" if label and label != raw else value


def export_target_records(
    session: Session,
    *,
    layer_id: int,
    selected_fields: list[str],
    filters: list[DesignerFilterRule] | None,
    limit: int,
    include_source_fid: bool,
) -> tuple[Iterable[dict[str, Any]], list[dict[str, str]]]:
    layer, batch, workspace = _get_layer_context(session, layer_id)
    columns = enrich_columns(
        get_table_columns(str(workspace.database_name), str(layer.target_table)),
        database_name=str(workspace.database_name),
        table_name=str(layer.target_table),
    )
    lookup = {
        str(item["name"]): item
        for item in columns
        if str(item["name"]).casefold() not in SYSTEM_COLUMNS
        and item["category"] != "geometry"
    }
    unknown = sorted(set(selected_fields) - set(lookup))
    if unknown:
        raise PlatformError(f"字段不在目标表白名单中: {', '.join(unknown)}")
    clauses, parameters = _target_filter_sql(filters or [], set(lookup))
    all_names = {str(item["name"]) for item in columns}
    if "_platform_batch_id" in all_names:
        clauses.append("`_platform_batch_id` = :platform_batch_id")
        parameters["platform_batch_id"] = batch.id
    parameters["limit"] = limit
    label_maps: dict[str, dict[str, str]] = {}
    for name in selected_fields:
        column = lookup[name]
        labels: dict[str, str] = {}
        if column.get("has_value_dictionary"):
            labels.update(
                dictionary_value_labels(
                    name,
                    [],
                    label=str(column.get("label") or name),
                    dictionary_types=[
                        str(item["dict_type"]) for item in column.get("dictionaries", [])
                    ],
                )
            )
        if name.upper() == "DLBM" or name.upper().endswith(("DM", "_CODE")):
            labels.update(
                list_table_distinct_value_labels(
                    str(workspace.database_name),
                    str(layer.target_table),
                    name,
                    limit=max(1000, min(limit, 100000)),
                )
            )
        if labels:
            label_maps[name] = labels
    selected_sql = ", ".join(quote_column(name) for name in selected_fields)
    source_sql = "`_source_fid`, " if include_source_fid and "_source_fid" in all_names else ""
    where_sql = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    statement = text(
        f"SELECT {source_sql}{selected_sql} FROM {quote_identifier(str(layer.target_table))}"
        f"{where_sql} LIMIT :limit"
    )

    def rows() -> Iterable[dict[str, Any]]:
        with database_engine(str(workspace.database_name)).connect() as connection:
            result = connection.execution_options(stream_results=True).execute(statement, parameters)
            for record in result.mappings():
                item = dict(record)
                if "_source_fid" in item:
                    item["source_fid"] = item.pop("_source_fid")
                for name, labels in label_maps.items():
                    if name in item:
                        item[name] = _display_dictionary_value(item[name], labels)
                item = {key: _output_value(value) for key, value in item.items()}
                yield item

    output_columns = []
    if include_source_fid and "_source_fid" in all_names:
        output_columns.append({"key": "source_fid", "label": "源 FID"})
    output_columns.extend(
        {"key": name, "label": lookup[name].get("label") or name}
        for name in selected_fields
    )
    return rows(), output_columns


def iter_target_report_rows(
    session: Session,
    *,
    layer_id: int,
    field_names: set[str],
) -> Iterable[dict[str, Any]]:
    layer, batch, workspace = _get_layer_context(session, layer_id)
    if not layer.target_table:
        raise PlatformError("报表图层尚未绑定目标数据表")
    columns = get_table_columns(str(workspace.database_name), str(layer.target_table))
    lookup = {
        str(item["name"]): item
        for item in columns
        if str(item["name"]).casefold() not in SYSTEM_COLUMNS
        and item["category"] != "geometry"
    }
    unknown = sorted(field_names - set(lookup))
    if unknown:
        raise PlatformError(f"报表字段不在目标表中: {', '.join(unknown)}")
    names = sorted(field_names)
    selected_sql = ", ".join(
        f"{quote_column(name)} AS {quote_column(f'_value_{ordinal}')}"
        for ordinal, name in enumerate(names)
    )
    all_names = {str(item["name"]) for item in columns}
    parameters: dict[str, Any] = {}
    where_sql = ""
    if "_platform_batch_id" in all_names:
        where_sql = " WHERE `_platform_batch_id` = :platform_batch_id"
        parameters["platform_batch_id"] = batch.id
    statement = text(
        f"SELECT {selected_sql} FROM {quote_identifier(str(layer.target_table))}{where_sql}"
    )

    def rows() -> Iterable[dict[str, Any]]:
        with database_engine(str(workspace.database_name)).connect() as connection:
            result = connection.execution_options(stream_results=True).execute(statement, parameters)
            for record in result.mappings():
                yield {
                    name: record[f"_value_{ordinal}"]
                    for ordinal, name in enumerate(names)
                }

    return rows()
