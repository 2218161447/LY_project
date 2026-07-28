from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import text

from app.services.database_catalog_service import (
    DatabaseCatalogError,
    SYSTEM_COLUMNS,
    database_engine,
    get_table_columns,
    quote_column,
    quote_identifier,
)
from app.services.gdb_service import FIELD_ALIASES
from app.services.dictionary_service import enrich_columns
from app.services.platform_service import PlatformError


EXPLICIT_COMPANION_LABEL_FIELDS = {
    "DLBM": "DLMC",
    "STQW": "STQWMC",
}


def reportable_table_fields(database_name: str, table_name: str) -> dict[str, Any]:
    try:
        columns = enrich_columns(
            get_table_columns(database_name, table_name),
            database_name=database_name,
            table_name=table_name,
        )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    fields = [
        {
            **column,
            "source_name": str(column["name"]),
            "target_name": str(column["name"]),
            "label": column.get("label")
            or FIELD_ALIASES.get(str(column["name"]).upper(), str(column["name"])),
            "data_type": column["category"],
            "reportable": True,
        }
        for column in columns
        if str(column["name"]).casefold() not in SYSTEM_COLUMNS
        and column["category"] not in {"binary", "geometry"}
    ]
    column_names = {str(column["name"]).casefold() for column in columns}
    return {
        "database_name": database_name,
        "table_name": table_name,
        "batch_scoped": "_platform_batch_id" in column_names,
        "fields": fields,
    }


def _resolve_column(field_name: str, allowed: dict[str, dict[str, Any]]) -> str:
    if field_name in allowed:
        return field_name
    matches = [name for name in allowed if name.casefold() == field_name.casefold()]
    if len(matches) == 1:
        return matches[0]
    raise PlatformError(f"字段不在数据表白名单中: {field_name}")


def list_table_distinct_values(
    database_name: str,
    table_name: str,
    field_name: str,
    *,
    limit: int = 200,
) -> list[Any]:
    source = reportable_table_fields(database_name, table_name)
    allowed = {str(item["name"]): item for item in source["fields"]}
    actual_name = _resolve_column(field_name, allowed)
    statement = text(
        f"SELECT DISTINCT {quote_column(actual_name)} "
        f"FROM {quote_identifier(table_name, '数据表名称')} "
        f"WHERE {quote_column(actual_name)} IS NOT NULL "
        f"ORDER BY {quote_column(actual_name)} LIMIT :limit"
    )
    with database_engine(database_name).connect() as connection:
        return list(connection.execute(statement, {"limit": limit}).scalars())


def _companion_label_field(
    columns: Iterable[dict[str, Any]],
    field_name: str,
) -> str | None:
    names = {str(item["name"]).upper(): str(item["name"]) for item in columns}
    code = field_name.upper()
    candidates = [EXPLICIT_COMPANION_LABEL_FIELDS[code]] if code in EXPLICIT_COMPANION_LABEL_FIELDS else []
    if code.endswith("DM"):
        candidates.append(f"{code[:-2]}MC")
    if code.endswith("_CODE"):
        candidates.append(f"{code[:-5]}_NAME")
    for candidate in candidates:
        if candidate in names:
            return names[candidate]
    return None


def list_table_distinct_value_labels(
    database_name: str,
    table_name: str,
    field_name: str,
    *,
    values: Iterable[Any] | None = None,
    limit: int = 500,
) -> dict[str, str]:
    columns = get_table_columns(database_name, table_name)
    allowed = {str(item["name"]): item for item in columns}
    actual_name = _resolve_column(field_name, allowed)
    label_name = _companion_label_field(columns, actual_name)
    if label_name is None:
        return {}
    parameters: dict[str, Any] = {"limit": limit}
    clauses = [
        f"{quote_column(actual_name)} IS NOT NULL",
        f"{quote_column(label_name)} IS NOT NULL",
        f"CAST({quote_column(label_name)} AS CHAR) <> ''",
    ]
    normalized_values = list(dict.fromkeys(str(value) for value in values or [] if value is not None))
    if normalized_values:
        placeholders = []
        for index, value in enumerate(normalized_values):
            key = f"value_{index}"
            placeholders.append(f":{key}")
            parameters[key] = value
        clauses.append(f"CAST({quote_column(actual_name)} AS CHAR) IN ({', '.join(placeholders)})")
    statement = text(
        f"SELECT CAST({quote_column(actual_name)} AS CHAR) AS code, "
        f"MIN(CAST({quote_column(label_name)} AS CHAR)) AS label "
        f"FROM {quote_identifier(table_name, '数据表名称')} "
        f"WHERE {' AND '.join(clauses)} GROUP BY {quote_column(actual_name)} "
        f"ORDER BY {quote_column(actual_name)} LIMIT :limit"
    )
    with database_engine(database_name).connect() as connection:
        rows = connection.execute(statement, parameters).mappings().all()
    return {str(row["code"]): str(row["label"]) for row in rows}


def iter_physical_table_rows(
    database_name: str,
    table_name: str,
    *,
    field_names: set[str],
    batch_ids: list[int] | None = None,
) -> Iterable[dict[str, Any]]:
    try:
        columns = get_table_columns(database_name, table_name)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    allowed = {
        str(column["name"]): column
        for column in columns
        if str(column["name"]).casefold() not in SYSTEM_COLUMNS
        and column["category"] not in {"binary", "geometry"}
    }
    logical_names = sorted(field_names)
    resolved = [(name, _resolve_column(name, allowed)) for name in logical_names]
    if resolved:
        selected_sql = ", ".join(
            f"{quote_column(actual)} AS {quote_column(f'_value_{ordinal}')}"
            for ordinal, (_, actual) in enumerate(resolved)
        )
    else:
        selected_sql = "1 AS `_value_0`"

    all_names = {str(column["name"]).casefold() for column in columns}
    parameters: dict[str, Any] = {}
    where_sql = ""
    if batch_ids:
        if "_platform_batch_id" not in all_names:
            raise PlatformError("该数据表没有导入批次字段，只能按整张表运行报表")
        placeholders = []
        for ordinal, batch_id in enumerate(batch_ids):
            key = f"batch_{ordinal}"
            placeholders.append(f":{key}")
            parameters[key] = batch_id
        where_sql = f" WHERE `_platform_batch_id` IN ({', '.join(placeholders)})"
    statement = text(
        f"SELECT {selected_sql} FROM {quote_identifier(table_name, '数据表名称')}{where_sql}"
    )

    def rows() -> Iterable[dict[str, Any]]:
        with database_engine(database_name).connect() as connection:
            result = connection.execution_options(stream_results=True).execute(statement, parameters)
            for record in result.mappings():
                yield {
                    logical: record[f"_value_{ordinal}"]
                    for ordinal, (logical, _) in enumerate(resolved)
                }

    return rows()
