from __future__ import annotations

import math
from copy import deepcopy
from collections.abc import Iterable
from typing import Any

from sqlalchemy import Float, and_, case, cast, delete, func, literal, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import (
    DataModelVersion,
    FeatureRecord,
    ImportBatch,
    ImportLayer,
    ModelField,
    ReportBindingPreset,
    ReportTemplate,
    ReportTemplateVersion,
    utc_now,
)
from app.schemas import (
    DesignerColumn,
    DesignerFilterRule,
    DesignerMeasureSource,
    DesignerReportConfig,
    DesignerReportRunRequest,
    DesignerRuntimeBinding,
)
from app.services.platform_service import (
    PlatformConflict,
    PlatformError,
    PlatformNotFound,
    get_model_fields,
    get_workspace,
)
from app.services.physical_table_service import (
    iter_physical_table_rows,
    list_table_distinct_value_labels,
    list_table_distinct_values,
    reportable_table_fields,
)
from app.services.dictionary_service import dictionary_value_labels
from app.services.target_import_service import iter_target_report_rows


MEASURE_UNIT_DEFINITIONS: dict[str, tuple[str, float]] = {
    "square_meter": ("area", 1.0),
    "hectare": ("area", 10000.0),
    "mu": ("area", 666.6666666666666),
    "hundred_hectare": ("area", 1000000.0),
    "cubic_meter": ("volume", 1.0),
    "hundred_cubic_meter": ("volume", 100.0),
    "stem": ("count", 1.0),
    "ten_thousand_stem": ("count", 10000.0),
    "ratio": ("ratio", 1.0),
    "percent": ("ratio", 0.01),
}


def _measure_unit_dimension(unit: str) -> str | None:
    definition = MEASURE_UNIT_DEFINITIONS.get(unit)
    return definition[0] if definition else None


def _measure_source_factor(source: DesignerMeasureSource) -> float:
    definition = MEASURE_UNIT_DEFINITIONS.get(source.unit)
    return definition[1] if definition else source.factor


def _measure_output_factor(column: DesignerColumn) -> float:
    definition = MEASURE_UNIT_DEFINITIONS.get(column.output_unit)
    return 1.0 / definition[1] if definition else column.factor


def _physical_allowed_fields(database_name: str, table_name: str) -> dict[str, dict[str, Any]]:
    source = reportable_table_fields(database_name, table_name)
    return {str(field["name"]): field for field in source["fields"]}


def _resolve_allowed_field(
    field_name: str,
    allowed: dict[str, ModelField | dict[str, Any]],
) -> ModelField | dict[str, Any] | None:
    if field_name in allowed:
        return allowed[field_name]
    matches = [field for name, field in allowed.items() if name.casefold() == field_name.casefold()]
    return matches[0] if len(matches) == 1 else None


def _allowed_data_type(field: ModelField | dict[str, Any]) -> str:
    if isinstance(field, dict):
        return str(field.get("data_type") or field.get("category") or "string")
    return field.data_type


def _report_row_fields(config: DesignerReportConfig) -> list[str]:
    return list(config.row_fields) if config.row_fields else ([config.row_field] if config.row_field else [])


def _config_allowed_fields(
    session: Session,
    config: DesignerReportConfig,
    *,
    database_name: str | None = None,
    table_name: str | None = None,
) -> dict[str, ModelField | dict[str, Any]]:
    source_database = database_name or config.database_name
    source_table = table_name or config.table_name
    if bool(source_database) != bool(source_table):
        raise PlatformError("报表数据源必须同时指定数据库和数据表")
    if source_database and source_table:
        return _physical_allowed_fields(source_database, source_table)
    if config.model_version_id is None:
        raise PlatformError("报表模板必须绑定数据表或旧版数据模型")
    version = session.get(DataModelVersion, config.model_version_id)
    if version is None:
        raise PlatformNotFound(f"数据模型版本不存在: {config.model_version_id}")
    fields = get_model_fields(session, config.model_version_id)
    return {field.target_name: field for field in fields if field.reportable}


def _validate_sheet_config(
    config: DesignerReportConfig,
    *,
    row_fields: list[str],
    key_set: set[str],
    allow_data_bindings: bool,
) -> None:
    sheet = config.sheet
    if sheet is None:
        if config.layout_only:
            raise PlatformError("版式模板必须包含工作表")
        return
    cell_keys = [(cell.row, cell.column) for cell in sheet.cells]
    if len(cell_keys) != len(set(cell_keys)):
        raise PlatformError("工作表中存在重复单元格配置")
    repeat_start = sheet.repeat_row
    repeat_end = sheet.repeat_end_row or repeat_start
    if repeat_start is None and sheet.repeat_end_row is not None:
        raise PlatformError("重复数据区域缺少起始行")
    if repeat_start is not None and repeat_end is not None and repeat_end < repeat_start:
        raise PlatformError("重复数据区域的结束行不能早于起始行")
    for merge in sheet.merges:
        if merge.end_row < merge.start_row or merge.end_column < merge.start_column:
            raise PlatformError("工作表合并区域的结束位置不能早于开始位置")
        if merge.end_row > sheet.rows or merge.end_column > sheet.columns:
            raise PlatformError("工作表合并区域超出网格范围")
        if repeat_start is not None and repeat_end is not None:
            intersects = merge.start_row <= repeat_end and merge.end_row >= repeat_start
            inside = merge.start_row >= repeat_start and merge.end_row <= repeat_end
            if intersects and not inside:
                raise PlatformError("合并单元格不能跨越重复数据区域边界")
    for index, current in enumerate(sheet.merges):
        for other in sheet.merges[index + 1 :]:
            separated = (
                current.end_row < other.start_row
                or current.start_row > other.end_row
                or current.end_column < other.start_column
                or current.start_column > other.end_column
            )
            if not separated:
                raise PlatformError("工作表合并区域不能相互重叠")
    has_data_binding = False
    for cell in sheet.cells:
        binding = cell.binding
        if not allow_data_bindings and binding.type != "none":
            raise PlatformError("版式模板不能预先绑定数据，请在运行报表时绑定")
        if binding.type == "measure" and binding.key not in key_set:
            raise PlatformError(f"单元格绑定了未知统计指标: {binding.key}")
        if binding.type == "row_field":
            if binding.index is None or binding.index >= len(row_fields):
                raise PlatformError("单元格绑定的行分类序号无效")
        if binding.type in {"measure", "row_field"}:
            has_data_binding = True
            if repeat_start is not None and repeat_end is not None and not repeat_start <= cell.row <= repeat_end:
                raise PlatformError("分类字段和统计指标只能绑定在重复数据区域中")
    if has_data_binding and repeat_start is None:
        raise PlatformError("工作表包含数据绑定时必须指定重复数据区域")
    if repeat_end is not None and repeat_end > sheet.rows:
        raise PlatformError("重复数据区域超出工作表范围")


def validate_report_config(
    session: Session,
    config: DesignerReportConfig,
    *,
    database_name: str | None = None,
    table_name: str | None = None,
) -> None:
    if config.layout_only:
        if config.database_name or config.table_name or config.model_version_id:
            raise PlatformError("版式模板不能绑定数据库、数据表或数据模型")
        if config.row_field or config.row_fields or config.columns or config.filters:
            raise PlatformError("版式模板只能保存表格样式，数据规则请在运行报表时绑定")
        _validate_sheet_config(
            config,
            row_fields=[],
            key_set=set(),
            allow_data_bindings=False,
        )
        return

    allowed = _config_allowed_fields(
        session,
        config,
        database_name=database_name,
        table_name=table_name,
    )
    row_fields = _report_row_fields(config)
    if len(row_fields) != len(set(item.casefold() for item in row_fields)):
        raise PlatformError("行分类字段不能重复")
    for row_field in row_fields:
        if _resolve_allowed_field(row_field, allowed) is None:
            raise PlatformError(f"行字段不在数据源白名单中: {row_field}")
    if config.row_labels and len(config.row_labels) != len(row_fields):
        raise PlatformError("行分类标题数量必须与行分类字段数量一致")
    if config.statistic_unit_field and _resolve_allowed_field(config.statistic_unit_field, allowed) is None:
        raise PlatformError(f"统计单位字段不在数据源白名单中: {config.statistic_unit_field}")
    for rule in config.filters:
        _validate_filter(rule, allowed)

    keys = [column.key for column in config.columns]
    if len(keys) != len(set(keys)):
        raise PlatformError("报表列 key 不能重复")
    key_set = set(keys)
    dependencies: dict[str, list[str]] = {}
    for column in config.columns:
        for rule in column.filters:
            _validate_filter(rule, allowed)
        if column.kind == "measure":
            source_fields = [item.field for item in column.measure_sources]
            if not source_fields and column.measure_field:
                source_fields = [column.measure_field]
            if not source_fields and column.aggregation != "count":
                raise PlatformError(f"统计列 {column.label} 缺少有效的统计字段")
            for source_field in source_fields:
                allowed_field = _resolve_allowed_field(source_field, allowed)
                if allowed_field is None:
                    raise PlatformError(f"统计字段不在数据源白名单中: {source_field}")
                if column.aggregation == "sum" and _allowed_data_type(allowed_field) not in {
                    "integer",
                    "number",
                }:
                    raise PlatformError(f"字段 {source_field} 不是数值类型，不能求和")
            source_dimensions = {
                dimension
                for item in column.measure_sources
                if (dimension := _measure_unit_dimension(item.unit)) is not None
            }
            if len(source_dimensions) > 1:
                raise PlatformError(f"统计列 {column.label} 混用了面积、蓄积或株数单位")
            output_dimension = _measure_unit_dimension(column.output_unit)
            if source_dimensions and output_dimension and output_dimension not in source_dimensions:
                raise PlatformError(f"统计列 {column.label} 的来源单位与输出单位类型不一致")
            if any(not math.isfinite(_measure_source_factor(item)) for item in column.measure_sources):
                raise PlatformError(f"统计列 {column.label} 的来源换算系数无效")
            if not math.isfinite(_measure_output_factor(column)):
                raise PlatformError(f"统计列 {column.label} 的换算系数无效")
            dependencies[column.key] = []
        else:
            if column.formula is None:
                raise PlatformError(f"公式列 {column.label} 缺少公式")
            unknown = sorted(set(column.formula.refs) - key_set)
            if unknown:
                raise PlatformError(f"公式列 {column.label} 引用了未知列: {', '.join(unknown)}")
            if column.formula.op in {"subtract", "divide"} and len(column.formula.refs) != 2:
                raise PlatformError(f"公式 {column.formula.op} 必须且只能引用两列")
            dependencies[column.key] = list(column.formula.refs)

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(key: str) -> None:
        if key in visited:
            return
        if key in visiting:
            raise PlatformError(f"报表公式存在循环引用: {key}")
        visiting.add(key)
        for dependency in dependencies.get(key, []):
            visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for key in keys:
        visit(key)

    labels = {column.key: column.label for column in config.columns}
    columns_by_key = {column.key: column for column in config.columns}

    def leaf_dependencies(key: str) -> set[str]:
        references = dependencies.get(key, [])
        if not references:
            return {key}
        leaves: set[str] = set()
        for reference in references:
            leaves.update(leaf_dependencies(reference))
        return leaves

    def measure_signature(item: DesignerColumn) -> tuple[Any, ...]:
        sources = item.measure_sources
        if not sources and item.measure_field:
            sources = [
                DesignerMeasureSource(
                    field=item.measure_field,
                    unit="custom",
                    factor=1.0,
                    zero_is_null=True,
                )
            ]
        return (
            item.aggregation,
            item.output_unit,
            item.output_unit_label,
            float(item.factor),
            tuple(
                (
                    source.field.casefold(),
                    source.unit,
                    source.unit_label,
                    float(source.factor),
                    bool(source.zero_is_null),
                )
                for source in sources
            ),
        )

    def leaf_measure_columns(key: str) -> list[tuple[str, DesignerColumn]]:
        result: list[tuple[str, DesignerColumn]] = []
        for leaf in leaf_dependencies(key):
            leaf_column = columns_by_key.get(leaf)
            if leaf_column is not None and leaf_column.kind == "measure":
                result.append((leaf, leaf_column))
        return result

    for column in config.columns:
        if column.kind != "formula" or column.formula is None:
            continue
        if column.formula.op not in {"sum", "add"}:
            continue
        owners: dict[str, str] = {}
        leaf_columns: list[tuple[str, DesignerColumn]] = []
        for reference in column.formula.refs:
            for leaf in leaf_dependencies(reference):
                previous = owners.get(leaf)
                if previous is not None:
                    raise PlatformError(
                        f"公式列 {column.label} 重复统计了 {labels.get(leaf, leaf)}: "
                        f"{labels.get(previous, previous)} 与 {labels.get(reference, reference)} 存在包含关系"
                    )
                owners[leaf] = reference
                leaf_column = columns_by_key.get(leaf)
                if leaf_column is not None and leaf_column.kind == "measure":
                    leaf_columns.append((leaf, leaf_column))

        for index, (first_key, first_column) in enumerate(leaf_columns):
            for second_key, second_column in leaf_columns[index + 1 :]:
                if measure_signature(first_column) != measure_signature(second_column):
                    continue
                first_filters = first_column.filters or []
                second_filters = second_column.filters or []
                if not first_filters and second_filters:
                    broad_key, child_key = first_key, second_key
                elif not second_filters and first_filters:
                    broad_key, child_key = second_key, first_key
                else:
                    continue
                raise PlatformError(
                    f"公式列 {column.label} 可能重复统计：{labels.get(broad_key, broad_key)} 没有分类筛选，"
                    f"通常已经包含 {labels.get(child_key, child_key)}；请只选择明细项，或只选择已汇总的小计"
                )

    for column in config.columns:
        if column.kind != "formula" or column.formula is None:
            continue
        if column.formula.op != "divide" or len(column.formula.refs) != 2:
            continue
        numerator_key, denominator_key = column.formula.refs
        numerator_leaves = leaf_measure_columns(numerator_key)
        denominator_leaves = leaf_measure_columns(denominator_key)
        for top_key, top_column in numerator_leaves:
            if top_column.filters:
                continue
            for child_key, child_column in denominator_leaves:
                if not child_column.filters:
                    continue
                if measure_signature(top_column) != measure_signature(child_column):
                    continue
                raise PlatformError(
                    f"公式列 {column.label} 的除法顺序可能选反：{labels.get(top_key, top_key)} 没有分类筛选，"
                    f"通常应作为分母；{labels.get(child_key, child_key)} 应作为分子。"
                    "覆盖率通常按 子项面积 ÷ 总面积 计算"
                )

    _validate_sheet_config(
        config,
        row_fields=row_fields,
        key_set=key_set,
        allow_data_bindings=True,
    )


def _validate_filter(
    rule: DesignerFilterRule,
    allowed: dict[str, ModelField | dict[str, Any]],
) -> None:
    if _resolve_allowed_field(rule.field, allowed) is None:
        raise PlatformError(f"筛选字段不在数据源白名单中: {rule.field}")
    if rule.op == "in" and (not isinstance(rule.value, list) or not rule.value):
        raise PlatformError(f"字段 {rule.field} 的 in 条件必须提供非空数组")
    if rule.op == "in" and len(rule.value) > 200:
        raise PlatformError(f"字段 {rule.field} 的 in 条件最多允许 200 个值")
    if rule.op not in {"is_null", "not_null"} and rule.value is None:
        raise PlatformError(f"筛选条件 {rule.field} 缺少值")


def create_report_template(
    session: Session,
    *,
    code: str,
    name: str,
    category: str,
    config: DesignerReportConfig,
    publish: bool,
) -> tuple[ReportTemplate, ReportTemplateVersion]:
    validate_report_config(session, config)
    normalized_code = code.strip()
    deleted_template = session.scalar(
        select(ReportTemplate).where(
            ReportTemplate.code == normalized_code,
            ReportTemplate.status == "deleted",
        )
    )
    if deleted_template is not None:
        session.execute(
            delete(ReportTemplateVersion).where(
                ReportTemplateVersion.template_id == deleted_template.id
            )
        )
        session.delete(deleted_template)
        session.flush()
    template = ReportTemplate(
        code=normalized_code,
        name=name.strip(),
        category=category.strip(),
    )
    session.add(template)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise PlatformConflict(f"报表模板代码已存在: {code}") from exc
    version = ReportTemplateVersion(
        template_id=template.id,
        version=1,
        status="published" if publish else "draft",
        config=config.model_dump(mode="json"),
        published_at=utc_now() if publish else None,
    )
    session.add(version)
    session.commit()
    return template, version


def create_report_template_version(
    session: Session,
    *,
    template_id: int,
    config: DesignerReportConfig,
    publish: bool,
    name: str | None = None,
    preserve_bindings: bool = True,
) -> ReportTemplateVersion:
    template = get_report_template(session, template_id)
    validate_report_config(session, config)
    previous_published = session.scalar(
        select(ReportTemplateVersion)
        .where(
            ReportTemplateVersion.template_id == template.id,
            ReportTemplateVersion.status == "published",
        )
        .order_by(ReportTemplateVersion.version.desc())
    )
    latest = session.scalar(
        select(func.max(ReportTemplateVersion.version)).where(
            ReportTemplateVersion.template_id == template.id
        )
    ) or 0
    if name is not None:
        template.name = name.strip()
    version = ReportTemplateVersion(
        template_id=template.id,
        version=int(latest) + 1,
        status="published" if publish else "draft",
        config=config.model_dump(mode="json"),
        published_at=utc_now() if publish else None,
    )
    session.add(version)
    session.flush()
    if preserve_bindings and previous_published is not None:
        presets = session.scalars(
            select(ReportBindingPreset).where(
                ReportBindingPreset.template_id == template.id,
                ReportBindingPreset.version_id == previous_published.id,
            )
        )
        for preset in presets:
            try:
                runtime_binding = DesignerRuntimeBinding.model_validate(preset.runtime_binding)
            except ValueError:
                continue
            if not _runtime_binding_fits_layout(config, runtime_binding):
                continue
            session.add(
                ReportBindingPreset(
                    template_id=template.id,
                    version_id=version.id,
                    name=preset.name,
                    database_name=preset.database_name,
                    table_name=preset.table_name,
                    runtime_binding=deepcopy(preset.runtime_binding),
                )
            )
    session.commit()
    return version


def _runtime_binding_fits_layout(
    config: DesignerReportConfig,
    binding: DesignerRuntimeBinding,
) -> bool:
    sheet = config.sheet
    if not config.layout_only or sheet is None:
        return False
    if binding.repeat_row is not None and binding.repeat_row > sheet.rows:
        return False
    if binding.repeat_end_row is not None and binding.repeat_end_row > sheet.rows:
        return False
    return all(
        cell.row <= sheet.rows and cell.column <= sheet.columns
        for cell in binding.cells
    )


def publish_report_template_version(
    session: Session,
    *,
    template_id: int,
    version_id: int,
) -> ReportTemplateVersion:
    get_report_template(session, template_id)
    version = session.scalar(
        select(ReportTemplateVersion).where(
            ReportTemplateVersion.id == version_id,
            ReportTemplateVersion.template_id == template_id,
        )
    )
    if version is None:
        raise PlatformNotFound(f"报表模板版本不存在: {version_id}")
    validate_report_config(session, DesignerReportConfig.model_validate(version.config))
    version.status = "published"
    version.published_at = utc_now()
    session.commit()
    return version


def get_report_template(session: Session, template_id: int) -> ReportTemplate:
    template = session.scalar(
        select(ReportTemplate).where(
            ReportTemplate.id == template_id,
            ReportTemplate.status == "active",
        )
    )
    if template is None:
        raise PlatformNotFound(f"报表模板不存在: {template_id}")
    return template


def get_report_template_version(
    session: Session,
    *,
    template_id: int,
    version_id: int | None = None,
    require_published: bool = True,
) -> ReportTemplateVersion:
    get_report_template(session, template_id)
    statement = select(ReportTemplateVersion).where(
        ReportTemplateVersion.template_id == template_id
    )
    if version_id is not None:
        statement = statement.where(ReportTemplateVersion.id == version_id)
    elif require_published:
        statement = statement.where(ReportTemplateVersion.status == "published")
    version = session.scalar(statement.order_by(ReportTemplateVersion.version.desc()))
    if version is None:
        raise PlatformNotFound("没有可用的报表模板版本")
    if require_published and version.status != "published":
        raise PlatformError("只能运行已发布的报表模板版本")
    return version


def list_report_templates(session: Session) -> list[dict[str, Any]]:
    templates = session.scalars(
        select(ReportTemplate)
        .where(ReportTemplate.status == "active")
        .order_by(ReportTemplate.name)
    )
    result = []
    for template in templates:
        version = session.scalar(
            select(ReportTemplateVersion)
            .where(
                ReportTemplateVersion.template_id == template.id,
                ReportTemplateVersion.status == "published",
            )
            .order_by(ReportTemplateVersion.version.desc())
        )
        result.append(
            {
                "id": template.id,
                "code": template.code,
                "name": template.name,
                "category": template.category,
                "status": template.status,
                "published_version_id": version.id if version else None,
                "published_version": version.version if version else None,
                "binding_count": int(
                    session.scalar(
                        select(func.count(ReportBindingPreset.id)).where(
                            ReportBindingPreset.template_id == template.id,
                            ReportBindingPreset.version_id == version.id,
                        )
                    )
                    or 0
                ) if version else 0,
                "created_at": template.created_at,
                "updated_at": template.updated_at,
            }
        )
    return result


def delete_report_template(session: Session, template_id: int) -> ReportTemplate:
    template = get_report_template(session, template_id)
    template.status = "deleted"
    session.execute(
        delete(ReportBindingPreset).where(
            ReportBindingPreset.template_id == template.id
        )
    )
    session.execute(
        delete(ReportTemplateVersion).where(
            ReportTemplateVersion.template_id == template.id
        )
    )
    session.delete(template)
    session.commit()
    return template


def report_template_detail(session: Session, template_id: int) -> dict[str, Any]:
    template = get_report_template(session, template_id)
    versions = session.scalars(
        select(ReportTemplateVersion)
        .where(ReportTemplateVersion.template_id == template.id)
        .order_by(ReportTemplateVersion.version.desc())
    )
    return {
        "id": template.id,
        "code": template.code,
        "name": template.name,
        "category": template.category,
        "status": template.status,
        "binding_count": int(
            session.scalar(
                select(func.count(ReportBindingPreset.id)).where(
                    ReportBindingPreset.template_id == template.id
                )
            )
            or 0
        ),
        "versions": [
            {
                "id": item.id,
                "version": item.version,
                "status": item.status,
                "config": item.config,
                "created_at": item.created_at,
                "published_at": item.published_at,
            }
            for item in versions
        ],
    }


def _binding_preset_validation(session: Session, preset: ReportBindingPreset) -> dict[str, str]:
    try:
        version = session.scalar(
            select(ReportTemplateVersion).where(
                ReportTemplateVersion.id == preset.version_id,
                ReportTemplateVersion.template_id == preset.template_id,
            )
        )
        if version is None:
            return {
                "validation_status": "invalid",
                "validation_message": "绑定对应的版式版本不存在",
            }
        layout_config = DesignerReportConfig.model_validate(version.config)
        runtime_binding = DesignerRuntimeBinding.model_validate(preset.runtime_binding)
        bound_config = _apply_runtime_binding(layout_config, runtime_binding)
        validate_report_config(
            session,
            bound_config,
            database_name=preset.database_name,
            table_name=preset.table_name,
        )
    except Exception as exc:  # Listing bindings should explain stale configs instead of hiding them.
        return {
            "validation_status": "invalid",
            "validation_message": str(exc) or exc.__class__.__name__,
        }
    return {
        "validation_status": "valid",
        "validation_message": "可直接使用",
    }


def _binding_preset_detail(
    preset: ReportBindingPreset,
    validation: dict[str, str] | None = None,
) -> dict[str, Any]:
    detail: dict[str, Any] = {
        "id": preset.id,
        "template_id": preset.template_id,
        "version_id": preset.version_id,
        "name": preset.name,
        "database_name": preset.database_name,
        "table_name": preset.table_name,
        "runtime_binding": preset.runtime_binding,
        "created_at": preset.created_at,
        "updated_at": preset.updated_at,
    }
    if validation is not None:
        detail.update(validation)
    return detail


def get_report_binding_preset(
    session: Session,
    *,
    template_id: int,
    binding_id: int,
) -> ReportBindingPreset:
    get_report_template(session, template_id)
    preset = session.scalar(
        select(ReportBindingPreset).where(
            ReportBindingPreset.id == binding_id,
            ReportBindingPreset.template_id == template_id,
        )
    )
    if preset is None:
        raise PlatformNotFound(f"报表绑定配置不存在: {binding_id}")
    return preset


def list_report_binding_presets(
    session: Session,
    *,
    template_id: int,
) -> list[dict[str, Any]]:
    get_report_template(session, template_id)
    presets = session.scalars(
        select(ReportBindingPreset)
        .where(ReportBindingPreset.template_id == template_id)
        .order_by(ReportBindingPreset.updated_at.desc(), ReportBindingPreset.id.desc())
    )
    return [
        _binding_preset_detail(item, _binding_preset_validation(session, item))
        for item in presets
    ]


def save_report_binding_preset(
    session: Session,
    *,
    template_id: int,
    version_id: int,
    name: str,
    database_name: str,
    table_name: str,
    runtime_binding: DesignerRuntimeBinding,
) -> dict[str, Any]:
    version = get_report_template_version(
        session,
        template_id=template_id,
        version_id=version_id,
        require_published=True,
    )
    layout_config = DesignerReportConfig.model_validate(version.config)
    if not layout_config.layout_only:
        raise PlatformError("固定报表已经包含数据规则，不需要另存绑定配置")
    bound_config = _apply_runtime_binding(layout_config, runtime_binding)
    validate_report_config(
        session,
        bound_config,
        database_name=database_name,
        table_name=table_name,
    )
    normalized_name = name.strip()
    preset = session.scalar(
        select(ReportBindingPreset).where(
            ReportBindingPreset.template_id == template_id,
            ReportBindingPreset.version_id == version_id,
            ReportBindingPreset.name == normalized_name,
        )
    )
    if preset is None:
        preset = ReportBindingPreset(
            template_id=template_id,
            version_id=version_id,
            name=normalized_name,
            database_name=database_name,
            table_name=table_name,
            runtime_binding=runtime_binding.model_dump(mode="json"),
        )
        session.add(preset)
    else:
        preset.database_name = database_name
        preset.table_name = table_name
        preset.runtime_binding = runtime_binding.model_dump(mode="json")
        preset.updated_at = utc_now()
    session.commit()
    return _binding_preset_detail(
        preset,
        {
            "validation_status": "valid",
            "validation_message": "可直接使用",
        },
    )


def delete_report_binding_preset(
    session: Session,
    *,
    template_id: int,
    binding_id: int,
) -> ReportBindingPreset:
    preset = get_report_binding_preset(
        session,
        template_id=template_id,
        binding_id=binding_id,
    )
    session.delete(preset)
    session.commit()
    return preset


def _field_expression(field_name: str):
    return FeatureRecord.properties[field_name].as_string()


def _filter_condition(rule: DesignerFilterRule):
    expression = _field_expression(rule.field)
    if rule.op == "eq":
        return expression == str(rule.value)
    if rule.op == "neq":
        return expression != str(rule.value)
    if rule.op == "in":
        return expression.in_([str(item) for item in rule.value])
    if rule.op == "starts_with":
        return expression.startswith(str(rule.value), autoescape=True)
    if rule.op == "not_starts_with":
        return ~expression.startswith(str(rule.value), autoescape=True)
    if rule.op == "contains":
        return expression.contains(str(rule.value), autoescape=True)
    if rule.op == "is_null":
        return expression.is_(None)
    if rule.op == "not_null":
        return expression.is_not(None)
    raise PlatformError(f"不支持的筛选操作: {rule.op}")


def _column_expression(column: DesignerColumn):
    conditions = [_filter_condition(rule) for rule in column.filters]
    condition = and_(*conditions) if conditions else true()
    if column.aggregation == "count":
        return func.sum(case((condition, 1), else_=0))
    if column.measure_sources:
        source_expressions = []
        for source in column.measure_sources:
            expression = cast(_field_expression(source.field), Float)
            if source.zero_is_null:
                expression = func.nullif(expression, 0.0)
            source_expressions.append(expression * _measure_source_factor(source))
        value = func.coalesce(*source_expressions, 0.0) * _measure_output_factor(column)
    else:
        value = cast(_field_expression(str(column.measure_field)), Float) * _measure_output_factor(column)
    conditional = case((condition, value), else_=None if column.aggregation == "average" else 0.0)
    return func.avg(conditional) if column.aggregation == "average" else func.sum(conditional)


def _evaluate_formulas(config: DesignerReportConfig, row: dict[str, Any]) -> None:
    columns = {column.key: column for column in config.columns}
    resolving: set[str] = set()

    def value(key: str) -> float | None:
        existing = row.get(key)
        if existing is not None:
            return float(existing)
        column = columns[key]
        if column.kind != "formula" or column.formula is None:
            return 0.0
        if key in resolving:
            raise PlatformError(f"公式运行时出现循环引用: {key}")
        resolving.add(key)
        values = [value(reference) for reference in column.formula.refs]
        resolving.remove(key)
        numeric = [0.0 if item is None else float(item) for item in values]
        if column.formula.op in {"sum", "add"}:
            result = sum(numeric)
        elif column.formula.op == "subtract":
            result = numeric[0] - numeric[1]
        elif column.formula.op == "multiply":
            result = math.prod(numeric)
        elif column.formula.op == "divide":
            result = None if numeric[1] == 0 else numeric[0] / numeric[1]
        else:
            raise PlatformError(f"不支持的公式操作: {column.formula.op}")
        if result is not None:
            result *= _measure_output_factor(column)
        row[key] = result
        return result

    for column in config.columns:
        if column.kind == "formula":
            value(column.key)


def _round_rows(rows: Iterable[dict[str, Any]], decimal_places: int) -> None:
    for row in rows:
        for key, value in list(row.items()):
            if isinstance(value, (float, int)) and key not in {"row_key"}:
                row[key] = round(float(value), decimal_places)


def _translate_group_labels(
    rows: list[dict[str, Any]],
    config: DesignerReportConfig,
    allowed: dict[str, ModelField | dict[str, Any]],
    *,
    database_name: str | None = None,
    table_name: str | None = None,
) -> None:
    row_fields = _report_row_fields(config)
    for index, field_name in enumerate(row_fields):
        metadata = _resolve_allowed_field(field_name, allowed)
        label = (
            str(metadata.get("label") or field_name)
            if isinstance(metadata, dict)
            else str(metadata.label if metadata is not None else field_name)
        )
        raw_values = []
        for row in rows:
            if row.get("row_key") == "__total__":
                continue
            parts = str(row.get("row_key") or "").split("|")
            if index < len(parts) and parts[index] not in {"", "__blank__"}:
                raw_values.append(parts[index])
        source_labels = (
            list_table_distinct_value_labels(
                database_name,
                table_name,
                field_name,
                values=raw_values,
            )
            if database_name
            and table_name
            and (
                field_name.upper() == "DLBM"
                or field_name.upper().endswith(("DM", "_CODE"))
            )
            else {}
        )
        labels = dictionary_value_labels(
            field_name,
            raw_values,
            label=label,
            source_labels=source_labels,
        )
        if not labels:
            continue
        for row in rows:
            if row.get("row_key") == "__total__":
                continue
            parts = str(row.get("row_key") or "").split("|")
            if index >= len(parts):
                continue
            raw_value = parts[index]
            translated = labels.get(raw_value)
            key = f"row_{index}"
            if not translated or row.get(key) not in {raw_value, None}:
                continue
            row[key] = translated
            if index == 0:
                row["row_label"] = translated


def _python_filter_matches(record: dict[str, Any], rule: DesignerFilterRule) -> bool:
    value = record.get(rule.field)
    if rule.op == "is_null":
        return value is None
    if rule.op == "not_null":
        return value is not None
    if value is None:
        return False
    current = str(value)
    expected = rule.value
    if rule.op == "eq":
        return current == str(expected)
    if rule.op == "neq":
        return current != str(expected)
    if rule.op == "in":
        return current in {str(item) for item in expected}
    if rule.op == "starts_with":
        return current.startswith(str(expected))
    if rule.op == "not_starts_with":
        return not current.startswith(str(expected))
    if rule.op == "contains":
        return str(expected) in current
    raise PlatformError(f"不支持的筛选操作: {rule.op}")


def _target_measure_value(record: dict[str, Any], column: DesignerColumn) -> float | None:
    if column.aggregation == "count":
        return 1.0
    if column.measure_sources:
        for source in column.measure_sources:
            raw_value = record.get(source.field)
            if raw_value is None:
                continue
            try:
                numeric = float(raw_value)
            except (TypeError, ValueError):
                continue
            if source.zero_is_null and numeric == 0:
                continue
            return numeric * _measure_source_factor(source) * _measure_output_factor(column)
        return None
    try:
        raw_value = record.get(str(column.measure_field))
        if raw_value is None:
            return None
        return float(raw_value) * _measure_output_factor(column)
    except (TypeError, ValueError):
        return None


def _report_field_names(
    config: DesignerReportConfig,
    request_filters: list[DesignerFilterRule],
) -> set[str]:
    measure_columns = [column for column in config.columns if column.kind == "measure"]
    field_names = {rule.field for rule in [*config.filters, *request_filters]}
    field_names.update(_report_row_fields(config))
    if config.statistic_unit_field:
        field_names.add(config.statistic_unit_field)
    for column in measure_columns:
        field_names.update(rule.field for rule in column.filters)
        field_names.update(source.field for source in column.measure_sources)
        if column.measure_field:
            field_names.add(column.measure_field)
    return field_names


def _aggregate_report_records(
    *,
    config: DesignerReportConfig,
    records: Iterable[dict[str, Any]],
    request_filters: list[DesignerFilterRule],
) -> list[dict[str, Any]]:
    measure_columns = [column for column in config.columns if column.kind == "measure"]
    row_fields = _report_row_fields(config)
    groups: dict[tuple[str, ...], dict[str, Any]] = {}
    for record in records:
        if not all(
            _python_filter_matches(record, rule)
            for rule in [*config.filters, *request_filters]
        ):
            continue
        raw_values = [record.get(field) for field in row_fields] if row_fields else ["__all__"]
        row_key = tuple("__blank__" if value in {None, ""} else str(value) for value in raw_values)
        display_values = [
            "未填" if value == "__blank__" else config.row_value_labels.get(value, value)
            for value in row_key
        ]
        item = groups.setdefault(
            row_key,
            {
                "row_key": "|".join(row_key),
                "row_label": display_values[0] if row_fields else "合计",
                **{f"row_{index}": value for index, value in enumerate(display_values)},
                **{column.key: 0.0 for column in measure_columns},
                **{
                    f"__count_{column.key}": 0
                    for column in measure_columns
                    if column.aggregation == "average"
                },
            },
        )
        for column in measure_columns:
            if all(_python_filter_matches(record, rule) for rule in column.filters):
                value = _target_measure_value(record, column)
                if value is None:
                    continue
                item[column.key] += value
                if column.aggregation == "average":
                    item[f"__count_{column.key}"] += 1

    rows = [groups[key] for key in sorted(groups)]
    for item in rows:
        for column in measure_columns:
            if column.aggregation == "average":
                count = int(item.get(f"__count_{column.key}") or 0)
                item[column.key] = item[column.key] / count if count else 0.0
        _evaluate_formulas(config, item)
    if not row_fields:
        if not rows:
            rows = [
                {
                    "row_key": "__total__",
                    "row_label": "合计",
                    **{column.key: 0.0 for column in measure_columns},
                }
            ]
            _evaluate_formulas(config, rows[0])
        else:
            rows[0]["row_key"] = "__total__"
            rows[0]["row_label"] = "合计"
    elif config.include_total:
        total = {
            "row_key": "__total__",
            "row_label": "合计",
            **{
                f"row_{index}": "合计" if index == 0 else ""
                for index in range(len(row_fields))
            },
            **{
                column.key: (
                    sum(
                        float(item.get(column.key) or 0) * int(item.get(f"__count_{column.key}") or 0)
                        for item in rows
                    )
                    / sum(int(item.get(f"__count_{column.key}") or 0) for item in rows)
                    if column.aggregation == "average"
                    and sum(int(item.get(f"__count_{column.key}") or 0) for item in rows)
                    else sum(float(item.get(column.key) or 0) for item in rows)
                )
                for column in measure_columns
            },
        }
        _evaluate_formulas(config, total)
        rows.insert(0, total)
    for item in rows:
        for key in [name for name in item if name.startswith("__count_")]:
            item.pop(key, None)
    return rows


def _run_target_table_report(
    session: Session,
    *,
    config: DesignerReportConfig,
    layers: list[ImportLayer],
    request_filters: list[DesignerFilterRule],
) -> list[dict[str, Any]]:
    field_names = _report_field_names(config, request_filters)
    seen_untracked_tables: set[tuple[str | None, str | None]] = set()

    def records() -> Iterable[dict[str, Any]]:
        for layer in layers:
            if layer.target_table_mode == "existing":
                table_key = (layer.target_database, layer.target_table)
                if table_key in seen_untracked_tables:
                    continue
                seen_untracked_tables.add(table_key)
            yield from iter_target_report_rows(
                session,
                layer_id=layer.id,
                field_names=field_names,
            )

    return _aggregate_report_records(
        config=config,
        records=records(),
        request_filters=request_filters,
    )


def _run_physical_table_report(
    *,
    config: DesignerReportConfig,
    database_name: str,
    table_name: str,
    batch_ids: list[int],
    request_filters: list[DesignerFilterRule],
) -> list[dict[str, Any]]:
    records = iter_physical_table_rows(
        database_name,
        table_name,
        field_names=_report_field_names(config, request_filters),
        batch_ids=batch_ids,
    )
    return _aggregate_report_records(
        config=config,
        records=records,
        request_filters=request_filters,
    )


def _report_payload(
    *,
    template: ReportTemplate,
    version: ReportTemplateVersion,
    config: DesignerReportConfig,
    workspace_id: int | None,
    batch_ids: list[int],
    layer_ids: list[int],
    rows: list[dict[str, Any]],
    database_name: str | None = None,
    table_name: str | None = None,
    statistic_unit: str = "",
) -> dict[str, Any]:
    row_fields = _report_row_fields(config)
    row_labels = config.row_labels or ([config.row_label] if row_fields else [])
    if len(row_fields) <= 1:
        columns = [{"key": "row_label", "label": row_labels[0] if row_labels else config.row_label}]
    else:
        columns = [
            {"key": f"row_{index}", "label": row_labels[index]}
            for index in range(len(row_fields))
        ]
    columns.extend({"key": column.key, "label": column.label} for column in config.columns)
    excel = dict(config.excel)
    excel.pop("title", None)
    excel.setdefault("unit_label", f"单位：{config.unit_label}" if config.unit_label else "")
    return {
        "code": template.code,
        "name": template.name,
        "template_id": template.id,
        "version_id": version.id,
        "unit_label": config.unit_label,
        "statistic_unit": statistic_unit,
        "excel": excel,
        "sheet": config.sheet.model_dump(mode="json") if config.sheet is not None else None,
        "scope": {
            "workspace_id": workspace_id,
            "database_name": database_name,
            "table_name": table_name,
            "batch_ids": batch_ids,
            "layer_ids": layer_ids,
        },
        "columns": columns,
        "rows": rows,
    }


def _apply_runtime_binding(
    config: DesignerReportConfig,
    binding: DesignerRuntimeBinding | None,
) -> DesignerReportConfig:
    if not config.layout_only:
        if binding is not None:
            raise PlatformError("固定报表模板不能覆盖数据绑定")
        return config
    if binding is None:
        raise PlatformError("该模板只保存了版式，请先完成单元格数据绑定")
    if config.sheet is None:
        raise PlatformError("版式模板缺少工作表")

    payload = config.model_dump(mode="python")
    payload.update(
        {
            "layout_only": False,
            "row_field": binding.row_fields[0] if binding.row_fields else None,
            "row_fields": binding.row_fields,
            "row_label": binding.row_labels[0] if binding.row_labels else "分类",
            "row_labels": binding.row_labels,
            "filters": [rule.model_dump(mode="python") for rule in binding.row_filters],
            "columns": [column.model_dump(mode="python") for column in binding.columns],
            "include_total": binding.include_total,
            "decimal_places": binding.decimal_places,
            "unit_label": binding.unit_label,
            "statistic_unit_field": binding.statistic_unit_field,
        }
    )
    sheet = payload["sheet"]
    sheet["repeat_row"] = binding.repeat_row
    sheet["repeat_end_row"] = binding.repeat_end_row
    cells_by_key: dict[tuple[int, int], dict[str, Any]] = {}
    for cell in sheet.get("cells", []):
        cell["binding"] = {"type": "none", "prefix": ""}
        cells_by_key[(cell["row"], cell["column"])] = cell
    for runtime_cell in binding.cells:
        if runtime_cell.binding.type == "title":
            continue
        key = (runtime_cell.row, runtime_cell.column)
        cell = cells_by_key.get(key)
        if cell is None:
            cell = {
                "row": runtime_cell.row,
                "column": runtime_cell.column,
                "value": None,
                "style": {},
                "style_modified": False,
            }
            sheet.setdefault("cells", []).append(cell)
            cells_by_key[key] = cell
        cell["binding"] = runtime_cell.binding.model_dump(mode="python")
    return DesignerReportConfig.model_validate(payload)


def run_designer_report(
    session: Session,
    *,
    template_id: int,
    request: DesignerReportRunRequest,
) -> dict[str, Any]:
    template = get_report_template(session, template_id)
    preset: ReportBindingPreset | None = None
    runtime_binding = request.runtime_binding
    version_id = request.version_id
    if request.binding_id is not None:
        if runtime_binding is not None:
            raise PlatformError("不能同时提交已保存绑定和临时绑定")
        preset = get_report_binding_preset(
            session,
            template_id=template_id,
            binding_id=request.binding_id,
        )
        if version_id is not None and version_id != preset.version_id:
            raise PlatformError("绑定配置与所选版式版本不一致")
        version_id = preset.version_id
        runtime_binding = DesignerRuntimeBinding.model_validate(preset.runtime_binding)
    version = get_report_template_version(
        session,
        template_id=template_id,
        version_id=version_id,
        require_published=True,
    )
    saved_config = DesignerReportConfig.model_validate(version.config)
    config = _apply_runtime_binding(saved_config, runtime_binding)
    source_database = request.database_name or (preset.database_name if preset else None) or config.database_name
    source_table = request.table_name or (preset.table_name if preset else None) or config.table_name
    if bool(source_database) != bool(source_table):
        raise PlatformError("运行报表时必须同时选择数据库和数据表")
    if source_database and source_table:
        validate_report_config(
            session,
            config,
            database_name=source_database,
            table_name=source_table,
        )
        allowed = _physical_allowed_fields(source_database, source_table)
        for rule in request.filters:
            _validate_filter(rule, allowed)
        rows = _run_physical_table_report(
            config=config,
            database_name=source_database,
            table_name=source_table,
            batch_ids=request.batch_ids,
            request_filters=request.filters,
        )
        _translate_group_labels(
            rows,
            config,
            allowed,
            database_name=source_database,
            table_name=source_table,
        )
        _round_rows(rows, config.decimal_places)
        statistic_unit = (request.statistic_unit or config.statistic_unit).strip()
        if not statistic_unit and config.statistic_unit_field:
            values = [
                str(value).strip()
                for value in list_table_distinct_values(
                    source_database,
                    source_table,
                    config.statistic_unit_field,
                    limit=3,
                )
                if value not in {None, ""}
            ]
            unique_values = list(dict.fromkeys(values))
            if len(unique_values) == 1:
                statistic_unit = unique_values[0]
            elif len(unique_values) > 1:
                raise PlatformError("统计单位字段包含多个值，请在运行报表时手动填写统计单位")
        return _report_payload(
            template=template,
            version=version,
            config=config,
            workspace_id=request.workspace_id,
            database_name=source_database,
            table_name=source_table,
            batch_ids=request.batch_ids,
            layer_ids=[],
            rows=rows,
            statistic_unit=statistic_unit,
        )

    validate_report_config(session, config)
    if config.model_version_id is None:
        raise PlatformError("旧版报表模板缺少数据模型")
    fields = get_model_fields(session, config.model_version_id)
    allowed = {field.target_name: field for field in fields if field.reportable}
    for rule in request.filters:
        _validate_filter(rule, allowed)
    if request.workspace_id is None:
        raise PlatformError("旧版报表模板运行时必须指定资料库")
    workspace_id = request.workspace_id
    get_workspace(session, workspace_id)

    batch_statement = select(ImportBatch.id).where(
        ImportBatch.workspace_id == workspace_id,
        ImportBatch.status.in_(["completed", "completed_with_errors"]),
    )
    if request.batch_ids:
        batch_statement = batch_statement.where(ImportBatch.id.in_(request.batch_ids))
    else:
        batch_statement = batch_statement.where(ImportBatch.is_current.is_(True))
    batch_ids = list(session.scalars(batch_statement))
    if not batch_ids:
        raise PlatformError("没有符合条件的已完成导入批次")

    layer_statement = select(ImportLayer).where(
        ImportLayer.batch_id.in_(batch_ids),
        ImportLayer.model_version_id == config.model_version_id,
        ImportLayer.status.in_(["completed", "completed_with_errors"]),
    )
    if request.layer_ids:
        layer_statement = layer_statement.where(ImportLayer.id.in_(request.layer_ids))
    layers = list(session.scalars(layer_statement))
    layer_ids = [layer.id for layer in layers]
    if not layers:
        raise PlatformError("所选批次中没有与报表数据模型匹配的图层")
    target_layers = [layer for layer in layers if layer.storage_mode == "target_table"]
    if target_layers:
        if len(target_layers) != len(layers):
            raise PlatformError("同一报表不能混合旧版存储和目标表存储")
        rows = _run_target_table_report(
            session,
            config=config,
            layers=target_layers,
            request_filters=request.filters,
        )
        _round_rows(rows, config.decimal_places)
        return _report_payload(
            template=template,
            version=version,
            config=config,
            workspace_id=workspace_id,
            batch_ids=batch_ids,
            layer_ids=layer_ids,
            rows=rows,
            statistic_unit=(request.statistic_unit or config.statistic_unit).strip(),
        )

    base_conditions = [
        FeatureRecord.workspace_id == workspace_id,
        FeatureRecord.batch_id.in_(batch_ids),
        FeatureRecord.layer_id.in_(layer_ids),
        FeatureRecord.model_version_id == config.model_version_id,
    ]
    base_conditions.extend(_filter_condition(rule) for rule in config.filters)
    base_conditions.extend(_filter_condition(rule) for rule in request.filters)
    measure_columns = [column for column in config.columns if column.kind == "measure"]
    metric_expressions = [
        _column_expression(column).label(column.key) for column in measure_columns
    ]

    row_expression = (
        _field_expression(config.row_field)
        if config.row_field
        else literal("__all__")
    )
    statement = select(row_expression.label("row_key"), *metric_expressions).where(
        *base_conditions
    )
    if config.row_field:
        statement = statement.group_by(row_expression).order_by(row_expression)
    records = session.execute(statement).mappings().all()

    rows: list[dict[str, Any]] = []
    for record in records:
        row_key = record["row_key"]
        item: dict[str, Any] = {
            "row_key": "__blank__" if row_key in {None, ""} else str(row_key),
            "row_label": (
                "未填"
                if row_key in {None, ""}
                else config.row_value_labels.get(str(row_key), str(row_key))
            ),
        }
        for column in measure_columns:
            item[column.key] = float(record[column.key] or 0)
        _evaluate_formulas(config, item)
        rows.append(item)

    if not config.row_field and rows:
        rows[0]["row_key"] = "__total__"
        rows[0]["row_label"] = "合计"
    elif config.include_total:
        total_record = session.execute(
            select(*metric_expressions).where(*base_conditions)
        ).mappings().one()
        total: dict[str, Any] = {"row_key": "__total__", "row_label": "合计"}
        for column in measure_columns:
            total[column.key] = float(total_record[column.key] or 0)
        _evaluate_formulas(config, total)
        rows.insert(0, total)
    _round_rows(rows, config.decimal_places)

    return _report_payload(
        template=template,
        version=version,
        config=config,
        workspace_id=workspace_id,
        batch_ids=batch_ids,
        layer_ids=layer_ids,
        rows=rows,
        statistic_unit=(request.statistic_unit or config.statistic_unit).strip(),
    )
