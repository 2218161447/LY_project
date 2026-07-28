from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    DataModel,
    DataModelVersion,
    FeatureRecord,
    FieldDictionaryBinding,
    ImportBatch,
    ImportError,
    ImportLayer,
    ManagedTable,
    ModelField,
    ReportBindingPreset,
    ReportTemplateVersion,
    Workspace,
    utc_now,
)
from app.schemas import DesignerFilterRule
from app.services.gdb_service import GdbError, iter_layer_features
from app.services.database_catalog_service import (
    DatabaseCatalogError,
    create_database as catalog_create_database,
    create_empty_target_table,
    database_is_internal,
    database_exists,
    delete_import_batch_rows,
    drop_database as catalog_drop_database,
    drop_empty_database,
    drop_table as catalog_drop_table,
    rename_empty_database as catalog_rename_empty_database,
    rename_table as catalog_rename_table,
    table_exists,
    table_is_protected,
    validate_identifier,
)


class PlatformError(ValueError):
    pass


class PlatformNotFound(PlatformError):
    pass


class PlatformConflict(PlatformError):
    pass


def _audit(
    session: Session,
    action: str,
    entity_type: str,
    entity_id: int | str | None,
    details: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            action=action,
            entity_type=entity_type,
            entity_id=str(entity_id) if entity_id is not None else None,
            details=details,
        )
    )


def _update_report_source_references(
    session: Session,
    *,
    database_name: str,
    new_database_name: str | None = None,
    table_name: str | None = None,
    new_table_name: str | None = None,
) -> None:
    for version in session.scalars(select(ReportTemplateVersion)):
        config = dict(version.config or {})
        if str(config.get("database_name") or "").casefold() != database_name.casefold():
            continue
        changed = False
        if new_database_name and new_database_name != database_name:
            config["database_name"] = new_database_name
            changed = True
        if (
            table_name
            and new_table_name
            and str(config.get("table_name") or "").casefold() == table_name.casefold()
        ):
            config["table_name"] = new_table_name
            changed = True
        if changed:
            version.config = config


def create_workspace(
    session: Session,
    *,
    code: str,
    name: str,
    description: str | None = None,
    database_action: str = "legacy",
    database_name: str | None = None,
) -> Workspace:
    action = database_action or "legacy"
    if action not in {"legacy", "create", "bind"}:
        raise PlatformError(f"不支持的资料库创建方式: {action}")
    target_database = None
    database_managed = False
    created_database = False
    if action != "legacy":
        if not database_name:
            raise PlatformError("请选择或填写 MySQL 数据库名称")
        try:
            target_database = validate_identifier(database_name, "数据库名称")
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
        if database_is_internal(target_database):
            raise PlatformError("Internal databases cannot be bound as user databases")
        bound = session.scalar(
            select(Workspace).where(
                func.lower(Workspace.database_name) == target_database.casefold(),
                Workspace.status != "deleted",
            )
        )
        if bound is not None:
            raise PlatformConflict(f"数据库已绑定资料库: {bound.name}")
        try:
            if action == "create":
                catalog_create_database(target_database)
                database_managed = True
                created_database = True
            elif not database_exists(target_database):
                raise PlatformError(f"MySQL 数据库不存在: {target_database}")
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
    workspace = Workspace(
        code=code.strip(),
        name=name.strip(),
        description=description,
        database_name=target_database,
        database_managed=database_managed,
    )
    session.add(workspace)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        if created_database and target_database:
            try:
                drop_empty_database(target_database)
            except DatabaseCatalogError:
                pass
        raise PlatformConflict(f"资料库代码已存在: {code}") from exc
    _audit(
        session,
        "workspace.create",
        "workspace",
        workspace.id,
        {
            "code": workspace.code,
            "database_name": workspace.database_name,
            "database_managed": workspace.database_managed,
        },
    )
    session.commit()
    return workspace


def ensure_workspace_for_database(
    session: Session,
    *,
    database_name: str,
    display_name: str | None = None,
    description: str | None = None,
    database_managed: bool | None = None,
) -> Workspace:
    try:
        name = validate_identifier(database_name, "数据库名称")
        if not database_exists(name):
            raise PlatformError(f"MySQL 数据库不存在: {name}")
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    if database_is_internal(name):
        raise PlatformError("Internal databases cannot be bound as user databases")
    workspace = session.scalar(
        select(Workspace)
        .where(
            func.lower(Workspace.database_name) == name.casefold(),
            Workspace.status != "deleted",
        )
        .order_by(Workspace.id)
    )
    if workspace is not None:
        if display_name:
            workspace.name = display_name.strip()
        if description is not None:
            workspace.description = description
        if database_managed is True:
            workspace.database_managed = True
        session.commit()
        return workspace

    deleted_workspace = session.scalar(
        select(Workspace)
        .where(
            func.lower(Workspace.database_name) == name.casefold(),
            Workspace.status == "deleted",
        )
        .order_by(Workspace.id.desc())
    )
    if deleted_workspace is not None:
        deleted_workspace.status = "active"
        deleted_workspace.deleted_at = None
        deleted_workspace.name = (display_name or deleted_workspace.name or name).strip()
        if description is not None:
            deleted_workspace.description = description
        if database_managed is not None:
            deleted_workspace.database_managed = database_managed
        _audit(session, "database.register", "workspace", deleted_workspace.id, {"database": name})
        session.commit()
        return deleted_workspace

    code = name
    if session.scalar(select(Workspace.id).where(Workspace.code == code)) is not None:
        suffix = 2
        while session.scalar(select(Workspace.id).where(Workspace.code == f"{name[:58]}_{suffix}")):
            suffix += 1
        code = f"{name[:58]}_{suffix}"
    workspace = Workspace(
        code=code,
        name=(display_name or name).strip(),
        description=description,
        database_name=name,
        database_managed=bool(database_managed),
    )
    session.add(workspace)
    session.flush()
    _audit(session, "database.register", "workspace", workspace.id, {"database": name})
    session.commit()
    return workspace


def create_database_registration(
    session: Session,
    *,
    database_name: str,
    display_name: str,
    description: str | None = None,
) -> Workspace:
    try:
        name = validate_identifier(database_name, "数据库名称")
        catalog_create_database(name)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    try:
        return ensure_workspace_for_database(
            session,
            database_name=name,
            display_name=display_name,
            description=description,
            database_managed=True,
        )
    except Exception:
        try:
            drop_empty_database(name)
        except DatabaseCatalogError:
            pass
        raise


def update_database_registration(
    session: Session,
    *,
    database_name: str,
    new_database_name: str | None = None,
    display_name: str | None = None,
    description: str | None = None,
    confirmation: str | None = None,
) -> Workspace:
    workspace = ensure_workspace_for_database(session, database_name=database_name)
    try:
        current = validate_identifier(database_name, "当前数据库名称")
        target = validate_identifier(new_database_name or current, "新数据库名称")
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    renamed = target.casefold() != current.casefold()
    if not renamed:
        target = current
    if renamed:
        if database_is_internal(target):
            raise PlatformError(
                f"名称 {target} 已用于系统管理数据库，请换一个数据库名称"
            )
        if str(confirmation or "").casefold() != current.casefold():
            raise PlatformError("修改物理数据库名称前，请确认当前数据库名称")
        conflict = session.scalar(
            select(Workspace.id).where(
                func.lower(Workspace.database_name) == target.casefold(),
                Workspace.id != workspace.id,
            )
        )
        if conflict is not None:
            raise PlatformConflict(f"数据库名称已被系统登记: {target}")
        try:
            catalog_rename_empty_database(current, target)
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
        try:
            session.execute(
                update(Workspace)
                .where(func.lower(Workspace.database_name) == current.casefold())
                .values(database_name=target)
            )
            session.execute(
                update(ManagedTable)
                .where(func.lower(ManagedTable.database_name) == current.casefold())
                .values(database_name=target)
            )
            session.execute(
                update(FieldDictionaryBinding)
                .where(
                    func.lower(FieldDictionaryBinding.database_name) == current.casefold()
                )
                .values(database_name=target)
            )
            session.execute(
                update(ImportLayer)
                .where(func.lower(ImportLayer.target_database) == current.casefold())
                .values(target_database=target)
            )
            session.execute(
                update(ReportBindingPreset)
                .where(
                    func.lower(ReportBindingPreset.database_name) == current.casefold()
                )
                .values(database_name=target)
            )
            for model in session.scalars(
                select(DataModel).where(
                    func.lower(DataModel.name).like(f"{current.casefold()}.%")
                )
            ):
                model.name = f"{target}.{model.name[len(current) + 1:]}"
            _update_report_source_references(
                session,
                database_name=current,
                new_database_name=target,
            )
            workspace.database_name = target
        except Exception:
            session.rollback()
            try:
                catalog_rename_empty_database(target, current)
            except DatabaseCatalogError:
                pass
            raise
    else:
        workspace.database_name = current
    if display_name is not None:
        workspace.name = display_name.strip()
    if description is not None:
        workspace.description = description
    _audit(
        session,
        "database.rename" if renamed else "database.update",
        "workspace",
        workspace.id,
        {"database": current, "new_database": target},
    )
    try:
        session.commit()
    except Exception:
        session.rollback()
        if renamed:
            try:
                catalog_rename_empty_database(target, current)
            except DatabaseCatalogError:
                pass
        raise
    return workspace


def delete_database_registration(
    session: Session,
    *,
    database_name: str,
    confirmation: str,
) -> None:
    try:
        name = validate_identifier(database_name, "数据库名称")
        catalog_drop_database(name, confirmation)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    workspaces = list(session.scalars(select(Workspace).where(Workspace.database_name == name)))
    workspace_ids = [item.id for item in workspaces]
    for workspace in workspaces:
        workspace.status = "deleted"
        workspace.deleted_at = utc_now()
    if workspace_ids:
        batch_ids = list(
            session.scalars(select(ImportBatch.id).where(ImportBatch.workspace_id.in_(workspace_ids)))
        )
        session.execute(
            update(ImportBatch)
            .where(ImportBatch.workspace_id.in_(workspace_ids))
            .values(status="deleted", deleted_at=utc_now(), is_current=False)
        )
        if batch_ids:
            session.execute(
                update(ImportLayer)
                .where(ImportLayer.batch_id.in_(batch_ids))
                .values(status="deleted")
            )
        session.execute(
            update(ManagedTable)
            .where(ManagedTable.workspace_id.in_(workspace_ids))
            .values(status="deleted", deleted_at=utc_now())
        )
    session.execute(
        delete(FieldDictionaryBinding).where(
            FieldDictionaryBinding.database_name == name
        )
    )
    _audit(session, "database.drop", "database", name)
    session.commit()


def create_managed_table(
    session: Session,
    *,
    database_name: str,
    table_name: str,
    display_name: str,
    description: str | None = None,
) -> ManagedTable:
    workspace = ensure_workspace_for_database(session, database_name=database_name)
    try:
        table = validate_identifier(table_name, "数据表名称")
        create_empty_target_table(str(workspace.database_name), table)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    record = session.scalar(
        select(ManagedTable).where(
            ManagedTable.database_name == str(workspace.database_name),
            ManagedTable.table_name == table,
        )
    )
    if record is None:
        record = ManagedTable(
            workspace_id=workspace.id,
            database_name=str(workspace.database_name),
            table_name=table,
            display_name=display_name.strip(),
            description=description,
            schema_initialized=False,
        )
        session.add(record)
    else:
        record.workspace_id = workspace.id
        record.display_name = display_name.strip()
        record.description = description
        record.schema_initialized = False
        record.status = "active"
        record.deleted_at = None
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        try:
            catalog_drop_table(str(workspace.database_name), table, table)
        except DatabaseCatalogError:
            pass
        raise PlatformConflict(f"数据表登记已存在: {table}") from exc
    _audit(session, "table.create", "managed_table", record.id, {"table": table})
    session.commit()
    return record


def managed_table_lookup(session: Session, database_name: str) -> dict[str, ManagedTable]:
    return {
        item.table_name.casefold(): item
        for item in session.scalars(
            select(ManagedTable).where(
                func.lower(ManagedTable.database_name) == database_name.casefold(),
                ManagedTable.status == "active",
            )
        )
    }


def update_managed_table(
    session: Session,
    *,
    database_name: str,
    table_name: str,
    new_table_name: str | None = None,
    display_name: str | None = None,
    description: str | None = None,
    confirmation: str | None = None,
) -> ManagedTable:
    record = session.scalar(
        select(ManagedTable).where(
            func.lower(ManagedTable.database_name) == database_name.casefold(),
            func.lower(ManagedTable.table_name) == table_name.casefold(),
            ManagedTable.status == "active",
        )
    )
    if record is None:
        raise PlatformNotFound(f"托管数据表不存在: {database_name}.{table_name}")
    try:
        database = validate_identifier(database_name, "数据库名称")
        current = validate_identifier(table_name, "当前数据表名称")
        target = validate_identifier(new_table_name or current, "新数据表名称")
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    renamed = target.casefold() != current.casefold()
    if not renamed:
        target = current
    if renamed:
        if str(confirmation or "").casefold() != current.casefold():
            raise PlatformError("修改物理表名称前，请确认当前数据表名称")
        stale = session.scalar(
            select(ManagedTable).where(
                func.lower(ManagedTable.database_name) == database.casefold(),
                func.lower(ManagedTable.table_name) == target.casefold(),
                ManagedTable.id != record.id,
            )
        )
        if stale is not None and stale.status != "deleted":
            raise PlatformConflict(f"数据表名称已被系统登记: {target}")
        try:
            catalog_rename_table(database, current, target)
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
        try:
            if stale is not None:
                session.delete(stale)
            session.execute(
                delete(FieldDictionaryBinding).where(
                    func.lower(FieldDictionaryBinding.database_name) == database.casefold(),
                    func.lower(FieldDictionaryBinding.table_name) == target.casefold(),
                )
            )
            session.execute(
                update(ImportLayer)
                .where(
                    func.lower(ImportLayer.target_database) == database.casefold(),
                    func.lower(ImportLayer.target_table) == current.casefold(),
                )
                .values(target_table=target)
            )
            session.execute(
                update(FieldDictionaryBinding)
                .where(
                    func.lower(FieldDictionaryBinding.database_name) == database.casefold(),
                    func.lower(FieldDictionaryBinding.table_name) == current.casefold(),
                )
                .values(table_name=target)
            )
            session.execute(
                update(ReportBindingPreset)
                .where(
                    func.lower(ReportBindingPreset.database_name) == database.casefold(),
                    func.lower(ReportBindingPreset.table_name) == current.casefold(),
                )
                .values(table_name=target)
            )
            for model in session.scalars(
                select(DataModel).where(
                    func.lower(DataModel.name)
                    == f"{database}.{current}".casefold()
                )
            ):
                model.name = f"{database}.{target}"
            _update_report_source_references(
                session,
                database_name=database,
                table_name=current,
                new_table_name=target,
            )
            record.table_name = target
        except Exception:
            session.rollback()
            try:
                catalog_rename_table(database, target, current)
            except DatabaseCatalogError:
                pass
            raise
    else:
        record.database_name = database
        record.table_name = current
    if display_name is not None:
        record.display_name = display_name.strip()
    if description is not None:
        record.description = description
    _audit(
        session,
        "table.rename" if renamed else "table.update",
        "table",
        f"{database}.{current}",
        {"database": database, "table": current, "new_table": target},
    )
    try:
        session.commit()
    except Exception:
        session.rollback()
        if renamed:
            try:
                catalog_rename_table(database, target, current)
            except DatabaseCatalogError:
                pass
        raise
    return record


def delete_managed_table(
    session: Session,
    *,
    database_name: str,
    table_name: str,
    confirmation: str,
) -> None:
    try:
        database = validate_identifier(database_name, "数据库名称")
        table = validate_identifier(table_name, "数据表名称")
        catalog_drop_table(database, table, confirmation)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    records = list(
        session.scalars(
            select(ManagedTable).where(
                ManagedTable.database_name == database,
                ManagedTable.table_name == table,
            )
        )
    )
    for record in records:
        record.status = "deleted"
        record.deleted_at = utc_now()
    session.execute(
        update(ImportLayer)
        .where(
            ImportLayer.target_database == database,
            ImportLayer.target_table == table,
        )
        .values(status="deleted", error_message="目标数据表已删除")
    )
    session.execute(
        delete(FieldDictionaryBinding).where(
            FieldDictionaryBinding.database_name == database,
            FieldDictionaryBinding.table_name == table,
        )
    )
    _audit(session, "table.drop", "table", f"{database}.{table}")
    session.commit()


def get_workspace(session: Session, workspace_id: int, *, include_deleted: bool = False) -> Workspace:
    statement = select(Workspace).where(Workspace.id == workspace_id)
    if not include_deleted:
        statement = statement.where(Workspace.status != "deleted")
    workspace = session.scalar(statement)
    if workspace is None:
        raise PlatformNotFound(f"资料库不存在: {workspace_id}")
    return workspace


def list_workspaces(session: Session, *, include_deleted: bool = False) -> list[Workspace]:
    statement = select(Workspace)
    if not include_deleted:
        statement = statement.where(Workspace.status != "deleted")
    return list(session.scalars(statement.order_by(Workspace.created_at.desc())))


def update_workspace(
    session: Session,
    workspace_id: int,
    *,
    name: str | None = None,
    description: str | None = None,
    database_action: str | None = None,
    database_name: str | None = None,
) -> Workspace:
    workspace = get_workspace(session, workspace_id)
    if name is not None:
        workspace.name = name.strip()
    if description is not None:
        workspace.description = description
    if database_action is not None or database_name is not None:
        if workspace.database_name:
            raise PlatformConflict("资料库已经绑定数据库，不能直接更换")
        if database_action != "bind" or not database_name:
            raise PlatformError("旧版资料库只能绑定一个已有 MySQL 数据库")
        try:
            target_database = validate_identifier(database_name, "数据库名称")
            if not database_exists(target_database):
                raise PlatformError(f"MySQL 数据库不存在: {target_database}")
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
        bound = session.scalar(
            select(Workspace).where(
                Workspace.database_name == target_database,
                Workspace.status != "deleted",
                Workspace.id != workspace.id,
            )
        )
        if bound is not None:
            raise PlatformConflict(f"数据库已绑定资料库: {bound.name}")
        workspace.database_name = target_database
        workspace.database_managed = False
    _audit(session, "workspace.update", "workspace", workspace.id)
    session.commit()
    return workspace


def delete_workspace(session: Session, workspace_id: int) -> Workspace:
    workspace = get_workspace(session, workspace_id)
    workspace.status = "deleted"
    workspace.deleted_at = utc_now()
    session.execute(
        update(ImportBatch)
        .where(
            ImportBatch.workspace_id == workspace.id,
            ImportBatch.status.notin_(["deleted", "purged"]),
        )
        .values(status="deleted", deleted_at=utc_now(), is_current=False)
    )
    _audit(session, "workspace.delete", "workspace", workspace.id)
    session.commit()
    return workspace


def create_batch_from_inspection(
    session: Session,
    *,
    workspace_id: int,
    name: str,
    stage_code: str,
    data_period: date | None,
    source_file_name: str,
    source_path: Path,
    sha256: str,
    inspection: dict[str, Any],
    target_table: str | None = None,
) -> ImportBatch:
    workspace = get_workspace(session, workspace_id)
    validated_target_table = None
    if workspace.database_name:
        if not target_table:
            raise PlatformError("请先选择一张目标数据表，再上传检查数据")
        try:
            validated_target_table = validate_identifier(target_table, "数据表名称")
            if not table_exists(str(workspace.database_name), validated_target_table):
                raise PlatformError(f"目标数据表不存在: {validated_target_table}")
            if table_is_protected(str(workspace.database_name), validated_target_table):
                raise PlatformError(f"系统保护表不能作为导入目标: {validated_target_table}")
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
    batch = ImportBatch(
        workspace_id=workspace_id,
        name=name.strip(),
        stage_code=stage_code.strip() or "current",
        data_period=data_period,
        status="inspected",
        source_file_name=source_file_name,
        source_path=str(source_path),
        sha256=sha256,
        schema_fingerprint=inspection["fingerprint"],
        total_features=sum(int(item["feature_count"]) for item in inspection["layers"]),
    )
    session.add(batch)
    session.flush()

    requires_mapping = False
    for layer_info in inspection["layers"]:
        exact_version = None
        if not workspace.database_name:
            exact_version = session.scalar(
                select(DataModelVersion)
                .where(
                    DataModelVersion.fingerprint == layer_info["fingerprint"],
                    DataModelVersion.status == "published",
                )
                .order_by(DataModelVersion.id.desc())
            )
        layer = ImportLayer(
            batch_id=batch.id,
            model_version_id=exact_version.id if exact_version else None,
            source_name=layer_info["name"],
            geometry_type=layer_info.get("geometry_type"),
            source_srid=layer_info.get("srid"),
            feature_count=layer_info["feature_count"],
            fingerprint=layer_info["fingerprint"],
            status="ready" if exact_version else "mapping_required",
            inspection=layer_info,
            storage_mode="target_table" if workspace.database_name else "legacy",
            target_database=workspace.database_name,
            target_table=validated_target_table,
            target_table_mode="existing" if validated_target_table else None,
        )
        session.add(layer)
        if exact_version is None:
            requires_mapping = True

    batch.status = "mapping_required" if requires_mapping else "ready"
    _audit(
        session,
        "import.inspect",
        "import_batch",
        batch.id,
        {"layers": len(inspection["layers"]), "target_table": validated_target_table},
    )
    session.commit()
    return batch


def get_batch(session: Session, batch_id: int, *, include_deleted: bool = False) -> ImportBatch:
    statement = select(ImportBatch).where(ImportBatch.id == batch_id)
    if not include_deleted:
        statement = statement.where(ImportBatch.status.notin_(["deleted", "purged"]))
    batch = session.scalar(statement)
    if batch is None:
        raise PlatformNotFound(f"导入批次不存在: {batch_id}")
    return batch


def list_batches(
    session: Session,
    workspace_id: int,
    *,
    include_deleted: bool = False,
) -> list[ImportBatch]:
    get_workspace(session, workspace_id)
    statement = select(ImportBatch).where(ImportBatch.workspace_id == workspace_id)
    if not include_deleted:
        statement = statement.where(ImportBatch.status.notin_(["deleted", "purged"]))
    return list(
        session.scalars(
            statement.order_by(ImportBatch.created_at.desc())
        )
    )


def get_batch_layers(session: Session, batch_id: int) -> list[ImportLayer]:
    get_batch(session, batch_id, include_deleted=True)
    return list(
        session.scalars(
            select(ImportLayer).where(ImportLayer.batch_id == batch_id).order_by(ImportLayer.id)
        )
    )


def create_model_from_layer(
    session: Session,
    *,
    code: str,
    name: str,
    layer: ImportLayer,
    description: str | None = None,
) -> DataModelVersion:
    existing = session.scalar(select(DataModel).where(DataModel.code == code.strip()))
    if existing is not None:
        raise PlatformConflict(f"数据类型代码已存在: {code}")
    model = DataModel(code=code.strip(), name=name.strip(), description=description)
    session.add(model)
    session.flush()
    version = DataModelVersion(
        model_id=model.id,
        version=1,
        fingerprint=layer.fingerprint,
        geometry_type=layer.geometry_type,
        source_srid=layer.source_srid,
    )
    session.add(version)
    session.flush()
    for item in layer.inspection.get("fields", []):
        session.add(
            ModelField(
                model_version_id=version.id,
                source_name=item["source_name"],
                target_name=item["target_name"],
                label=item.get("label") or item["source_name"],
                source_type=item["source_type"],
                data_type=item["data_type"],
                ordinal=item["ordinal"],
                length=item.get("length"),
                precision=item.get("precision"),
                scale=item.get("scale"),
                nullable=item.get("nullable", True),
                semantic_key=item.get("semantic_key"),
            )
        )
    layer.model_version_id = version.id
    layer.status = "ready"
    _audit(session, "data_model.create", "data_model", model.id, {"version_id": version.id})
    session.flush()
    return version


def list_data_models(session: Session) -> list[dict[str, Any]]:
    rows = session.execute(
        select(DataModel, DataModelVersion)
        .join(DataModelVersion, DataModelVersion.model_id == DataModel.id)
        .where(DataModel.status == "active", DataModelVersion.status == "published")
        .order_by(DataModel.name, DataModelVersion.version.desc())
    ).all()
    return [
        {
            "id": model.id,
            "code": model.code,
            "name": model.name,
            "description": model.description,
            "version_id": version.id,
            "version": version.version,
            "fingerprint": version.fingerprint,
            "geometry_type": version.geometry_type,
            "source_srid": version.source_srid,
        }
        for model, version in rows
    ]


def get_model_fields(session: Session, model_version_id: int) -> list[ModelField]:
    version = session.get(DataModelVersion, model_version_id)
    if version is None:
        raise PlatformNotFound(f"数据模型版本不存在: {model_version_id}")
    return list(
        session.scalars(
            select(ModelField)
            .where(ModelField.model_version_id == model_version_id)
            .order_by(ModelField.ordinal)
        )
    )


def configure_layer(
    session: Session,
    *,
    layer_id: int,
    model_version_id: int | None = None,
    create_model_code: str | None = None,
    create_model_name: str | None = None,
    field_mapping: dict[str, str] | None = None,
) -> ImportLayer:
    layer = session.get(ImportLayer, layer_id)
    if layer is None:
        raise PlatformNotFound(f"导入图层不存在: {layer_id}")
    if create_model_code:
        if not create_model_name:
            raise PlatformError("创建数据类型时必须填写名称")
        create_model_from_layer(
            session,
            code=create_model_code,
            name=create_model_name,
            layer=layer,
        )
    elif model_version_id is not None:
        get_model_fields(session, model_version_id)
        layer.model_version_id = model_version_id
        layer.status = "ready"
    if layer.model_version_id is None:
        raise PlatformError(f"图层 {layer.source_name} 尚未绑定数据类型")

    fields = get_model_fields(session, layer.model_version_id)
    source_fields = {
        item["source_name"] for item in layer.inspection.get("fields", [])
    }
    mapping = dict(field_mapping or {})
    for field in fields:
        source_name = mapping.get(field.target_name, field.source_name)
        if source_name not in source_fields:
            if not field.nullable:
                raise PlatformError(
                    f"字段 {field.label} 缺少来源映射: {field.target_name}"
                )
            continue
        mapping[field.target_name] = source_name
    layer.field_mapping = mapping
    layer.status = "ready"
    session.flush()
    return layer


def suggest_field_mapping(
    session: Session,
    *,
    layer_id: int,
    model_version_id: int,
) -> dict[str, Any]:
    layer = session.get(ImportLayer, layer_id)
    if layer is None:
        raise PlatformNotFound(f"导入图层不存在: {layer_id}")
    model_fields = get_model_fields(session, model_version_id)
    source_fields = list(layer.inspection.get("fields", []))
    by_source_name = {str(item["source_name"]).casefold(): item for item in source_fields}
    by_target_name = {str(item["target_name"]).casefold(): item for item in source_fields}
    by_semantic: dict[str, list[dict[str, Any]]] = {}
    for item in source_fields:
        semantic_key = item.get("semantic_key")
        if semantic_key:
            by_semantic.setdefault(str(semantic_key), []).append(item)

    rows = []
    matched = 0
    required_missing = 0
    for field in model_fields:
        candidate = by_source_name.get(field.source_name.casefold())
        method = "source_name" if candidate else None
        if candidate is None:
            candidate = by_target_name.get(field.target_name.casefold())
            method = "target_name" if candidate else None
        if candidate is None and field.semantic_key:
            semantic_candidates = by_semantic.get(field.semantic_key, [])
            if len(semantic_candidates) == 1:
                candidate = semantic_candidates[0]
                method = "semantic_key"
        source_name = candidate["source_name"] if candidate else None
        if source_name:
            matched += 1
        elif not field.nullable:
            required_missing += 1
        rows.append(
            {
                "target_name": field.target_name,
                "target_label": field.label,
                "target_type": field.data_type,
                "required": not field.nullable,
                "source_name": source_name,
                "match_method": method,
            }
        )
    return {
        "layer_id": layer.id,
        "model_version_id": model_version_id,
        "source_fields": [
            {
                "source_name": item["source_name"],
                "label": item.get("label") or item["source_name"],
                "data_type": item.get("data_type"),
            }
            for item in source_fields
        ],
        "rows": rows,
        "matched": matched,
        "missing": len(rows) - matched,
        "required_missing": required_missing,
        "compatible": required_missing == 0,
    }


def import_batch(session: Session, batch_id: int, *, chunk_size: int = 100) -> ImportBatch:
    batch = get_batch(session, batch_id)
    layers = get_batch_layers(session, batch.id)
    if not layers:
        raise PlatformError("导入批次没有图层")
    if any(layer.model_version_id is None for layer in layers):
        raise PlatformError("所有图层都必须先绑定数据类型")

    session.execute(delete(FeatureRecord).where(FeatureRecord.batch_id == batch.id))
    session.execute(delete(ImportError).where(ImportError.batch_id == batch.id))
    batch.status = "importing"
    batch.imported_features = 0
    batch.failed_features = 0
    batch.error_message = None
    session.commit()

    total_imported = 0
    total_failed = 0
    try:
        for layer in layers:
            layer.status = "importing"
            layer.imported_features = 0
            layer.failed_features = 0
            fields = get_model_fields(session, int(layer.model_version_id))
            mapping = layer.field_mapping or {
                field.target_name: field.source_name for field in fields
            }
            buffer: list[dict[str, Any]] = []
            layer_imported = 0
            layer_failed = 0
            for feature in iter_layer_features(Path(batch.source_path), layer.source_name):
                try:
                    source_properties = feature["properties"]
                    properties = {
                        field.target_name: source_properties.get(mapping.get(field.target_name, field.source_name))
                        for field in fields
                    }
                    buffer.append(
                        {
                            "workspace_id": batch.workspace_id,
                            "batch_id": batch.id,
                            "layer_id": layer.id,
                            "model_version_id": layer.model_version_id,
                            "source_fid": feature["source_fid"],
                            "properties": properties,
                            "geometry_wkb": feature["geometry_wkb"],
                            "source_srid": layer.source_srid,
                            "created_at": utc_now(),
                        }
                    )
                    if len(buffer) >= chunk_size:
                        session.execute(insert(FeatureRecord), buffer)
                        layer_imported += len(buffer)
                        buffer.clear()
                        session.execute(
                            update(ImportLayer)
                            .where(ImportLayer.id == layer.id)
                            .values(imported_features=layer_imported, failed_features=layer_failed)
                        )
                        session.execute(
                            update(ImportBatch)
                            .where(ImportBatch.id == batch.id)
                            .values(
                                imported_features=total_imported + layer_imported,
                                failed_features=total_failed + layer_failed,
                            )
                        )
                        session.commit()
                except Exception as exc:
                    session.rollback()
                    layer_failed += 1
                    session.add(
                        ImportError(
                            batch_id=batch.id,
                            layer_id=layer.id,
                            source_fid=feature.get("source_fid"),
                            message=str(exc),
                        )
                    )
                    session.commit()
            if buffer:
                session.execute(insert(FeatureRecord), buffer)
                layer_imported += len(buffer)
                session.execute(
                    update(ImportLayer)
                    .where(ImportLayer.id == layer.id)
                    .values(imported_features=layer_imported, failed_features=layer_failed)
                )
                session.execute(
                    update(ImportBatch)
                    .where(ImportBatch.id == batch.id)
                    .values(
                        imported_features=total_imported + layer_imported,
                        failed_features=total_failed + layer_failed,
                    )
                )
                session.commit()
            layer.imported_features = layer_imported
            layer.failed_features = layer_failed
            layer.status = "completed_with_errors" if layer_failed else "completed"
            total_imported += layer_imported
            total_failed += layer_failed
            session.commit()

        batch = get_batch(session, batch.id)
        batch.imported_features = total_imported
        batch.failed_features = total_failed
        batch.status = "completed_with_errors" if total_failed else "completed"
        batch.completed_at = utc_now()
        _audit(
            session,
            "import.complete",
            "import_batch",
            batch.id,
            {"imported": total_imported, "failed": total_failed},
        )
        session.commit()
        return batch
    except Exception as exc:
        session.rollback()
        batch = session.get(ImportBatch, batch_id)
        if batch is not None:
            batch.status = "failed"
            batch.error_message = str(exc)
            batch.failed_features = total_failed
            session.commit()
        raise PlatformError(f"导入失败: {exc}") from exc


def set_current_batch(session: Session, batch_id: int) -> ImportBatch:
    batch = get_batch(session, batch_id)
    if batch.status not in {"completed", "completed_with_errors"}:
        raise PlatformError("只有已完成的批次可以设为当前数据")
    session.execute(
        update(ImportBatch)
        .where(ImportBatch.workspace_id == batch.workspace_id)
        .values(is_current=False)
    )
    batch.is_current = True
    _audit(session, "import.set_current", "import_batch", batch.id)
    session.commit()
    return batch


def delete_batch(session: Session, batch_id: int) -> ImportBatch:
    batch = get_batch(session, batch_id)
    batch.status = "deleted"
    batch.deleted_at = utc_now()
    batch.is_current = False
    _audit(session, "import.delete", "import_batch", batch.id)
    session.commit()
    return batch


def purge_batch_data(
    session: Session,
    batch_id: int,
    *,
    confirmation: str,
) -> dict[str, Any]:
    batch = get_batch(session, batch_id, include_deleted=True)
    if confirmation != batch.name:
        raise PlatformError("确认名称与导入批次名称不一致")
    if batch.status == "purged":
        raise PlatformError("该导入批次的数据已经彻底清除")
    if batch.status in {"queued", "importing"}:
        raise PlatformError("导入任务运行期间不能清除数据")

    layers = list(
        session.scalars(select(ImportLayer).where(ImportLayer.batch_id == batch.id))
    )
    targets: dict[str, list[str]] = {}
    for layer in layers:
        if not layer.target_database or not layer.target_table:
            continue
        targets.setdefault(str(layer.target_database), []).append(str(layer.target_table))

    table_results: list[dict[str, Any]] = []
    try:
        for database_name, table_names in targets.items():
            table_results.extend(
                delete_import_batch_rows(database_name, table_names, batch.id)
            )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc

    legacy_result = session.execute(
        delete(FeatureRecord).where(FeatureRecord.batch_id == batch.id)
    )
    session.execute(delete(ImportError).where(ImportError.batch_id == batch.id))
    for layer in layers:
        layer.status = "purged"
        layer.imported_features = 0
        layer.failed_features = 0
        layer.error_message = None

    physical_rows = sum(int(item["deleted_rows"]) for item in table_results)
    legacy_rows = max(0, int(legacy_result.rowcount or 0))
    batch.status = "purged"
    batch.imported_features = 0
    batch.failed_features = 0
    batch.is_current = False
    batch.deleted_at = utc_now()
    batch.error_message = None
    details = {
        "physical_rows": physical_rows,
        "legacy_rows": legacy_rows,
        "deleted_rows": physical_rows + legacy_rows,
        "tables": table_results,
    }
    _audit(session, "import.purge", "import_batch", batch.id, details)
    session.commit()
    return {"batch": batch, **details}


def list_records(
    session: Session,
    *,
    layer_id: int,
    page: int,
    page_size: int,
    selected_fields: list[str] | None = None,
    filters: list[DesignerFilterRule] | None = None,
) -> dict[str, Any]:
    layer = session.get(ImportLayer, layer_id)
    if layer is None:
        raise PlatformNotFound(f"导入图层不存在: {layer_id}")
    if layer.model_version_id is None:
        raise PlatformError("图层尚未绑定数据模型")
    fields = get_model_fields(session, layer.model_version_id)
    field_lookup = {field.target_name: field for field in fields}
    names = selected_fields or [field.target_name for field in fields]
    unknown = sorted(set(names) - set(field_lookup))
    if unknown:
        raise PlatformError(f"字段不在模型白名单中: {', '.join(unknown)}")
    rules = filters or []
    filter_unknown = sorted({rule.field for rule in rules} - set(field_lookup))
    if filter_unknown:
        raise PlatformError(f"筛选字段不在模型白名单中: {', '.join(filter_unknown)}")
    conditions = [FeatureRecord.layer_id == layer_id]
    for rule in rules:
        expression = FeatureRecord.properties[rule.field].as_string()
        if rule.op == "eq":
            condition = expression == str(rule.value)
        elif rule.op == "neq":
            condition = expression != str(rule.value)
        elif rule.op == "in":
            if not isinstance(rule.value, list):
                raise PlatformError(f"字段 {rule.field} 的 in 条件必须提供数组")
            condition = expression.in_([str(item) for item in rule.value])
        elif rule.op == "starts_with":
            condition = expression.startswith(str(rule.value), autoescape=True)
        elif rule.op == "not_starts_with":
            condition = ~expression.startswith(str(rule.value), autoescape=True)
        elif rule.op == "contains":
            condition = expression.contains(str(rule.value), autoescape=True)
        elif rule.op == "is_null":
            condition = expression.is_(None)
        elif rule.op == "not_null":
            condition = expression.is_not(None)
        else:
            raise PlatformError(f"不支持的筛选操作: {rule.op}")
        if rule.op not in {"is_null", "not_null"} and rule.value is None:
            raise PlatformError(f"筛选条件 {rule.field} 缺少值")
        conditions.append(condition)
    total = session.scalar(
        select(func.count()).select_from(FeatureRecord).where(*conditions)
    ) or 0
    records = session.scalars(
        select(FeatureRecord)
        .where(*conditions)
        .order_by(FeatureRecord.id)
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = []
    for record in records:
        row = {"id": record.id, "source_fid": record.source_fid}
        row.update({name: (record.properties or {}).get(name) for name in names})
        rows.append(row)
    return {
        "page": page,
        "page_size": page_size,
        "total": total,
        "fields": [
            {
                "name": name,
                "label": field_lookup[name].label,
                "data_type": field_lookup[name].data_type,
                "semantic_key": field_lookup[name].semantic_key,
            }
            for name in names
        ],
        "rows": rows,
    }


def export_layer_records(
    session: Session,
    *,
    layer_id: int,
    selected_fields: list[str],
    filters: list[DesignerFilterRule] | None = None,
    limit: int = 50000,
    include_source_fid: bool = True,
) -> tuple[Iterable[dict[str, Any]], list[dict[str, str]]]:
    if limit < 1 or limit > 100000:
        raise PlatformError("明细导出条数必须在 1 到 100000 之间")
    layer = session.get(ImportLayer, layer_id)
    if layer is None or layer.model_version_id is None:
        raise PlatformNotFound(f"图层不存在或未绑定模型: {layer_id}")
    field_lookup = {
        field.target_name: field for field in get_model_fields(session, layer.model_version_id)
    }
    unknown = sorted(set(selected_fields) - set(field_lookup))
    if unknown:
        raise PlatformError(f"字段不在模型白名单中: {', '.join(unknown)}")
    rules = filters or []
    filter_unknown = sorted({rule.field for rule in rules} - set(field_lookup))
    if filter_unknown:
        raise PlatformError(f"筛选字段不在模型白名单中: {', '.join(filter_unknown)}")

    conditions = [FeatureRecord.layer_id == layer_id]
    for rule in rules:
        expression = FeatureRecord.properties[rule.field].as_string()
        if rule.op == "eq":
            condition = expression == str(rule.value)
        elif rule.op == "neq":
            condition = expression != str(rule.value)
        elif rule.op == "in":
            if not isinstance(rule.value, list):
                raise PlatformError(f"字段 {rule.field} 的 in 条件必须提供数组")
            condition = expression.in_([str(item) for item in rule.value])
        elif rule.op == "starts_with":
            condition = expression.startswith(str(rule.value), autoescape=True)
        elif rule.op == "not_starts_with":
            condition = ~expression.startswith(str(rule.value), autoescape=True)
        elif rule.op == "contains":
            condition = expression.contains(str(rule.value), autoescape=True)
        elif rule.op == "is_null":
            condition = expression.is_(None)
        elif rule.op == "not_null":
            condition = expression.is_not(None)
        else:
            raise PlatformError(f"不支持的筛选操作: {rule.op}")
        if rule.op not in {"is_null", "not_null"} and rule.value is None:
            raise PlatformError(f"筛选条件 {rule.field} 缺少值")
        conditions.append(condition)

    expressions = []
    if include_source_fid:
        expressions.append(FeatureRecord.source_fid.label("source_fid"))
    for name in selected_fields:
        field = field_lookup[name]
        property_expression = FeatureRecord.properties[name]
        if field.data_type == "integer":
            property_expression = property_expression.as_integer()
        elif field.data_type == "number":
            property_expression = property_expression.as_float()
        elif field.data_type == "boolean":
            property_expression = property_expression.as_boolean()
        else:
            property_expression = property_expression.as_string()
        expressions.append(property_expression.label(name))
    statement = (
        select(*expressions)
        .where(*conditions)
        .order_by(FeatureRecord.id)
        .limit(limit)
        .execution_options(yield_per=1000)
    )

    def iter_rows() -> Iterable[dict[str, Any]]:
        for row in session.execute(statement).mappings():
            yield dict(row)

    columns: list[dict[str, str]] = []
    if include_source_fid:
        columns.append({"key": "source_fid", "label": "源 FID"})
    columns.extend(
        {"key": name, "label": field_lookup[name].label} for name in selected_fields
    )
    return iter_rows(), columns


def list_distinct_values(
    session: Session,
    *,
    layer_id: int,
    field_name: str,
    limit: int = 200,
) -> list[Any]:
    layer = session.get(ImportLayer, layer_id)
    if layer is None or layer.model_version_id is None:
        raise PlatformNotFound(f"导入图层不存在或未绑定模型: {layer_id}")
    allowed = {field.target_name for field in get_model_fields(session, layer.model_version_id)}
    if field_name not in allowed:
        raise PlatformError(f"字段不在模型白名单中: {field_name}")
    expression = FeatureRecord.properties[field_name].as_string()
    values = session.scalars(
        select(expression)
        .where(FeatureRecord.layer_id == layer_id, expression.is_not(None))
        .distinct()
        .order_by(expression)
        .limit(limit)
    )
    return list(values)
