from __future__ import annotations

import hashlib
import re
from functools import lru_cache
from collections.abc import Iterable
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.settings import settings
from app.database import engine as sqlite_engine


SYSTEM_DATABASES = {"information_schema", "mysql", "performance_schema", "sys"}
PLATFORM_TABLE_PREFIX = "platform_"
IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
SPATIAL_TYPES = {
    "geometry",
    "point",
    "linestring",
    "polygon",
    "multipoint",
    "multilinestring",
    "multipolygon",
    "geometrycollection",
}
SYSTEM_COLUMNS = {"_platform_id", "_platform_batch_id", "_source_fid"}


class DatabaseCatalogError(ValueError):
    pass


def internal_database_names() -> set[str]:
    return set(SYSTEM_DATABASES)


def database_is_internal(database_name: str) -> bool:
    return str(database_name).casefold() in internal_database_names()


def validate_identifier(value: str, label: str = "标识符") -> str:
    normalized = str(value or "").strip()
    if not IDENTIFIER_PATTERN.fullmatch(normalized):
        raise DatabaseCatalogError(
            f"{label}只能包含英文字母、数字和下划线，且不能以数字开头"
        )
    if normalized.casefold().startswith("sqlite_"):
        raise DatabaseCatalogError(f"{label}不能使用 SQLite 保留前缀 sqlite_")
    return normalized


def quote_identifier(value: str, label: str = "标识符") -> str:
    return f"`{validate_identifier(value, label)}`"


def quote_column(value: str) -> str:
    if not value or len(value) > 64 or "\x00" in value:
        raise DatabaseCatalogError("数据库字段名无效")
    return f"`{value.replace('`', '``')}`"


@lru_cache(maxsize=32)
def database_engine(database_name: str) -> Engine:
    validate_identifier(database_name, "数据集名称")
    return sqlite_engine


@lru_cache(maxsize=1)
def admin_engine() -> Engine:
    return sqlite_engine


def database_exists(database_name: str) -> bool:
    validate_identifier(database_name, "数据集名称")
    return True


def list_databases() -> list[str]:
    return [settings.db_name]


def database_details(database_name: str) -> dict[str, Any]:
    name = validate_identifier(database_name, "数据库名称")
    table_names = list_tables(name)
    exact_counts = _exact_table_row_counts(name, table_names)
    row_count = sum(exact_counts.values())
    from pathlib import Path
    path = Path(settings.database_url.removeprefix("sqlite:///"))
    return {
        "name": name,
        "charset": "UTF-8",
        "collation": "SQLite",
        "table_count": len(table_names),
        "row_count": row_count,
        "row_count_exact": True,
        "approximate_rows": row_count,
        "size_bytes": path.stat().st_size if path.exists() else 0,
        "is_management_database": True,
        "can_delete": False,
    }


def create_database(database_name: str) -> None:
    raise DatabaseCatalogError("SQLite 单机版使用一个本地数据库文件，不能创建独立数据库")


def drop_empty_database(database_name: str) -> None:
    return


def drop_database(database_name: str, confirmation: str) -> None:
    raise DatabaseCatalogError("SQLite 单机数据库不能从页面删除")


def database_has_objects(database_name: str) -> bool:
    return bool(list_tables(database_name))


def rename_empty_database(database_name: str, new_database_name: str) -> str:
    raise DatabaseCatalogError("SQLite 单机版只能修改数据集显示名称")


def list_tables(database_name: str) -> list[str]:
    validate_identifier(database_name, "数据集名称")
    names = inspect(sqlite_engine).get_table_names()
    hidden = {"dic_type", "dic_code", "dic_unit", "dic_field_mapping", "dictionary_structures", "dictionary_fields"}
    return sorted(item for item in names if not item.casefold().startswith(PLATFORM_TABLE_PREFIX) and item.casefold() not in hidden and not item.casefold().startswith("lcszy_"))


def _exact_table_row_counts(database_name: str, table_names: Iterable[str]) -> dict[str, int]:
    database = validate_identifier(database_name, "database name")
    prepared: list[str] = []
    for table_name in table_names:
        try:
            prepared.append(validate_identifier(str(table_name), "table name"))
        except DatabaseCatalogError:
            continue
    if not prepared:
        return {}
    counts: dict[str, int] = {}
    try:
        with database_engine(database).connect() as connection:
            for table in prepared:
                counts[table] = int(
                    connection.execute(
                        text(f"SELECT COUNT(*) FROM {quote_identifier(table)}")
                    ).scalar()
                    or 0
                )
    except (DatabaseCatalogError, SQLAlchemyError):
        return {}
    return counts


def list_table_details(database_name: str) -> list[dict[str, Any]]:
    name = validate_identifier(database_name, "数据库名称")
    names = list_tables(name)
    exact_counts = _exact_table_row_counts(name, names)
    result = []
    for table_name in names:
        approximate_rows = exact_counts.get(table_name, 0)
        exact_rows = exact_counts.get(table_name)
        protected = table_is_protected(name, table_name)
        result.append(
            {
                "name": table_name,
                "row_count": exact_rows if exact_rows is not None else approximate_rows,
                "row_count_exact": exact_rows is not None,
                "approximate_rows": approximate_rows,
                "size_bytes": 0,
                "collation": "SQLite",
                "created_at": None,
                "read_only": protected,
                "can_delete": (
                    settings.allow_table_delete
                    and not protected
                    and not table_name.casefold().startswith(PLATFORM_TABLE_PREFIX)
                ),
            }
        )
    return result


def table_exists(database_name: str, table_name: str) -> bool:
    validate_identifier(database_name, "数据集名称")
    table = validate_identifier(table_name, "数据表名称")
    return inspect(sqlite_engine).has_table(table)


def table_is_protected(database_name: str, table_name: str) -> bool:
    database = validate_identifier(database_name, "数据库名称")
    table = validate_identifier(table_name, "数据表名称")
    return (
        table.casefold().startswith(PLATFORM_TABLE_PREFIX)
        or (
            database.casefold() == settings.db_name.casefold()
            and table.casefold() in settings.protected_table_names
        )
    )


def table_is_empty(database_name: str, table_name: str) -> bool:
    database = validate_identifier(database_name, "数据库名称")
    table = validate_identifier(table_name, "数据表名称")
    if not table_exists(database, table):
        raise DatabaseCatalogError(f"数据表不存在: {database}.{table}")
    with database_engine(database).connect() as connection:
        return connection.execute(
            text(f"SELECT 1 FROM {quote_identifier(table)} LIMIT 1")
        ).first() is None


def table_is_initializable(database_name: str, table_name: str) -> bool:
    columns = get_table_columns(database_name, table_name)
    names = {str(item["name"]).casefold() for item in columns}
    return names.issubset(SYSTEM_COLUMNS) and table_is_empty(database_name, table_name)


def create_empty_target_table(database_name: str, table_name: str) -> None:
    database = validate_identifier(database_name, "数据库名称")
    table = validate_identifier(table_name, "数据表名称")
    if table.casefold().startswith(PLATFORM_TABLE_PREFIX):
        raise DatabaseCatalogError("数据表名称不能使用 platform_ 前缀")
    if table_exists(database, table):
        raise DatabaseCatalogError(f"数据表已存在: {database}.{table}")
    ddl = (f"CREATE TABLE {quote_identifier(table)} ("
           "`_platform_id` INTEGER PRIMARY KEY AUTOINCREMENT, "
           "`_platform_batch_id` INTEGER NULL, `_source_fid` TEXT NULL)")
    with database_engine(database).begin() as connection:
        connection.exec_driver_sql(ddl)
        connection.exec_driver_sql(f"CREATE INDEX {quote_identifier('ix_'+table+'_batch')} ON {quote_identifier(table)} (`_platform_batch_id`)")


def drop_table(database_name: str, table_name: str, confirmation: str) -> None:
    database = validate_identifier(database_name, "数据库名称")
    table = validate_identifier(table_name, "数据表名称")
    if not settings.allow_table_delete:
        raise DatabaseCatalogError("服务器未启用删除数据表功能")
    if confirmation != table:
        raise DatabaseCatalogError("确认名称与数据表名称不一致")
    if table_is_protected(database, table):
        raise DatabaseCatalogError("平台表和受保护原始表禁止删除")
    if not table_exists(database, table):
        raise DatabaseCatalogError(f"数据表不存在: {database}.{table}")
    with database_engine(database).begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE {quote_identifier(table)}")


def rename_table(database_name: str, table_name: str, new_table_name: str) -> str:
    database = validate_identifier(database_name, "数据库名称")
    current = validate_identifier(table_name, "当前数据表名称")
    target = validate_identifier(new_table_name, "新数据表名称")
    if current == target:
        return current
    if current.casefold().startswith(PLATFORM_TABLE_PREFIX) or target.casefold().startswith(
        PLATFORM_TABLE_PREFIX
    ):
        raise DatabaseCatalogError("数据表名称不能使用 platform_ 前缀")
    if table_is_protected(database, current):
        raise DatabaseCatalogError("平台表和受保护原始表禁止重命名")
    if not table_exists(database, current):
        raise DatabaseCatalogError(f"数据表不存在: {database}.{current}")
    if table_exists(database, target):
        raise DatabaseCatalogError(f"数据表已存在: {database}.{target}")
    with database_engine(database).begin() as connection:
        connection.exec_driver_sql(f"ALTER TABLE {quote_identifier(current)} RENAME TO {quote_identifier(target)}")
    return target


def delete_import_batch_rows(
    database_name: str,
    table_names: Iterable[str],
    batch_id: int,
) -> list[dict[str, Any]]:
    database = validate_identifier(database_name, "数据库名称")
    if batch_id <= 0:
        raise DatabaseCatalogError("导入批次 ID 无效")
    tables = list(
        dict.fromkeys(validate_identifier(name, "数据表名称") for name in table_names)
    )
    prepared: list[str] = []
    results: list[dict[str, Any]] = []
    for table in tables:
        if table_is_protected(database, table):
            raise DatabaseCatalogError(f"系统保护表不能清除批次数据: {table}")
        if not table_exists(database, table):
            results.append({"database_name": database, "table_name": table, "deleted_rows": 0})
            continue
        column_names = {
            str(item["name"]).casefold() for item in get_table_columns(database, table)
        }
        if "_platform_batch_id" not in column_names:
            raise DatabaseCatalogError(
                f"数据表缺少 _platform_batch_id，不能安全清除批次数据: {table}"
            )
        prepared.append(table)

    if prepared:
        with database_engine(database).begin() as connection:
            for table in prepared:
                result = connection.execute(
                    text(
                        f"DELETE FROM {quote_identifier(table)} "
                        "WHERE `_platform_batch_id` = :batch_id"
                    ),
                    {"batch_id": batch_id},
                )
                results.append(
                    {
                        "database_name": database,
                        "table_name": table,
                        "deleted_rows": max(0, int(result.rowcount or 0)),
                    }
                )
    return results


def target_type_category(data_type: str) -> str:
    normalized = str(data_type or "").casefold()
    if normalized in SPATIAL_TYPES:
        return "geometry"
    if normalized in {"tinyint", "smallint", "mediumint", "int", "integer", "bigint", "bit"}:
        return "integer"
    if normalized in {"decimal", "numeric", "float", "double", "real"}:
        return "number"
    if normalized in {"date", "year"}:
        return "date"
    if normalized in {"datetime", "timestamp"}:
        return "datetime"
    if normalized == "time":
        return "time"
    if normalized in {"binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob"}:
        return "binary"
    if normalized == "json":
        return "json"
    return "string"


def get_table_columns(database_name: str, table_name: str) -> list[dict[str, Any]]:
    database = validate_identifier(database_name, "数据库名称")
    table = validate_identifier(table_name, "数据表名称")
    rows = inspect(sqlite_engine).get_columns(table)
    if not rows:
        raise DatabaseCatalogError(f"数据表不存在: {database}.{table}")
    result = []
    for ordinal, row in enumerate(rows, 1):
        type_name = str(row["type"]).split("(", 1)[0].casefold()
        nullable = bool(row.get("nullable", True))
        auto_value = bool(row.get("primary_key")) and type_name in {"integer", "bigint"}
        result.append(
            {
                "name": row["name"], "ordinal": ordinal,
                "data_type": type_name, "column_type": str(row["type"]),
                "category": target_type_category(type_name),
                "nullable": nullable,
                "default": row.get("default"),
                "primary_key": bool(row.get("primary_key")),
                "auto_value": auto_value,
                "required": not nullable and row.get("default") is None and not auto_value,
                "comment": "",
            }
        )
    return result


def source_type_compatible(source_type: str, target_category: str) -> bool:
    source = str(source_type or "string").casefold()
    target = str(target_category or "string").casefold()
    if target == "string":
        return source in {"string", "integer", "number", "boolean", "date", "datetime", "time"}
    if target == "number":
        return source in {"integer", "number", "boolean"}
    if target == "integer":
        return source in {"integer", "boolean"}
    if target == "date":
        return source in {"date", "datetime"}
    if target == "datetime":
        return source in {"date", "datetime"}
    if target == "time":
        return source == "time"
    if target == "binary":
        return source == "binary"
    if target == "geometry":
        return source == "geometry"
    return False


def _geometry_compatible(source_geometry: str | None, target_type: str) -> bool:
    if not source_geometry:
        return False
    target = target_type.casefold()
    source = source_geometry.replace("3D ", "").casefold()
    return target == "geometry" or source == target


def mapping_suggestion(
    source_fields: list[dict[str, Any]],
    target_columns: list[dict[str, Any]],
    *,
    source_geometry: str | None = None,
) -> dict[str, Any]:
    by_source = {str(item["source_name"]).casefold(): item for item in source_fields}
    by_target = {str(item.get("target_name") or "").casefold(): item for item in source_fields}
    rows = []
    matched = 0
    required_missing = 0
    incompatible = 0
    for column in target_columns:
        name = str(column["name"])
        folded = name.casefold()
        if column.get("auto_value") or folded in SYSTEM_COLUMNS:
            continue
        candidate = None
        method = None
        compatible = True
        if column["category"] == "geometry":
            if source_geometry:
                candidate = {"source_name": "__geometry__", "data_type": "geometry"}
                method = "geometry"
                compatible = _geometry_compatible(source_geometry, column["data_type"])
        else:
            candidate = by_source.get(folded)
            method = "source_name" if candidate else None
            if candidate is None:
                candidate = by_target.get(folded)
                method = "normalized_name" if candidate else None
            if candidate:
                compatible = source_type_compatible(
                    str(candidate.get("data_type") or "string"),
                    str(column["category"]),
                )
        source_name = candidate["source_name"] if candidate else None
        if source_name:
            matched += 1
            if not compatible:
                incompatible += 1
        elif column.get("required"):
            required_missing += 1
        rows.append(
            {
                "target_name": name,
                "target_type": column["column_type"],
                "target_category": column["category"],
                "required": bool(column.get("required")),
                "source_name": source_name,
                "source_type": candidate.get("data_type") if candidate else None,
                "match_method": method,
                "compatible": compatible if candidate else None,
            }
        )
    return {
        "source_fields": [
            {
                "source_name": item["source_name"],
                "label": item.get("label") or item["source_name"],
                "data_type": item.get("data_type") or "string",
            }
            for item in source_fields
        ],
        "rows": rows,
        "matched": matched,
        "missing": len(rows) - matched,
        "required_missing": required_missing,
        "incompatible": incompatible,
        "compatible": required_missing == 0 and incompatible == 0,
    }


def validate_mapping(
    source_fields: list[dict[str, Any]],
    target_columns: list[dict[str, Any]],
    mapping: dict[str, str],
    *,
    source_geometry: str | None = None,
) -> dict[str, str]:
    source_lookup = {str(item["source_name"]): item for item in source_fields}
    target_lookup = {str(item["name"]): item for item in target_columns}
    unknown_targets = sorted(set(mapping) - set(target_lookup))
    if unknown_targets:
        raise DatabaseCatalogError(f"目标字段不存在: {', '.join(unknown_targets)}")
    normalized = {str(target): str(source) for target, source in mapping.items() if source}
    used_sources: set[str] = set()
    for target_name, source_name in normalized.items():
        if target_name.casefold() in SYSTEM_COLUMNS:
            raise DatabaseCatalogError(f"系统字段不能手工配对: {target_name}")
        column = target_lookup[target_name]
        if source_name == "__geometry__":
            if column["category"] != "geometry" or not _geometry_compatible(
                source_geometry, column["data_type"]
            ):
                raise DatabaseCatalogError(f"空间字段类型不匹配: {target_name}")
        else:
            source = source_lookup.get(source_name)
            if source is None:
                raise DatabaseCatalogError(f"来源字段不存在: {source_name}")
            if not source_type_compatible(
                str(source.get("data_type") or "string"), str(column["category"])
            ):
                raise DatabaseCatalogError(
                    f"字段类型不匹配: {source_name} 不能导入 {target_name} ({column['column_type']})"
                )
        if source_name in used_sources:
            raise DatabaseCatalogError(f"来源字段只能配对一次: {source_name}")
        used_sources.add(source_name)
    missing = [
        str(column["name"])
        for column in target_columns
        if column.get("required")
        and str(column["name"]).casefold() not in SYSTEM_COLUMNS
        and str(column["name"]) not in normalized
    ]
    if missing:
        raise DatabaseCatalogError(f"必填目标字段尚未配对: {', '.join(missing)}")
    return normalized


def _new_column_name(item: dict[str, Any], used: set[str]) -> str:
    base = validate_identifier(str(item.get("target_name") or ""), "来源字段名称")
    if base.casefold() in SYSTEM_COLUMNS or base.casefold() == "_geometry":
        base = f"source_{base.lstrip('_')}"
    candidate = base
    suffix = 2
    while candidate.casefold() in used:
        candidate = f"{base[:60]}_{suffix}"
        suffix += 1
    used.add(candidate.casefold())
    return candidate


def new_table_plan(layer_inspection: dict[str, Any]) -> dict[str, Any]:
    used = set(SYSTEM_COLUMNS) | {"_geometry"}
    columns = []
    mapping = {}
    for item in layer_inspection.get("fields", []):
        target_name = _new_column_name(item, used)
        source_name = str(item["source_name"])
        columns.append({**item, "name": target_name})
        mapping[target_name] = source_name
    geometry_column = "_geometry" if layer_inspection.get("geometry_type") else None
    if geometry_column:
        mapping[geometry_column] = "__geometry__"
    return {"columns": columns, "mapping": mapping, "geometry_column": geometry_column}


def _mysql_column_type(field: dict[str, Any]) -> str:
    data_type = str(field.get("data_type") or "string")
    return {
        "integer": "INTEGER", "number": "REAL", "date": "DATE",
        "datetime": "DATETIME", "time": "TIME", "boolean": "INTEGER", "binary": "BLOB",
    }.get(data_type, "TEXT")


def create_target_table(
    database_name: str,
    table_name: str,
    layer_inspection: dict[str, Any],
) -> dict[str, Any]:
    database = validate_identifier(database_name, "数据库名称")
    table = validate_identifier(table_name, "数据表名称")
    if table.casefold().startswith(PLATFORM_TABLE_PREFIX):
        raise DatabaseCatalogError("数据表名称不能使用 platform_ 前缀")
    if table_exists(database, table):
        raise DatabaseCatalogError(f"数据表已存在: {database}.{table}")
    plan = new_table_plan(layer_inspection)
    definitions = [
        "`_platform_id` INTEGER PRIMARY KEY AUTOINCREMENT",
        "`_platform_batch_id` INTEGER NOT NULL", "`_source_fid` TEXT NULL",
    ]
    definitions.extend(
        f"{quote_column(item['name'])} {_mysql_column_type(item)} NULL"
        for item in plan["columns"]
    )
    if plan["geometry_column"]:
        definitions.append("`_geometry` BLOB NULL")
    ddl = f"CREATE TABLE {quote_identifier(table, '数据表名称')} ({', '.join(definitions)})"
    with database_engine(database).begin() as connection:
        connection.exec_driver_sql(ddl)
        connection.exec_driver_sql(f"CREATE INDEX {quote_identifier('ix_'+table+'_batch')} ON {quote_identifier(table)} (`_platform_batch_id`)")
    return plan


def drop_created_table(database_name: str, table_name: str) -> None:
    database = validate_identifier(database_name, "数据库名称")
    table = validate_identifier(table_name, "数据表名称")
    with database_engine(database).begin() as connection:
        connection.exec_driver_sql(f"DROP TABLE IF EXISTS {quote_identifier(table)}")


def schema_fingerprint(columns: list[dict[str, Any]]) -> str:
    payload = "|".join(
        f"{item['name']}:{item['column_type']}:{int(bool(item['nullable']))}"
        for item in columns
        if str(item["name"]).casefold() not in SYSTEM_COLUMNS
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
