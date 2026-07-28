from __future__ import annotations

from copy import copy
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.worksheet import Worksheet

from app.paths import OUTPUT_DIR
from app.services.platform_service import PlatformError
from app.services.report_layout_service import resolve_layout_template


THIN = Side(style="thin", color="000000")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
HEADER_FILL = PatternFill("solid", fgColor="F2F4F7")


def ensure_output_dir(path: Path | None = None) -> Path:
    target = path or OUTPUT_DIR
    target.mkdir(parents=True, exist_ok=True)
    return target


def _apply_layout_cell(cell, item: dict[str, Any]) -> None:
    style = item.get("style") or {}
    cell.font = Font(
        name=style.get("font_name") or cell.font.name or "宋体",
        size=style.get("font_size") or cell.font.sz or 11,
        bold=bool(style.get("bold")),
        italic=bool(style.get("italic", cell.font.italic)),
        color=style.get("font_color") or cell.font.color,
    )
    cell.alignment = Alignment(
        horizontal=style.get("horizontal") or "center",
        vertical=style.get("vertical") or "center",
        wrap_text=style.get("wrap_text", True),
    )
    fill_color = style.get("fill_color")
    if fill_color:
        cell.fill = PatternFill("solid", fgColor=fill_color)
    elif item.get("style_modified"):
        cell.fill = PatternFill(fill_type=None)
    side_keys = ("border_left", "border_right", "border_top", "border_bottom")
    has_sides = any(style.get(key) is not None for key in side_keys)

    def border_side(name: str) -> Side:
        enabled = style.get(f"border_{name}") if has_sides else style.get("border", False)
        return THIN if enabled else Side()

    cell.border = Border(
        left=border_side("left"),
        right=border_side("right"),
        top=border_side("top"),
        bottom=border_side("bottom"),
    )


def _layout_binding_value(
    binding: dict[str, Any],
    report_data: dict[str, Any],
    row_data: dict[str, Any] | None,
) -> Any:
    binding_type = binding.get("type", "none")
    prefix = str(binding.get("prefix") or "")
    if binding_type == "title":
        return None
    elif binding_type == "statistic_unit":
        value = report_data.get("statistic_unit", "")
    elif binding_type == "unit":
        value = report_data.get("unit_label", "")
    elif binding_type == "row_field":
        index = int(binding.get("index") or 0)
        value = (row_data or {}).get(f"row_{index}")
        if value is None and index == 0:
            value = (row_data or {}).get("row_label", "")
    elif binding_type == "measure":
        value = (row_data or {}).get(str(binding.get("key") or ""), "")
    else:
        return None
    rendered = "" if value is None else value
    return f"{prefix}{rendered}" if prefix else rendered


def _layout_cell_has_border(item: dict[str, Any]) -> bool:
    style = item.get("style") or {}
    if style.get("border") is True:
        return True
    return any(
        style.get(key) is True
        for key in ("border_left", "border_right", "border_top", "border_bottom")
    )


def _layout_cell_is_meaningful(item: dict[str, Any]) -> bool:
    binding_type = (item.get("binding") or {}).get("type", "none")
    if binding_type == "title":
        return False
    if binding_type != "none":
        return True
    value = item.get("value")
    if value is not None and str(value).strip():
        return True
    style = item.get("style") or {}
    return bool(style.get("fill_color")) or _layout_cell_has_border(item)


def _layout_title_position(layout: dict[str, Any]) -> tuple[int, int, int, bool]:
    cells = [item for item in layout.get("cells", []) if _layout_cell_is_meaningful(item)]
    if not cells:
        return 1, 1, max(1, int(layout.get("columns") or 1)), True

    bordered_cells = [item for item in cells if _layout_cell_has_border(item)]
    width_cells = bordered_cells or cells
    first_used_row = min(int(item["row"]) for item in cells)
    first_column = min(int(item["column"]) for item in width_cells)
    last_column = max(int(item["column"]) for item in width_cells)
    if first_used_row == 1:
        return 1, first_column, last_column, True
    return first_used_row - 1, first_column, last_column, False


def _insert_worksheet_row(worksheet, row: int) -> None:
    merged_ranges = [
        (item.min_row, item.min_col, item.max_row, item.max_col)
        for item in worksheet.merged_cells.ranges
    ]
    for item in list(worksheet.merged_cells.ranges):
        worksheet.unmerge_cells(str(item))

    row_dimensions = {}
    for index, dimension in list(worksheet.row_dimensions.items()):
        if index >= row:
            row_dimensions[index] = copy(dimension)
            del worksheet.row_dimensions[index]

    worksheet.insert_rows(row)
    for index, dimension in row_dimensions.items():
        dimension.index = index + 1
        worksheet.row_dimensions[index + 1] = dimension

    for min_row, min_column, max_row, max_column in merged_ranges:
        if min_row >= row:
            min_row += 1
        if max_row >= row:
            max_row += 1
        worksheet.merge_cells(
            start_row=min_row,
            start_column=min_column,
            end_row=max_row,
            end_column=max_column,
        )


def _add_layout_title(
    worksheet,
    report_data: dict[str, Any],
    layout: dict[str, Any],
) -> None:
    title = str(report_data.get("name") or "").strip()
    if not title:
        return

    title_row, first_column, last_column, insert_row = _layout_title_position(layout)
    if insert_row:
        _insert_worksheet_row(worksheet, title_row)

    for merged in list(worksheet.merged_cells.ranges):
        overlaps_title = merged.min_row <= title_row <= merged.max_row
        overlaps_columns = merged.min_col <= last_column and merged.max_col >= first_column
        if overlaps_title and overlaps_columns:
            worksheet.unmerge_cells(str(merged))

    for column in range(first_column, last_column + 1):
        cell = worksheet.cell(row=title_row, column=column)
        cell.value = None
        cell.border = Border()
        cell.fill = PatternFill(fill_type=None)

    title_cell = worksheet.cell(row=title_row, column=first_column)
    title_cell.value = title
    title_cell.font = Font(name="宋体", size=16, bold=True)
    title_cell.alignment = Alignment(horizontal="center", vertical="center")
    if last_column > first_column:
        worksheet.merge_cells(
            start_row=title_row,
            start_column=first_column,
            end_row=title_row,
            end_column=last_column,
        )
    worksheet.row_dimensions[title_row].height = max(
        float(worksheet.row_dimensions[title_row].height or 0),
        28,
    )


def _copy_layout_row(ws, source_row: int, target_row: int, max_column: int) -> None:
    ws.row_dimensions[target_row].height = ws.row_dimensions[source_row].height
    for column in range(1, max_column + 1):
        source = ws.cell(row=source_row, column=column)
        target = ws.cell(row=target_row, column=column)
        target.value = source.value
        if source.has_style:
            target._style = copy(source._style)
        target.number_format = source.number_format
        target.protection = copy(source.protection)


def _export_layout_report(
    report_data: dict[str, Any],
    *,
    output_dir: Path | None,
) -> Path:
    target_dir = ensure_output_dir(output_dir)
    layout = dict(report_data["sheet"])
    template_file = layout.get("template_file")
    if template_file:
        workbook = load_workbook(resolve_layout_template(str(template_file)), keep_links=False)
        worksheet = workbook[layout["sheet_name"]] if layout.get("sheet_name") in workbook.sheetnames else workbook.active
    else:
        workbook = Workbook()
        worksheet = workbook.active
    if layout.get("sheet_name"):
        worksheet.title = str(layout["sheet_name"])
    elif not template_file:
        worksheet.title = str(report_data["code"])

    for merged in list(worksheet.merged_cells.ranges):
        worksheet.unmerge_cells(str(merged))
    for item in layout.get("cells", []):
        cell = worksheet.cell(row=int(item["row"]), column=int(item["column"]))
        cell.value = item.get("value")
        if not template_file or item.get("style_modified"):
            _apply_layout_cell(cell, item)
    for key, height in (layout.get("row_heights") or {}).items():
        worksheet.row_dimensions[int(key)].height = float(height)
    for key, width in (layout.get("column_widths") or {}).items():
        worksheet.column_dimensions[str(key)].width = float(width)

    repeat_row = layout.get("repeat_row")
    repeat_end_row = layout.get("repeat_end_row") or repeat_row
    output_rows = list(report_data.get("rows") or [])
    if repeat_row is not None:
        repeat_row = int(repeat_row)
        repeat_end_row = int(repeat_end_row)
        block_height = repeat_end_row - repeat_row + 1
        repeated = output_rows or [{}]
        extra_rows = max(0, len(repeated) - 1) * block_height
        if extra_rows:
            worksheet.insert_rows(repeat_end_row + 1, amount=extra_rows)
            for group_index in range(1, len(repeated)):
                for relative_row in range(block_height):
                    _copy_layout_row(
                        worksheet,
                        repeat_row + relative_row,
                        repeat_row + group_index * block_height + relative_row,
                        int(layout["columns"]),
                    )
    else:
        repeat_end_row = None
        block_height = 0
        repeated = []
        extra_rows = 0

    for item in layout.get("cells", []):
        binding = item.get("binding") or {"type": "none"}
        binding_type = binding.get("type", "none")
        original_row = int(item["row"])
        column = int(item["column"])
        if binding_type in {"row_field", "measure"}:
            relative_row = original_row - repeat_row
            for group_index, row_data in enumerate(repeated):
                target_row = repeat_row + group_index * block_height + relative_row
                worksheet.cell(row=target_row, column=column).value = _layout_binding_value(
                    binding,
                    report_data,
                    row_data,
                )
        elif binding_type != "none":
            target_row = original_row + extra_rows if repeat_end_row and original_row > repeat_end_row else original_row
            worksheet.cell(row=target_row, column=column).value = _layout_binding_value(
                binding,
                report_data,
                None,
            )

    for merged in layout.get("merges", []):
        start_row = int(merged["start_row"])
        end_row = int(merged["end_row"])
        start_column = int(merged["start_column"])
        end_column = int(merged["end_column"])
        inside_repeat_block = (
            repeat_row is not None
            and repeat_end_row is not None
            and start_row >= repeat_row
            and end_row <= repeat_end_row
        )
        intersects_repeat_block = (
            repeat_row is not None
            and repeat_end_row is not None
            and start_row <= repeat_end_row
            and end_row >= repeat_row
        )
        if intersects_repeat_block and not inside_repeat_block:
            raise PlatformError("合并单元格不能跨越重复数据区域边界")
        if inside_repeat_block:
            for group_index in range(max(1, len(repeated))):
                row_shift = group_index * block_height
                worksheet.merge_cells(
                    start_row=start_row + row_shift,
                    start_column=start_column,
                    end_row=end_row + row_shift,
                    end_column=end_column,
                )
        else:
            shift = extra_rows if repeat_end_row and start_row > repeat_end_row else 0
            worksheet.merge_cells(
                start_row=start_row + shift,
                start_column=start_column,
                end_row=end_row + shift,
                end_column=end_column,
            )

    _add_layout_title(worksheet, report_data, layout)
    worksheet.page_setup.orientation = layout.get("orientation", "landscape")
    worksheet.page_setup.paperSize = Worksheet.PAPERSIZE_A4
    worksheet.page_setup.fitToWidth = 1
    worksheet.page_setup.fitToHeight = 0
    worksheet.sheet_properties.pageSetUpPr.fitToPage = True
    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    path = target_dir / f"{report_data['code']}_{timestamp}.xlsx"
    workbook.save(path)
    return path


def export_report_excel(
    report_data: dict[str, Any],
    *,
    statistic_unit: str | None = None,
    output_dir: Path | None = None,
) -> Path:
    if not report_data.get("sheet"):
        raise PlatformError("报表版式缺少 Excel 工作表配置")
    report_data = {
        **report_data,
        "statistic_unit": statistic_unit or report_data.get("statistic_unit", ""),
    }
    return _export_layout_report(report_data, output_dir=output_dir)


def export_detail_excel(
    rows: Iterable[dict[str, Any]],
    columns: list[dict[str, str]],
    *,
    output_dir: Path | None = None,
) -> Path:
    target_dir = ensure_output_dir(output_dir)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet()
    ws.title = "明细"

    ws.freeze_panes = "A2"
    ws.print_title_rows = "1:1"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = Worksheet.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins = PageMargins(left=0.35, right=0.35, top=0.5, bottom=0.5)

    for idx, column in enumerate(columns, start=1):
        label_width = len(column["label"]) + 6
        ws.column_dimensions[get_column_letter(idx)].width = min(max(label_width, 12), 30)

    header = []
    for column in columns:
        cell = WriteOnlyCell(ws, value=column["label"])
        cell.font = Font(name="宋体", bold=True)
        cell.fill = HEADER_FILL
        cell.border = BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        header.append(cell)
    ws.append(header)

    max_row = 1
    for row in rows:
        cells = []
        for column in columns:
            column_key = column.get("key") or column.get("name")
            if not column_key:
                raise ValueError("明细导出列缺少 key 或 name")
            cell = WriteOnlyCell(ws, value=row.get(column_key))
            cell.border = BORDER
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cells.append(cell)
        ws.append(cells)
        max_row += 1
    max_col = max(1, len(columns))
    ws.auto_filter.ref = f"A1:{get_column_letter(max_col)}{max_row}"

    timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
    path = target_dir / f"detail_{timestamp}.xlsx"
    wb.save(path)
    return path
