from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field


class LocationFilter(BaseModel):
    xian: str | None = None
    xiang: str | None = None
    cun: str | None = None


class PivotMeasure(BaseModel):
    field: str
    unit: str | None = None
    agg: Literal["sum"] = "sum"


class PivotPreviewRequest(BaseModel):
    rows: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    measures: list[PivotMeasure] = Field(default_factory=list)
    filters: LocationFilter = Field(default_factory=LocationFilter)
    limit: int = 5000


class DetailExportRequest(BaseModel):
    fields: list[str] = Field(default_factory=list)
    filters: LocationFilter = Field(default_factory=LocationFilter)
    limit: int = 10000


class ApiError(BaseModel):
    detail: str


class WorkspaceCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    description: str | None = None
    database_action: Literal["legacy", "create", "bind"] = "legacy"
    database_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    database_action: Literal["bind"] | None = None
    database_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )


class DatabaseCreateRequest(BaseModel):
    database_name: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    display_name: str = Field(min_length=1, max_length=200)
    description: str | None = None


class DatabaseRegisterRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None


class DatabaseUpdateRequest(BaseModel):
    database_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    confirmation: str | None = Field(default=None, min_length=1, max_length=64)


class DestructiveConfirmation(BaseModel):
    confirmation: str = Field(min_length=1, max_length=64)


class BatchPurgeRequest(BaseModel):
    confirmation: str = Field(min_length=1, max_length=200)


class ManagedTableCreateRequest(BaseModel):
    table_name: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    display_name: str = Field(min_length=1, max_length=200)
    description: str | None = None


class ManagedTableUpdateRequest(BaseModel):
    table_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    confirmation: str | None = Field(default=None, min_length=1, max_length=64)


class FieldDictionaryBindingUpdate(BaseModel):
    dictionary_types: list[str] = Field(default_factory=list, max_length=10)
    label: str | None = Field(default=None, min_length=1, max_length=255)


class DictionaryStructureCreate(BaseModel):
    table_name: str = Field(
        min_length=7,
        max_length=64,
        pattern=r"^lcszy_[A-Za-z0-9_]+$",
    )
    name: str = Field(min_length=1, max_length=255)


class DictionaryStructureUpdate(BaseModel):
    table_name: str | None = Field(
        default=None,
        min_length=7,
        max_length=64,
        pattern=r"^lcszy_[A-Za-z0-9_]+$",
    )
    name: str = Field(min_length=1, max_length=255)
    confirmation: str | None = Field(default=None, min_length=1, max_length=64)


class DictionaryStructureFieldWrite(BaseModel):
    field_name: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    label: str = Field(min_length=1, max_length=255)
    data_type: Literal[
        "varchar",
        "char",
        "text",
        "integer",
        "bigint",
        "decimal",
        "double",
        "date",
        "datetime",
        "boolean",
    ]
    length: int | None = Field(default=None, ge=1, le=10000)
    precision: int | None = Field(default=None, ge=1, le=65)
    scale: int | None = Field(default=None, ge=0, le=30)
    nullable: bool = True
    dictionary_types: list[str] = Field(default_factory=list, max_length=10)
    confirmation: str | None = Field(default=None, min_length=1, max_length=64)


class DictionaryTypeCreate(BaseModel):
    dict_type: str = Field(
        min_length=1,
        max_length=50,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    dict_name: str = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=255)


class DictionaryTypeUpdate(BaseModel):
    dict_type: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    dict_name: str = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=255)
    confirmation: str | None = Field(default=None, min_length=1, max_length=50)


class DictionaryItemWrite(BaseModel):
    code: str = Field(min_length=1, max_length=50)
    name: str = Field(min_length=1, max_length=150)
    parent_code: str | None = Field(default=None, max_length=50)
    sort_no: int | None = Field(default=None, ge=1)
    note: str | None = Field(default=None, max_length=255)
    admin_region: str | None = Field(default=None, max_length=500)
    unit_type: str | None = Field(default=None, max_length=50)
    protection_level: str | None = Field(default=None, max_length=30)
    competent_department: str | None = Field(default=None, max_length=100)
    source_table: str | None = Field(default=None, max_length=10)
    source_no: int | None = Field(default=None, ge=1)
    confirmation: str | None = Field(default=None, min_length=1, max_length=50)


class ModelCreationRequest(BaseModel):
    code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)


class LayerImportPlan(BaseModel):
    layer_id: int = Field(gt=0)
    model_version_id: int | None = Field(default=None, gt=0)
    create_model: ModelCreationRequest | None = None
    field_mapping: dict[str, str] = Field(default_factory=dict)
    target_table: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    target_table_mode: Literal["create", "existing"] | None = None
    geometry_column: str | None = Field(default=None, min_length=1, max_length=64)


class ImportCommitRequest(BaseModel):
    layers: list[LayerImportPlan] = Field(default_factory=list)


class LocalImportInspectRequest(BaseModel):
    workspace_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=200)
    stage_code: str = Field(default="current", min_length=1, max_length=64)
    data_period: date | None = None
    source_path: str = Field(min_length=1)
    target_table: str | None = Field(default=None, min_length=1, max_length=64)


class DesignerFilterRule(BaseModel):
    field: str = Field(min_length=1, max_length=200)
    scope: Literal["pre", "target"] = "target"
    op: Literal[
        "eq",
        "neq",
        "in",
        "starts_with",
        "not_starts_with",
        "contains",
        "is_null",
        "not_null",
    ]
    value: Any = None


class PlatformRecordQuery(BaseModel):
    fields: list[str] = Field(min_length=1, max_length=50)
    filters: list[DesignerFilterRule] = Field(default_factory=list, max_length=20)
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=200)


class PlatformDetailExportRequest(BaseModel):
    fields: list[str] = Field(min_length=1, max_length=50)
    filters: list[DesignerFilterRule] = Field(default_factory=list, max_length=20)
    limit: int = Field(default=50000, ge=1, le=100000)
    include_source_fid: bool = True


class DesignerFormula(BaseModel):
    op: Literal["sum", "add", "subtract", "multiply", "divide"]
    refs: list[str] = Field(min_length=1)


MeasureUnit = Literal[
    "custom",
    "square_meter",
    "hectare",
    "mu",
    "hundred_hectare",
    "cubic_meter",
    "hundred_cubic_meter",
    "stem",
    "ten_thousand_stem",
    "ratio",
    "percent",
]


class DesignerMeasureSource(BaseModel):
    field: str = Field(min_length=1, max_length=200)
    unit: MeasureUnit = "custom"
    unit_label: str = Field(default="", max_length=50)
    factor: float = 1.0
    zero_is_null: bool = True


class DesignerColumn(BaseModel):
    key: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    label: str = Field(min_length=1, max_length=200)
    kind: Literal["measure", "formula"]
    measure_field: str | None = None
    measure_sources: list[DesignerMeasureSource] = Field(default_factory=list)
    aggregation: Literal["sum", "average", "count"] = "sum"
    output_unit: MeasureUnit = "custom"
    output_unit_label: str = Field(default="", max_length=50)
    factor: float = 1.0
    filters: list[DesignerFilterRule] = Field(default_factory=list)
    formula: DesignerFormula | None = None


class DesignerSheetStyle(BaseModel):
    font_name: str | None = Field(default=None, max_length=100)
    bold: bool = False
    italic: bool = False
    font_color: str | None = Field(default=None, pattern=r"^[A-Fa-f0-9]{6}$")
    font_size: float | None = Field(default=None, ge=6, le=72)
    horizontal: Literal["left", "center", "right"] = "center"
    vertical: Literal["top", "center", "bottom"] = "center"
    wrap_text: bool = True
    fill_color: str | None = Field(default=None, pattern=r"^[A-Fa-f0-9]{6}$")
    border: bool = True
    border_left: bool | None = None
    border_right: bool | None = None
    border_top: bool | None = None
    border_bottom: bool | None = None


class DesignerSheetBinding(BaseModel):
    type: Literal[
        "none",
        "title",
        "statistic_unit",
        "unit",
        "row_field",
        "measure",
    ] = "none"
    key: str | None = Field(default=None, max_length=200)
    index: int | None = Field(default=None, ge=0, le=9)
    prefix: str = Field(default="", max_length=100)


class DesignerSheetCell(BaseModel):
    row: int = Field(ge=1, le=200)
    column: int = Field(ge=1, le=100)
    value: str | int | float | None = None
    binding: DesignerSheetBinding = Field(default_factory=DesignerSheetBinding)
    style: DesignerSheetStyle = Field(default_factory=DesignerSheetStyle)
    style_modified: bool = False


class DesignerSheetMerge(BaseModel):
    start_row: int = Field(ge=1, le=200)
    start_column: int = Field(ge=1, le=100)
    end_row: int = Field(ge=1, le=200)
    end_column: int = Field(ge=1, le=100)


class DesignerSheetConfig(BaseModel):
    rows: int = Field(default=12, ge=1, le=200)
    columns: int = Field(default=12, ge=1, le=100)
    cells: list[DesignerSheetCell] = Field(default_factory=list, max_length=20000)
    merges: list[DesignerSheetMerge] = Field(default_factory=list, max_length=500)
    repeat_row: int | None = Field(default=None, ge=1, le=200)
    repeat_end_row: int | None = Field(default=None, ge=1, le=200)
    template_file: str | None = Field(
        default=None,
        max_length=100,
        pattern=r"^[A-Za-z0-9_-]+\.xlsx$",
    )
    sheet_name: str | None = Field(default=None, max_length=31)
    row_heights: dict[str, float] = Field(default_factory=dict)
    column_widths: dict[str, float] = Field(default_factory=dict)
    orientation: Literal["portrait", "landscape"] = "landscape"


class DesignerReportConfig(BaseModel):
    layout_only: bool = False
    model_version_id: int | None = Field(default=None, gt=0)
    database_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    table_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    title: str = Field(min_length=1, max_length=300)
    row_field: str | None = None
    row_fields: list[str] = Field(default_factory=list, max_length=10)
    row_label: str = Field(default="分类", min_length=1, max_length=200)
    row_labels: list[str] = Field(default_factory=list, max_length=10)
    row_value_labels: dict[str, str] = Field(default_factory=dict)
    filters: list[DesignerFilterRule] = Field(default_factory=list)
    columns: list[DesignerColumn] = Field(default_factory=list, max_length=100)
    include_total: bool = True
    decimal_places: int = Field(default=2, ge=0, le=8)
    unit_label: str = Field(default="", max_length=100)
    statistic_unit: str = Field(default="", max_length=200)
    statistic_unit_field: str | None = Field(default=None, max_length=200)
    excel: dict[str, Any] = Field(default_factory=dict)
    sheet: DesignerSheetConfig | None = None


class DesignerRuntimeCellBinding(BaseModel):
    row: int = Field(ge=1, le=200)
    column: int = Field(ge=1, le=100)
    binding: DesignerSheetBinding


class DesignerRuntimeBinding(BaseModel):
    row_fields: list[str] = Field(default_factory=list, max_length=10)
    row_labels: list[str] = Field(default_factory=list, max_length=10)
    row_filters: list[DesignerFilterRule] = Field(default_factory=list, max_length=10)
    columns: list[DesignerColumn] = Field(min_length=1, max_length=100)
    include_total: bool = False
    decimal_places: int = Field(default=2, ge=0, le=8)
    unit_label: str = Field(default="", max_length=100)
    statistic_unit_field: str | None = Field(default=None, max_length=200)
    repeat_row: int | None = Field(default=None, ge=1, le=200)
    repeat_end_row: int | None = Field(default=None, ge=1, le=200)
    cells: list[DesignerRuntimeCellBinding] = Field(default_factory=list, max_length=500)


class DesignerBindingPresetSave(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    version_id: int = Field(gt=0)
    database_name: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    table_name: str = Field(
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    runtime_binding: DesignerRuntimeBinding


class DesignerTemplateCreate(BaseModel):
    code: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(min_length=1, max_length=200)
    category: str = Field(default="custom", min_length=1, max_length=100)
    config: DesignerReportConfig
    publish: bool = True


class DesignerTemplateVersionCreate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    config: DesignerReportConfig
    publish: bool = False
    preserve_bindings: bool = True


class DesignerReportRunRequest(BaseModel):
    workspace_id: int | None = Field(default=None, gt=0)
    database_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    table_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*$",
    )
    batch_ids: list[int] = Field(default_factory=list)
    layer_ids: list[int] = Field(default_factory=list)
    filters: list[DesignerFilterRule] = Field(default_factory=list)
    statistic_unit: str | None = Field(default=None, max_length=200)
    version_id: int | None = Field(default=None, gt=0)
    binding_id: int | None = Field(default=None, gt=0)
    runtime_binding: DesignerRuntimeBinding | None = None


def model_to_dict(model: BaseModel, *, exclude_none: bool = True) -> dict[str, Any]:
    if hasattr(model, "model_dump"):
        return model.model_dump(exclude_none=exclude_none)
    return model.dict(exclude_none=exclude_none)
