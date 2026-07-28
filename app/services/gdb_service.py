from __future__ import annotations

import base64
import csv
import hashlib
import json
import re
import shutil
import stat
import zipfile
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path, PurePosixPath
from typing import Any, Iterator

import fiona
import yaml
from openpyxl import load_workbook
from shapely.geometry import shape

from app.paths import CONFIG_DIR


class GdbError(ValueError):
    pass


def _load_field_aliases() -> dict[str, str]:
    path = CONFIG_DIR / "field_aliases.yaml"
    if not path.exists():
        return {}
    payload = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    fields = payload.get("fields", {})
    if not isinstance(fields, dict):
        raise GdbError("字段别名配置 fields 必须是对象")
    return {
        str(source_name).upper(): str(label)
        for source_name, label in fields.items()
        if source_name and label
    }


FIELD_ALIASES = _load_field_aliases()

DIRECT_UPLOAD_EXTENSIONS = {".gpkg", ".geojson", ".json", ".csv", ".xlsx"}
SUPPORTED_UPLOAD_EXTENSIONS = DIRECT_UPLOAD_EXTENSIONS | {".zip"}
SUPPORTED_UPLOAD_LABEL = ".gdb.zip、Shapefile.zip、.gpkg、.geojson、.json、.csv、.xlsx"


SEMANTIC_FIELDS = {
    "BSM": "source_id",
    "XIAN": "xian",
    "XIANG": "xiang",
    "XIANG_C": "xiang_name",
    "CUN": "cun",
    "CUN_C": "cun_name",
    "LD_QS": "land_ownership",
    "TDSYQS": "land_use_ownership",
    "LMQS": "forest_ownership",
    "LMSYQS": "forest_use_ownership",
    "DLBM": "land_category_code",
    "DLMC": "land_category_name",
    "DI_LEI": "land_class_code",
    "ZBFGLX": "vegetation_cover_type",
    "LIN_ZHONG": "forest_type",
    "YOU_SHI_SZ": "dominant_tree_species",
    "LING_ZU": "age_group",
    "XBMJ_GQ": "area",
    "XBMJ": "area",
    "ZSMJ": "area",
    "TBDLMJ": "area",
    "TBMJ": "area",
    "HUO_LM_XJ": "volume",
    "SLXJ": "volume",
    "YSSZXJ": "volume",
    "SSZZS": "trees",
    "MEI_GQ_ZS": "trees_per_ha",
    "SJNF": "data_year",
}


def normalize_target_name(source_name: str, ordinal: int, used: set[str]) -> str:
    value = re.sub(r"[^a-zA-Z0-9_]+", "_", source_name.strip()).strip("_").lower()
    if not value:
        value = f"field_{ordinal}"
    if value[0].isdigit():
        value = f"field_{value}"
    candidate = value
    suffix = 2
    while candidate in used:
        candidate = f"{value}_{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def parse_fiona_type(source_type: str) -> dict[str, Any]:
    base, _, detail = source_type.partition(":")
    normalized = base.lower()
    data_type = {
        "str": "string",
        "int": "integer",
        "int16": "integer",
        "int32": "integer",
        "int64": "integer",
        "float": "number",
        "float32": "number",
        "float64": "number",
        "date": "date",
        "datetime": "datetime",
        "time": "time",
        "bool": "boolean",
        "bytes": "binary",
    }.get(normalized, "string")
    length = None
    precision = None
    scale = None
    if detail:
        parts = detail.split(".", 1)
        if parts[0].isdigit():
            if data_type == "string":
                length = int(parts[0])
            else:
                precision = int(parts[0])
        if len(parts) == 2 and parts[1].isdigit():
            scale = int(parts[1])
    return {
        "source_type": source_type,
        "data_type": data_type,
        "length": length,
        "precision": precision,
        "scale": scale,
    }


def layer_fingerprint(*, geometry_type: str | None, srid: int | None, fields: list[dict[str, Any]]) -> str:
    payload = {
        "geometry_type": geometry_type,
        "srid": srid,
        "fields": sorted(
            (
                {
                    "source_name": item["source_name"].casefold(),
                    "source_type": item["source_type"].casefold(),
                }
                for item in fields
            ),
            key=lambda item: item["source_name"],
        ),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _field_definition(
    source_name: str,
    source_type: str,
    ordinal: int,
    used: set[str],
) -> dict[str, Any]:
    return {
        "source_name": source_name,
        "target_name": normalize_target_name(source_name, ordinal, used),
        "label": FIELD_ALIASES.get(source_name.upper(), source_name),
        "ordinal": ordinal,
        "nullable": True,
        "semantic_key": SEMANTIC_FIELDS.get(source_name.upper()),
        **parse_fiona_type(source_type),
    }


def _finalize_inspection(path: Path, layers: list[dict[str, Any]], source_format: str) -> dict[str, Any]:
    if not layers:
        raise GdbError("数据源中没有可读取的图层或工作表")
    archive_payload = [
        {"name": item["name"], "fingerprint": item["fingerprint"]}
        for item in sorted(layers, key=lambda item: item["name"])
    ]
    fingerprint = hashlib.sha256(
        json.dumps(archive_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()
    return {
        "path": str(path),
        "format": source_format,
        "fingerprint": fingerprint,
        "layers": layers,
    }


def _inspect_vector_datasource(path: Path) -> dict[str, Any]:
    try:
        layer_names = fiona.listlayers(path)
    except Exception as exc:
        raise GdbError(f"无法打开空间数据源: {exc}") from exc
    layers: list[dict[str, Any]] = []
    for layer_name in layer_names:
        try:
            with fiona.open(path, layer=layer_name) as source:
                used: set[str] = set()
                fields = [
                    _field_definition(str(source_name), str(source_type), ordinal, used)
                    for ordinal, (source_name, source_type) in enumerate(
                        source.schema.get("properties", {}).items(), start=1
                    )
                ]
                geometry_type = source.schema.get("geometry")
                srid = source.crs.to_epsg() if source.crs else None
                layers.append(
                    {
                        "name": layer_name,
                        "driver": source.driver,
                        "feature_count": len(source),
                        "geometry_type": geometry_type,
                        "srid": srid,
                        "crs_wkt": source.crs_wkt,
                        "bounds": list(source.bounds) if source.bounds else None,
                        "fingerprint": layer_fingerprint(
                            geometry_type=geometry_type,
                            srid=srid,
                            fields=fields,
                        ),
                        "fields": fields,
                    }
                )
        except Exception as exc:
            raise GdbError(f"读取图层 {layer_name} 失败: {exc}") from exc
    driver = str(layers[0]["driver"]) if layers else "vector"
    return _finalize_inspection(path, layers, driver)


def _normalize_headers(values: tuple[Any, ...] | list[Any]) -> list[str]:
    headers: list[str] = []
    seen: set[str] = set()
    for ordinal, value in enumerate(values, start=1):
        header = str(value).strip() if value not in {None, ""} else f"column_{ordinal}"
        folded = header.casefold()
        if folded in seen:
            raise GdbError(f"属性表包含重复字段名: {header}")
        seen.add(folded)
        headers.append(header)
    if not headers:
        raise GdbError("属性表没有表头")
    return headers


def _parse_text_value(value: str | None) -> Any:
    if value is None:
        return None
    text_value = value.strip()
    if not text_value:
        return None
    lowered = text_value.casefold()
    if lowered in {"true", "false"}:
        return lowered == "true"
    if re.fullmatch(r"[+-]?\d+", text_value):
        digits = text_value.lstrip("+-")
        if len(digits) == 1 or not digits.startswith("0"):
            try:
                return int(text_value)
            except ValueError:
                pass
    if re.fullmatch(r"[+-]?(?:\d+\.\d*|\d*\.\d+)(?:[eE][+-]?\d+)?", text_value):
        try:
            return float(text_value)
        except ValueError:
            pass
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}(?:[T ][0-9:.+-]+)?", text_value):
        try:
            parsed = datetime.fromisoformat(text_value)
            return parsed.date() if "T" not in text_value and " " not in text_value else parsed
        except ValueError:
            pass
    return text_value


def _inferred_source_type(values: list[Any]) -> str:
    kinds: set[str] = set()
    max_length = 1
    for value in values:
        if value is None:
            continue
        max_length = max(max_length, len(str(value)))
        if isinstance(value, bool):
            kinds.add("boolean")
        elif isinstance(value, int):
            kinds.add("integer")
        elif isinstance(value, float):
            kinds.add("number")
        elif isinstance(value, datetime):
            kinds.add("datetime")
        elif isinstance(value, date):
            kinds.add("date")
        else:
            kinds.add("string")
    if not kinds or "string" in kinds:
        return f"str:{min(max_length, 65535)}"
    if kinds <= {"integer"}:
        return "int64"
    if kinds <= {"integer", "number"}:
        return "float64"
    if kinds <= {"boolean"}:
        return "bool"
    if kinds <= {"date"}:
        return "date"
    if kinds <= {"date", "datetime"}:
        return "datetime"
    return f"str:{min(max_length, 65535)}"


def _tabular_fields(headers: list[str], sample_rows: list[list[Any]]) -> list[dict[str, Any]]:
    used: set[str] = set()
    fields = []
    for ordinal, header in enumerate(headers, start=1):
        values = [row[ordinal - 1] if ordinal <= len(row) else None for row in sample_rows]
        fields.append(
            _field_definition(header, _inferred_source_type(values), ordinal, used)
        )
    return fields


def _tabular_layer(
    *,
    name: str,
    driver: str,
    feature_count: int,
    fields: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "name": name,
        "driver": driver,
        "feature_count": feature_count,
        "geometry_type": None,
        "srid": None,
        "crs_wkt": None,
        "bounds": None,
        "fingerprint": layer_fingerprint(geometry_type=None, srid=None, fields=fields),
        "fields": fields,
    }


def _csv_settings(path: Path) -> tuple[str, str]:
    payload = path.read_bytes()[:131072]
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            sample = payload.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise GdbError("CSV 编码无法识别，请转换为 UTF-8 或 GB18030")
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
    except csv.Error:
        delimiter = ","
    return encoding, delimiter


def _inspect_csv(path: Path) -> dict[str, Any]:
    encoding, delimiter = _csv_settings(path)
    with path.open("r", encoding=encoding, newline="") as stream:
        reader = csv.reader(stream, delimiter=delimiter)
        try:
            headers = _normalize_headers(next(reader))
        except StopIteration as exc:
            raise GdbError("CSV 文件为空") from exc
        sample_rows: list[list[Any]] = []
        feature_count = 0
        for row_number, row in enumerate(reader, start=2):
            if not any(str(value).strip() for value in row):
                continue
            if len(row) > len(headers) and any(value.strip() for value in row[len(headers):]):
                raise GdbError(f"CSV 第 {row_number} 行字段数超过表头")
            converted = [_parse_text_value(value) for value in row[: len(headers)]]
            converted.extend([None] * (len(headers) - len(converted)))
            feature_count += 1
            if len(sample_rows) < 500:
                sample_rows.append(converted)
    layer = _tabular_layer(
        name=path.stem,
        driver=f"CSV ({encoding})",
        feature_count=feature_count,
        fields=_tabular_fields(headers, sample_rows),
    )
    return _finalize_inspection(path, [layer], "CSV")


def _inspect_xlsx(path: Path) -> dict[str, Any]:
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise GdbError(f"无法打开 Excel 文件: {exc}") from exc
    layers: list[dict[str, Any]] = []
    try:
        for worksheet in workbook.worksheets:
            rows = worksheet.iter_rows(values_only=True)
            header_values = next((row for row in rows if any(value is not None for value in row)), None)
            if header_values is None:
                continue
            headers = _normalize_headers(header_values)
            sample_rows: list[list[Any]] = []
            feature_count = 0
            for row in rows:
                values = list(row[: len(headers)])
                if not any(value is not None and value != "" for value in values):
                    continue
                values.extend([None] * (len(headers) - len(values)))
                feature_count += 1
                if len(sample_rows) < 500:
                    sample_rows.append(values)
            layers.append(
                _tabular_layer(
                    name=worksheet.title,
                    driver="XLSX",
                    feature_count=feature_count,
                    fields=_tabular_fields(headers, sample_rows),
                )
            )
    finally:
        workbook.close()
    return _finalize_inspection(path, layers, "XLSX")


def inspect_datasource(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise GdbError(f"数据源不存在: {path}")
    suffix = path.suffix.lower()
    if suffix == ".csv":
        try:
            return _inspect_csv(path)
        except GdbError:
            raise
        except UnicodeDecodeError as exc:
            raise GdbError("CSV 编码不一致，请转换为 UTF-8 或 GB18030") from exc
        except (OSError, csv.Error) as exc:
            raise GdbError(f"读取 CSV 文件失败: {exc}") from exc
    if suffix == ".xlsx":
        return _inspect_xlsx(path)
    return _inspect_vector_datasource(path)


def _safe_extract_archive(
    archive_path: Path,
    destination: Path,
    *,
    max_uncompressed_bytes: int,
) -> None:
    if not zipfile.is_zipfile(archive_path):
        raise GdbError("上传文件不是有效的 ZIP 压缩包")
    destination.mkdir(parents=True, exist_ok=True)
    destination_root = destination.resolve()
    total_size = 0

    with zipfile.ZipFile(archive_path) as archive:
        for member in archive.infolist():
            relative = PurePosixPath(member.filename.replace("\\", "/"))
            if relative.is_absolute() or ".." in relative.parts:
                raise GdbError(f"压缩包包含不安全路径: {member.filename}")
            unix_mode = member.external_attr >> 16
            if stat.S_ISLNK(unix_mode):
                raise GdbError(f"压缩包包含符号链接: {member.filename}")
            total_size += member.file_size
            if total_size > max_uncompressed_bytes:
                raise GdbError("压缩包解压后的大小超过系统限制")
            if member.file_size and member.compress_size == 0:
                raise GdbError("压缩包包含异常压缩条目")
            if member.compress_size and member.file_size / member.compress_size > 1000:
                raise GdbError("压缩包压缩比异常，已拒绝解压")
            target = (destination / Path(*relative.parts)).resolve()
            try:
                target.relative_to(destination_root)
            except ValueError as exc:
                raise GdbError(f"压缩包包含越界路径: {member.filename}") from exc
        archive.extractall(destination)


def extract_gdb_archive(
    archive_path: Path,
    destination: Path,
    *,
    max_uncompressed_bytes: int,
) -> Path:
    _safe_extract_archive(
        archive_path,
        destination,
        max_uncompressed_bytes=max_uncompressed_bytes,
    )

    gdb_directories = sorted(
        path for path in destination.rglob("*.gdb") if path.is_dir()
    )
    if len(gdb_directories) != 1:
        raise GdbError("压缩包必须且只能包含一个 .gdb 目录")
    return gdb_directories[0]


def select_supported_directory_source(directory: Path) -> Path:
    return _select_supported_tree_source(directory, container_label="文件夹")


def _select_supported_tree_source(root: Path, *, container_label: str) -> Path:
    gdb_directories = sorted(path for path in root.rglob("*.gdb") if path.is_dir())
    if gdb_directories:
        if len(gdb_directories) != 1:
            raise GdbError(f"{container_label}包含多个 .gdb 目录，请分别导入")
        gdb_path = gdb_directories[0]
        extra_sources = []
        for item in root.rglob("*"):
            if not item.is_file() or item.suffix.lower() not in DIRECT_UPLOAD_EXTENSIONS | {".shp"}:
                continue
            try:
                item.resolve().relative_to(gdb_path.resolve())
            except ValueError:
                extra_sources.append(item)
        if extra_sources:
            raise GdbError(f"{container_label}同时包含 GDB 和其它数据源，请分别导入")
        return gdb_path

    shapefiles = sorted(root.rglob("*.shp"))
    if shapefiles:
        parents = {path.parent.resolve() for path in shapefiles}
        if len(parents) != 1:
            raise GdbError(f"Shapefile {container_label}中的图层必须位于同一目录")
        parent = parents.pop()
        available = {
            (item.stem.casefold(), item.suffix.casefold())
            for item in parent.iterdir()
            if item.is_file()
        }
        for shapefile in shapefiles:
            stem = shapefile.stem.casefold()
            missing = [suffix for suffix in (".shx", ".dbf") if (stem, suffix) not in available]
            if missing:
                raise GdbError(
                    f"Shapefile {shapefile.name} 缺少必要文件: {', '.join(missing)}"
                )
        return parent

    direct_files = sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in DIRECT_UPLOAD_EXTENSIONS
    )
    if len(direct_files) == 1:
        return direct_files[0]
    if direct_files:
        raise GdbError(f"{container_label}包含多个独立数据文件，请分别导入")
    raise GdbError(f"{container_label}中没有支持的数据源，支持格式：{SUPPORTED_UPLOAD_LABEL}")


def extract_supported_archive(
    archive_path: Path,
    destination: Path,
    *,
    max_uncompressed_bytes: int,
) -> Path:
    _safe_extract_archive(
        archive_path,
        destination,
        max_uncompressed_bytes=max_uncompressed_bytes,
    )
    return _select_supported_tree_source(destination, container_label="压缩包")


def prepare_uploaded_source(
    uploaded_path: Path,
    extraction_directory: Path,
    *,
    max_uncompressed_bytes: int,
) -> Path:
    suffix = uploaded_path.suffix.lower()
    if suffix == ".zip":
        return extract_supported_archive(
            uploaded_path,
            extraction_directory,
            max_uncompressed_bytes=max_uncompressed_bytes,
        )
    if suffix in DIRECT_UPLOAD_EXTENSIONS:
        return uploaded_path
    raise GdbError(f"不支持的文件格式，当前支持：{SUPPORTED_UPLOAD_LABEL}")


def to_json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bytes):
        return {"encoding": "base64", "value": base64.b64encode(value).decode("ascii")}
    if isinstance(value, dict):
        return {str(key): to_json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [to_json_value(item) for item in value]
    return str(value)


def _iter_vector_features(path: Path, layer_name: str) -> Iterator[dict[str, Any]]:
    try:
        with fiona.open(path, layer=layer_name) as source:
            for feature in source:
                geometry = feature.get("geometry")
                geometry_wkb = shape(geometry).wkb if geometry else None
                yield {
                    "source_fid": str(feature.get("id")) if feature.get("id") is not None else None,
                    "properties": {
                        str(key): to_json_value(value)
                        for key, value in dict(feature.get("properties") or {}).items()
                    },
                    "geometry_wkb": geometry_wkb,
                }
    except Exception as exc:
        raise GdbError(f"读取图层 {layer_name} 要素失败: {exc}") from exc


def _iter_csv_features(path: Path) -> Iterator[dict[str, Any]]:
    encoding, delimiter = _csv_settings(path)
    try:
        with path.open("r", encoding=encoding, newline="") as stream:
            reader = csv.reader(stream, delimiter=delimiter)
            headers = _normalize_headers(next(reader))
            for row_number, row in enumerate(reader, start=2):
                if not any(str(value).strip() for value in row):
                    continue
                values = [_parse_text_value(value) for value in row[: len(headers)]]
                values.extend([None] * (len(headers) - len(values)))
                yield {
                    "source_fid": str(row_number),
                    "properties": dict(zip(headers, (to_json_value(value) for value in values))),
                    "geometry_wkb": None,
                }
    except StopIteration as exc:
        raise GdbError("CSV 文件为空") from exc
    except GdbError:
        raise
    except Exception as exc:
        raise GdbError(f"读取 CSV 记录失败: {exc}") from exc


def _iter_xlsx_features(path: Path, layer_name: str) -> Iterator[dict[str, Any]]:
    try:
        workbook = load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise GdbError(f"无法打开 Excel 文件: {exc}") from exc
    try:
        if layer_name not in workbook.sheetnames:
            raise GdbError(f"Excel 工作表不存在: {layer_name}")
        worksheet = workbook[layer_name]
        headers: list[str] | None = None
        for row_number, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
            if headers is None:
                if any(value is not None for value in row):
                    headers = _normalize_headers(row)
                continue
            values = list(row[: len(headers)])
            if not any(value is not None and value != "" for value in values):
                continue
            values.extend([None] * (len(headers) - len(values)))
            yield {
                "source_fid": str(row_number),
                "properties": dict(zip(headers, (to_json_value(value) for value in values))),
                "geometry_wkb": None,
            }
        if headers is None:
            raise GdbError(f"Excel 工作表为空: {layer_name}")
    except GdbError:
        raise
    except Exception as exc:
        raise GdbError(f"读取 Excel 工作表 {layer_name} 失败: {exc}") from exc
    finally:
        workbook.close()


def iter_layer_features(path: Path, layer_name: str) -> Iterator[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        yield from _iter_csv_features(path)
        return
    if suffix == ".xlsx":
        yield from _iter_xlsx_features(path, layer_name)
        return
    yield from _iter_vector_features(path, layer_name)


def remove_import_directory(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
