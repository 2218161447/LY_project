from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.schemas import LocationFilter, PivotMeasure, model_to_dict
from app.services.config_loader import get_dimensions, get_field_def, get_measures


class QueryValidationError(ValueError):
    pass


@dataclass(frozen=True)
class MeasureSql:
    alias: str
    label: str
    expression: str
    unit: str
    unit_label: str


def validate_dimension(field: str) -> dict[str, Any]:
    cfg = get_dimensions().get(field)
    if not cfg:
        raise QueryValidationError(f"字段不在维度白名单中: {field}")
    return cfg


def validate_export_field(field: str) -> dict[str, Any]:
    cfg = get_field_def(field)
    if not cfg or not cfg.get("export", True):
        raise QueryValidationError(f"字段不允许导出: {field}")
    return cfg


def build_measure_sql(spec: PivotMeasure | dict[str, Any]) -> MeasureSql:
    if isinstance(spec, dict):
        field = spec.get("field")
        unit = spec.get("unit")
    else:
        field = spec.field
        unit = spec.unit

    measures = get_measures()
    cfg = measures.get(str(field))
    if not cfg:
        raise QueryValidationError(f"指标不在白名单中: {field}")

    selected_unit = unit or cfg.get("default_unit")
    units = cfg.get("units", {})
    unit_cfg = units.get(selected_unit)
    if not unit_cfg:
        raise QueryValidationError(f"指标 {field} 不支持单位: {selected_unit}")

    column = cfg["column"]
    factor = float(unit_cfg.get("factor", 1))
    alias = f"{field}_{selected_unit}"
    expression = f"SUM(COALESCE({column}, 0)) * {factor}"
    return MeasureSql(
        alias=alias,
        label=cfg.get("label", str(field)),
        expression=expression,
        unit=str(selected_unit),
        unit_label=unit_cfg.get("label", str(selected_unit)),
    )


def filter_clause(filters: LocationFilter | None) -> tuple[str, dict[str, Any]]:
    if filters is None:
        return "", {}

    data = model_to_dict(filters)
    clauses: list[str] = []
    params: dict[str, Any] = {}
    for field, value in data.items():
        if value is None or value == "":
            continue
        cfg = validate_dimension(field)
        if not cfg.get("filter", False):
            raise QueryValidationError(f"字段不允许作为筛选条件: {field}")
        param_name = f"filter_{field}"
        clauses.append(f"{cfg['column']} = :{param_name}")
        params[param_name] = value

    if not clauses:
        return "", params
    return " WHERE " + " AND ".join(clauses), params


def run_pivot_query(
    connection: Connection,
    *,
    source_view: str,
    rows: list[str],
    columns: list[str],
    measures: list[PivotMeasure],
    filters: LocationFilter | None,
    limit: int = 5000,
) -> dict[str, Any]:
    if not rows and not columns:
        raise QueryValidationError("动态统计至少需要一个行字段或列字段")
    if not measures:
        raise QueryValidationError("动态统计至少需要一个指标")
    if limit < 1 or limit > 100000:
        raise QueryValidationError("limit 必须在 1 到 100000 之间")

    dim_fields = rows + columns
    dim_selects: list[str] = []
    group_cols: list[str] = []
    for field in dim_fields:
        cfg = validate_dimension(field)
        column = cfg["column"]
        dim_selects.append(f"{column} AS {field}")
        group_cols.append(column)

    measure_sqls = [build_measure_sql(spec) for spec in measures]
    measure_selects = [f"{m.expression} AS {m.alias}" for m in measure_sqls]
    where_sql, params = filter_clause(filters)

    select_sql = ", ".join(dim_selects + measure_selects)
    group_sql = ", ".join(group_cols)
    order_sql = ", ".join(group_cols)
    sql = (
        f"SELECT {select_sql} FROM {source_view}"
        f"{where_sql} GROUP BY {group_sql} ORDER BY {order_sql} LIMIT :limit"
    )
    params["limit"] = limit

    records = [dict(row) for row in connection.execute(text(sql), params).mappings().all()]
    return {
        "rows": rows,
        "columns": columns,
        "measures": [
            {
                "alias": m.alias,
                "label": m.label,
                "unit": m.unit,
                "unit_label": m.unit_label,
            }
            for m in measure_sqls
        ],
        "data": records,
    }


def run_detail_query(
    connection: Connection,
    *,
    source_view: str,
    fields: list[str],
    filters: LocationFilter | None,
    limit: int,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    if not fields:
        raise QueryValidationError("明细导出至少选择一个字段")
    if limit < 1 or limit > 200000:
        raise QueryValidationError("limit 必须在 1 到 200000 之间")

    selected = []
    for field in fields:
        cfg = validate_export_field(field)
        selected.append(
            {
                "key": field,
                "label": cfg.get("label", field),
                "column": cfg["column"],
            }
        )

    select_sql = ", ".join(f"{item['column']} AS {item['key']}" for item in selected)
    where_sql, params = filter_clause(filters)
    sql = f"SELECT {select_sql} FROM {source_view}{where_sql} LIMIT :limit"
    params["limit"] = limit
    rows = [dict(row) for row in connection.execute(text(sql), params).mappings().all()]
    return rows, [{"key": item["key"], "label": item["label"]} for item in selected]

