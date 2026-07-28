from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

import xlrd
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Protection, Side
from openpyxl.styles.colors import Color
from xlrd.biffh import (
    XL_CELL_BLANK,
    XL_CELL_BOOLEAN,
    XL_CELL_DATE,
    XL_CELL_EMPTY,
    XL_CELL_ERROR,
)

from app.paths import TEMPLATE_DIR
from app.services.platform_service import PlatformError


REPORT_TEMPLATE_DIR = TEMPLATE_DIR / "designer"
MAX_TEMPLATE_BYTES = 20 * 1024 * 1024
SUPPORTED_TEMPLATE_SUFFIXES = {".xls", ".xlsx"}

XLS_FILL_PATTERNS = {
    1: "solid",
    2: "mediumGray",
    3: "darkGray",
    4: "lightGray",
    5: "darkHorizontal",
    6: "darkVertical",
    7: "darkDown",
    8: "darkUp",
    9: "darkGrid",
    10: "darkTrellis",
    11: "lightHorizontal",
    12: "lightVertical",
    13: "lightDown",
    14: "lightUp",
    15: "lightGrid",
    16: "lightTrellis",
    17: "gray125",
    18: "gray0625",
}
XLS_BORDER_STYLES = {
    1: "thin",
    2: "medium",
    3: "dashed",
    4: "dotted",
    5: "thick",
    6: "double",
    7: "hair",
    8: "mediumDashed",
    9: "dashDot",
    10: "mediumDashDot",
    11: "dashDotDot",
    12: "mediumDashDotDot",
    13: "slantDashDot",
}


def _rgb(color: Color | None) -> str | None:
    if color is None or color.type != "rgb" or not color.rgb:
        return None
    return str(color.rgb)[-6:]


def _xls_rgb(workbook: xlrd.book.Book, color_index: int | None) -> str | None:
    if color_index is None or color_index in {64, 65, 0x7FFF}:
        return None
    color = workbook.colour_map.get(color_index)
    if not color:
        return None
    return "".join(f"{component:02X}" for component in color)


def _xls_side(workbook: xlrd.book.Book, style_index: int, color_index: int) -> Side:
    style = XLS_BORDER_STYLES.get(style_index)
    return Side(style=style, color=_xls_rgb(workbook, color_index) if style else None)


def _apply_xls_style(
    workbook: xlrd.book.Book,
    source_cell: xlrd.sheet.Cell,
    target_cell: Any,
) -> None:
    if source_cell.xf_index is None or source_cell.xf_index >= len(workbook.xf_list):
        return
    xf = workbook.xf_list[source_cell.xf_index]
    font = workbook.font_list[xf.font_index]
    target_cell.font = Font(
        name=font.name or None,
        size=font.height / 20 if font.height else None,
        bold=bool(font.bold),
        italic=bool(font.italic),
        underline="single" if font.underlined else None,
        strike=bool(font.struck_out),
        color=_xls_rgb(workbook, font.colour_index),
    )

    horizontal = {
        0: "general",
        1: "left",
        2: "center",
        3: "right",
        5: "fill",
        6: "justify",
        7: "centerContinuous",
    }.get(xf.alignment.hor_align, "general")
    vertical = {0: "top", 1: "center", 2: "bottom", 3: "justify"}.get(
        xf.alignment.vert_align,
        "bottom",
    )
    rotation = xf.alignment.rotation
    target_cell.alignment = Alignment(
        horizontal=horizontal,
        vertical=vertical,
        wrap_text=bool(xf.alignment.text_wrapped),
        text_rotation=rotation if 0 <= rotation <= 180 or rotation == 255 else 0,
    )

    fill_pattern = XLS_FILL_PATTERNS.get(xf.background.fill_pattern)
    if fill_pattern:
        target_cell.fill = PatternFill(
            fill_type=fill_pattern,
            fgColor=_xls_rgb(workbook, xf.background.pattern_colour_index) or "FFFFFF",
            bgColor=_xls_rgb(workbook, xf.background.background_colour_index) or "FFFFFF",
        )

    border = xf.border
    target_cell.border = Border(
        left=_xls_side(workbook, border.left_line_style, border.left_colour_index),
        right=_xls_side(workbook, border.right_line_style, border.right_colour_index),
        top=_xls_side(workbook, border.top_line_style, border.top_colour_index),
        bottom=_xls_side(workbook, border.bottom_line_style, border.bottom_colour_index),
    )
    number_format = workbook.format_map.get(xf.format_key)
    if number_format and number_format.format_str:
        target_cell.number_format = number_format.format_str
    target_cell.protection = Protection(
        locked=bool(xf.protection.cell_locked),
        hidden=bool(xf.protection.formula_hidden),
    )


def _xls_cell_value(workbook: xlrd.book.Book, cell: xlrd.sheet.Cell) -> Any:
    if cell.ctype in {XL_CELL_EMPTY, XL_CELL_BLANK}:
        return None
    if cell.ctype == XL_CELL_DATE:
        return xlrd.xldate_as_datetime(cell.value, workbook.datemode)
    if cell.ctype == XL_CELL_BOOLEAN:
        return bool(cell.value)
    if cell.ctype == XL_CELL_ERROR:
        return f"#{xlrd.error_text_from_code.get(cell.value, 'ERROR')}"
    return cell.value


def _convert_xls_to_xlsx(content: bytes) -> bytes:
    try:
        source = xlrd.open_workbook(file_contents=content, formatting_info=True)
    except Exception as exc:
        raise PlatformError(f"无法读取旧版 XLS 模板: {exc}") from exc
    try:
        if source.nsheets < 1:
            raise PlatformError("旧版 XLS 模板中没有工作表")
        source_sheet = source.sheet_by_index(0)
        if source_sheet.nrows > 200 or source_sheet.ncols > 100:
            raise PlatformError("Excel 模板最大支持 200 行、100 列")

        target = Workbook()
        target_sheet = target.active
        target_sheet.title = (source_sheet.name or "报表")[:31]
        target_sheet.page_setup.orientation = "landscape"
        target_sheet.sheet_view.showGridLines = source_sheet.show_grid_lines

        for row_index in range(source_sheet.nrows):
            for column_index in range(source_sheet.ncols):
                source_cell = source_sheet.cell(row_index, column_index)
                target_cell = target_sheet.cell(
                    row=row_index + 1,
                    column=column_index + 1,
                    value=_xls_cell_value(source, source_cell),
                )
                _apply_xls_style(source, source_cell, target_cell)

        for row_index, row_info in source_sheet.rowinfo_map.items():
            if row_info.height:
                target_sheet.row_dimensions[row_index + 1].height = row_info.height / 20
            target_sheet.row_dimensions[row_index + 1].hidden = bool(row_info.hidden)
        for column_index, column_info in source_sheet.colinfo_map.items():
            column_letter = target_sheet.cell(row=1, column=column_index + 1).column_letter
            target_sheet.column_dimensions[column_letter].width = column_info.width / 256
            target_sheet.column_dimensions[column_letter].hidden = bool(column_info.hidden)

        for row_low, row_high, column_low, column_high in source_sheet.merged_cells:
            target_sheet.merge_cells(
                start_row=row_low + 1,
                end_row=row_high,
                start_column=column_low + 1,
                end_column=column_high,
            )

        output = BytesIO()
        target.save(output)
        return output.getvalue()
    finally:
        source.release_resources()


def import_excel_layout(content: bytes, filename: str) -> dict[str, Any]:
    suffix = Path(filename).suffix.casefold()
    if suffix not in SUPPORTED_TEMPLATE_SUFFIXES:
        raise PlatformError("版式模板只支持 .xls 或 .xlsx 文件")
    if not content:
        raise PlatformError("上传的 Excel 模板为空")
    if len(content) > MAX_TEMPLATE_BYTES:
        raise PlatformError("Excel 版式模板不能超过 20 MB")
    workbook_content = _convert_xls_to_xlsx(content) if suffix == ".xls" else content
    try:
        workbook = load_workbook(BytesIO(workbook_content), data_only=False, keep_links=False)
    except Exception as exc:
        raise PlatformError(f"无法读取 Excel 版式模板: {exc}") from exc
    worksheet = workbook.active
    max_row = max(worksheet.max_row, 8)
    max_column = max(worksheet.max_column, 8)
    for merged in worksheet.merged_cells.ranges:
        max_row = max(max_row, merged.max_row)
        max_column = max(max_column, merged.max_col)
    if max_row > 200 or max_column > 100:
        raise PlatformError("Excel 模板最大支持 200 行、100 列")

    cells = []
    for row in worksheet.iter_rows(min_row=1, max_row=max_row, min_col=1, max_col=max_column):
        for cell in row:
            if cell.hyperlink is not None:
                raise PlatformError(f"Excel 模板不能包含外部超链接: {cell.coordinate}")
            if cell.data_type == "f":
                formula = str(cell.value or "").upper()
                if "[" in formula or any(name in formula for name in ("HYPERLINK(", "WEBSERVICE(", "DDE(")):
                    raise PlatformError(f"Excel 模板包含不安全的外部公式: {cell.coordinate}")
            if cell.value is None and not cell.has_style:
                continue
            cells.append(
                {
                    "row": cell.row,
                    "column": cell.column,
                    "value": cell.value,
                    "binding": {"type": "none", "prefix": ""},
                    "style": {
                        "font_name": cell.font.name,
                        "bold": bool(cell.font.bold),
                        "italic": bool(cell.font.italic),
                        "font_color": _rgb(cell.font.color),
                        "font_size": float(cell.font.sz) if cell.font.sz else None,
                        "horizontal": cell.alignment.horizontal
                        if cell.alignment.horizontal in {"left", "center", "right"}
                        else "center",
                        "vertical": cell.alignment.vertical
                        if cell.alignment.vertical in {"top", "center", "bottom"}
                        else "center",
                        "wrap_text": cell.alignment.wrap_text is not False,
                        "fill_color": _rgb(cell.fill.fgColor) if cell.fill.fill_type == "solid" else None,
                        "border": any(
                            side.style
                            for side in (cell.border.left, cell.border.right, cell.border.top, cell.border.bottom)
                        ),
                        "border_left": bool(cell.border.left.style),
                        "border_right": bool(cell.border.right.style),
                        "border_top": bool(cell.border.top.style),
                        "border_bottom": bool(cell.border.bottom.style),
                    },
                    "style_modified": False,
                }
            )

    template_name = f"layout_{uuid4().hex}.xlsx"
    REPORT_TEMPLATE_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_TEMPLATE_DIR / template_name).write_bytes(workbook_content)
    return {
        "rows": max_row,
        "columns": max_column,
        "cells": cells,
        "merges": [
            {
                "start_row": item.min_row,
                "start_column": item.min_col,
                "end_row": item.max_row,
                "end_column": item.max_col,
            }
            for item in worksheet.merged_cells.ranges
        ],
        "repeat_row": None,
        "repeat_end_row": None,
        "template_file": template_name,
        "sheet_name": worksheet.title,
        "row_heights": {
            str(index): float(dimension.height)
            for index, dimension in worksheet.row_dimensions.items()
            if dimension.height is not None
        },
        "column_widths": {
            str(key): float(dimension.width)
            for key, dimension in worksheet.column_dimensions.items()
            if dimension.width is not None
        },
        "orientation": worksheet.page_setup.orientation
        if worksheet.page_setup.orientation in {"portrait", "landscape"}
        else "landscape",
    }


def resolve_layout_template(filename: str) -> Path:
    candidate = (REPORT_TEMPLATE_DIR / filename).resolve()
    root = REPORT_TEMPLATE_DIR.resolve()
    if candidate.parent != root or candidate.suffix.casefold() != ".xlsx":
        raise PlatformError("Excel 版式模板路径无效")
    if not candidate.exists():
        raise PlatformError("Excel 版式模板文件不存在")
    return candidate
