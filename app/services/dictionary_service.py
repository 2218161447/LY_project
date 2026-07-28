from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.services.database_catalog_service import (
    DatabaseCatalogError,
    database_engine,
    get_table_columns,
    validate_identifier,
)
from app.services.gdb_service import FIELD_ALIASES
from app.settings import settings


UNIT_DICTIONARY_FIELDS = {
    "JYDW": (
        "C2_MANAGE_UNIT",
        "C3_STATE_FOREST_FARM",
        "C4_NATURE_RESERVE",
        "C5_OTHER_STATE_UNIT",
    )
}
CODE_DICTIONARY_FIELD_ALIASES = {
    "DI_LEI": ("DLBM",),
}
STRUCTURE_META_FIELDS = {"record_id", "source_fid"}


def _dictionary_engine():
    return database_engine(settings.dictionary_db_name)


def _dictionary_type_rows() -> list[dict[str, Any]]:
    statement = text(
        "SELECT t.dict_type, t.dict_name, t.note, "
        "COALESCE(c.item_count, 0) AS code_count, "
        "COALESCE(c.hierarchical_count, 0) AS hierarchical_count, "
        "COALESCE(u.item_count, 0) AS unit_count "
        "FROM dic_type t "
        "LEFT JOIN ("
        "  SELECT dict_type, COUNT(*) AS item_count, "
        "  SUM(CASE WHEN parent_code IS NOT NULL AND parent_code <> '' THEN 1 ELSE 0 END) "
        "    AS hierarchical_count "
        "  FROM dic_code GROUP BY dict_type"
        ") c ON c.dict_type = t.dict_type "
        "LEFT JOIN (SELECT dict_type, COUNT(*) AS item_count FROM dic_unit GROUP BY dict_type) u "
        "  ON u.dict_type = t.dict_type "
        "ORDER BY t.dict_name, t.dict_type"
    )
    try:
        with _dictionary_engine().connect() as connection:
            rows = connection.execute(statement).mappings().all()
    except (DatabaseCatalogError, SQLAlchemyError):
        return []
    result = []
    for row in rows:
        code_count = int(row["code_count"] or 0)
        unit_count = int(row["unit_count"] or 0)
        result.append(
            {
                "dict_type": str(row["dict_type"]),
                "dict_name": str(row["dict_name"]),
                "note": str(row["note"] or ""),
                "kind": "unit" if unit_count and not code_count else "code",
                "item_count": code_count + unit_count,
                "hierarchical": int(row["hierarchical_count"] or 0) > 0,
            }
        )
    return result


def _normalized_label(value: Any) -> str:
    return "".join(str(value or "").strip().split()).casefold()


def _structure_field_rows() -> list[dict[str, Any]]:
    statement = text(
        "SELECT f.structure_table AS TABLE_NAME, s.name AS TABLE_COMMENT, "
        "f.field_name AS COLUMN_NAME, f.label AS COLUMN_COMMENT, f.data_type AS DATA_TYPE, "
        "f.column_type AS COLUMN_TYPE, f.ordinal AS ORDINAL_POSITION "
        "FROM dictionary_fields f JOIN dictionary_structures s ON s.table_name=f.structure_table "
        "ORDER BY f.field_name, f.structure_table, f.ordinal"
    )
    try:
        with _dictionary_engine().connect() as connection:
            rows = connection.execute(statement).mappings().all()
    except (DatabaseCatalogError, SQLAlchemyError):
        return []
    mappings: dict[tuple[str, str], list[str]] = defaultdict(list)
    try:
        with _dictionary_engine().connect() as connection:
            mapping_rows = connection.execute(
                text(
                    "SELECT structure_table, field_name, dict_type "
                    "FROM dic_field_mapping ORDER BY structure_table, field_name, dict_type"
                )
            ).mappings()
            for row in mapping_rows:
                mappings[
                    (str(row["structure_table"]).casefold(), str(row["field_name"]).casefold())
                ].append(str(row["dict_type"]))
    except (DatabaseCatalogError, SQLAlchemyError):
        pass
    result = [
        {
            "table_name": str(row["TABLE_NAME"]),
            "structure_name": str(row["TABLE_COMMENT"] or row["TABLE_NAME"]),
            "field_name": str(row["COLUMN_NAME"]),
            "label": str(row["COLUMN_COMMENT"] or row["COLUMN_NAME"]).strip(),
            "data_type": str(row["DATA_TYPE"]),
            "column_type": str(row["COLUMN_TYPE"]),
            "ordinal": int(row["ORDINAL_POSITION"]),
            "dictionary_types": mappings.get(
                (str(row["TABLE_NAME"]).casefold(), str(row["COLUMN_NAME"]).casefold()),
                [],
            ),
        }
        for row in rows
        if str(row["COLUMN_NAME"]).casefold() not in STRUCTURE_META_FIELDS
    ]
    ordinals: dict[str, int] = defaultdict(int)
    for item in result:
        ordinals[item["table_name"]] += 1
        item["ordinal"] = ordinals[item["table_name"]]
    return result


def match_structure_field(
    field_name: str,
    label: str | None = None,
    *,
    structure_fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    fields = structure_fields if structure_fields is not None else _structure_field_rows()
    code = str(field_name).casefold()
    matches = [item for item in fields if str(item["field_name"]).casefold() == code]
    if not matches:
        labels = {
            _normalized_label(label),
            _normalized_label(FIELD_ALIASES.get(str(field_name).upper())),
        }
        labels.discard("")
        matches = [item for item in fields if _normalized_label(item.get("label")) in labels]
    if not matches:
        return {"status": "unmatched", "matches": [], "selected": []}

    requested_label = _normalized_label(label)
    label_matches = [
        item for item in matches if requested_label and _normalized_label(item.get("label")) == requested_label
    ]
    selected = label_matches or matches
    unique_labels = {_normalized_label(item.get("label")) for item in selected}
    status = "matched" if len(unique_labels) <= 1 or bool(label_matches) else "ambiguous"
    return {
        "status": status,
        "matches": matches,
        "selected": selected if status == "matched" else [],
    }


def resolve_field_dictionaries(
    field_name: str,
    label: str | None = None,
    *,
    dictionary_types: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    match = match_field_dictionaries(
        field_name,
        label,
        dictionary_types=dictionary_types,
    )
    return list(match["dictionaries"])


def match_structure_dictionaries(
    structure_fields: list[dict[str, Any]],
    *,
    dictionary_types: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    explicit_types = list(
        dict.fromkeys(
            str(dict_type)
            for field in structure_fields
            for dict_type in field.get("dictionary_types", [])
            if dict_type
        )
    )
    if not explicit_types:
        return None
    types = dictionary_types if dictionary_types is not None else _dictionary_type_rows()
    lookup = {str(item["dict_type"]): item for item in types}
    dictionaries = [lookup[dict_type] for dict_type in explicit_types if dict_type in lookup]
    return {
        "status": "matched" if dictionaries else "unmatched",
        "method": "structure_mapping",
        "dictionaries": dictionaries,
        "candidates": dictionaries,
    }


def match_field_dictionaries(
    field_name: str,
    label: str | None = None,
    *,
    dictionary_types: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    types = dictionary_types if dictionary_types is not None else _dictionary_type_rows()
    by_code = {str(item["dict_type"]).upper(): item for item in types}
    code = str(field_name).upper()
    explicit = UNIT_DICTIONARY_FIELDS.get(code)
    if explicit:
        dictionaries = [by_code[item] for item in explicit if item in by_code]
        return {
            "status": "matched" if dictionaries else "unmatched",
            "method": "explicit_field",
            "dictionaries": dictionaries,
            "candidates": dictionaries,
        }
    aliased = CODE_DICTIONARY_FIELD_ALIASES.get(code)
    if aliased:
        dictionaries = [by_code[item] for item in aliased if item in by_code]
        return {
            "status": "matched" if dictionaries else "unmatched",
            "method": "explicit_field",
            "dictionaries": dictionaries,
            "candidates": dictionaries,
        }
    if code in by_code:
        dictionaries = [by_code[code]]
        return {
            "status": "matched",
            "method": "field_code",
            "dictionaries": dictionaries,
            "candidates": dictionaries,
        }

    candidates = {
        _normalized_label(label),
        _normalized_label(FIELD_ALIASES.get(code)),
    }
    candidates.discard("")
    matches = [
        item for item in types if _normalized_label(item.get("dict_name")) in candidates
    ]
    if len(matches) == 1:
        return {
            "status": "matched",
            "method": "field_label",
            "dictionaries": matches,
            "candidates": matches,
        }
    return {
        "status": "ambiguous" if matches else "unmatched",
        "method": "ambiguous_label" if matches else "none",
        "dictionaries": [],
        "candidates": matches,
    }


def enrich_columns(
    columns: Iterable[dict[str, Any]],
    *,
    database_name: str | None = None,
    table_name: str | None = None,
) -> list[dict[str, Any]]:
    types = _dictionary_type_rows()
    structure_fields = _structure_field_rows()
    type_lookup = {str(item["dict_type"]): item for item in types}
    bindings: dict[str, dict[str, Any]] = {}
    if database_name and table_name:
        from app.services.field_dictionary_binding_service import binding_lookup

        bindings = binding_lookup(database_name, table_name)
    result = []
    for source in columns:
        item = dict(source)
        field_name = str(item.get("name") or item.get("target_name") or "")
        comment = str(item.get("comment") or "").strip()
        initial_label = comment or FIELD_ALIASES.get(field_name.upper(), field_name)
        structure_match = match_structure_field(
            field_name,
            initial_label,
            structure_fields=structure_fields,
        )
        selected_structures = list(structure_match["selected"])
        structure_label = (
            str(selected_structures[0]["label"])
            if selected_structures and selected_structures[0].get("label")
            else ""
        )
        comment_is_only_code = _normalized_label(comment) in {
            "",
            _normalized_label(field_name),
        }
        label = (
            ("" if comment_is_only_code else comment)
            or structure_label
            or FIELD_ALIASES.get(field_name.upper(), field_name)
        )
        match = match_structure_dictionaries(
            selected_structures,
            dictionary_types=types,
        ) or match_field_dictionaries(
            field_name,
            label,
            dictionary_types=types,
        )
        binding = bindings.get(field_name.casefold())
        if binding:
            label = str(binding.get("label") or label)
            dictionaries = [
                type_lookup[dict_type]
                for dict_type in binding.get("dictionary_types", [])
                if dict_type in type_lookup
            ]
            candidates = [
                type_lookup[dict_type]
                for dict_type in binding.get("candidate_types", [])
                if dict_type in type_lookup
            ]
            binding_status = str(binding.get("match_status") or "unmatched")
            binding_method = str(binding.get("match_method") or "automatic")
            if not binding.get("manual") and not dictionaries and match["dictionaries"]:
                dictionaries = list(match["dictionaries"])
                candidates = list(match["candidates"])
                binding_status = str(match["status"])
                binding_method = str(match["method"])
            structure_status = str(binding.get("structure_status") or "unmatched")
            structure_tables = list(binding.get("structure_tables") or [])
        else:
            dictionaries = list(match["dictionaries"])
            candidates = list(match["candidates"])
            structure_status = str(structure_match["status"])
            structure_tables = [
                str(entry["table_name"]) for entry in selected_structures
            ]
            binding_status = (
                "ambiguous"
                if "ambiguous" in {structure_status, str(match["status"])}
                else "matched"
                if "matched" in {structure_status, str(match["status"])}
                else "unmatched"
            )
            binding_method = str(match["method"])
        item.update(
            {
                "label": label,
                "description": dictionaries[0]["note"] if len(dictionaries) == 1 else "",
                "dictionary_type": dictionaries[0]["dict_type"] if len(dictionaries) == 1 else None,
                "dictionary_name": dictionaries[0]["dict_name"] if len(dictionaries) == 1 else None,
                "dictionaries": dictionaries,
                "has_value_dictionary": bool(dictionaries),
                "dictionary_candidates": candidates,
                "dictionary_binding_status": binding_status,
                "dictionary_binding_method": binding_method,
                "dictionary_binding_persisted": bool(binding),
                "dictionary_binding_manual": bool(binding and binding.get("manual")),
                "source_field_name": binding.get("source_field_name") if binding else None,
                "dictionary_structure_status": structure_status,
                "dictionary_structure_tables": structure_tables,
            }
        )
        result.append(item)
    return result


def dictionary_summary() -> dict[str, Any]:
    statement = text(
        "SELECT "
        "(SELECT COUNT(*) FROM dictionary_structures) AS structure_count, "
        "(SELECT COUNT(*) FROM dictionary_fields) AS field_count, "
        "(SELECT COUNT(*) FROM dic_type) AS type_count, "
        "(SELECT COUNT(*) FROM dic_code) AS code_count, "
        "(SELECT COUNT(*) FROM dic_unit) AS unit_count"
    )
    try:
        with _dictionary_engine().connect() as connection:
            row = connection.execute(statement).mappings().one()
    except (DatabaseCatalogError, SQLAlchemyError) as exc:
        return {
            "available": False,
            "database_name": settings.dictionary_db_name,
            "structure_count": 0,
            "field_count": 0,
            "type_count": 0,
            "code_count": 0,
            "unit_count": 0,
            "detail": str(exc),
        }
    return {
        "available": True,
        "database_name": settings.dictionary_db_name,
        **{key: int(row[key] or 0) for key in row},
    }


def list_dictionary_structures() -> list[dict[str, Any]]:
    statement = text(
        "SELECT s.table_name AS TABLE_NAME, s.name AS TABLE_COMMENT, COUNT(f.field_name) AS field_count "
        "FROM dictionary_structures s LEFT JOIN dictionary_fields f ON f.structure_table=s.table_name "
        "GROUP BY s.table_name, s.name ORDER BY s.name, s.table_name"
    )
    try:
        with _dictionary_engine().connect() as connection:
            rows = connection.execute(statement).mappings().all()
    except (DatabaseCatalogError, SQLAlchemyError):
        return []
    return [
        {
            "table_name": str(row["TABLE_NAME"]),
            "name": str(row["TABLE_COMMENT"] or row["TABLE_NAME"]),
            "field_count": int(row["field_count"] or 0),
        }
        for row in rows
    ]


def dictionary_structure_fields(table_name: str) -> dict[str, Any]:
    table = validate_identifier(table_name, "字典结构表名称")
    structures = {item["table_name"]: item for item in list_dictionary_structures()}
    if table not in structures:
        raise DatabaseCatalogError(f"数据结构不存在: {table}")
    fields = []
    mappings = defaultdict(list)
    with _dictionary_engine().connect() as connection:
        for row in connection.execute(text("SELECT field_name,dict_type FROM dic_field_mapping WHERE structure_table=:table"), {"table": table}).mappings():
            mappings[str(row["field_name"]).casefold()].append(str(row["dict_type"]))
        rows = connection.execute(text("SELECT * FROM dictionary_fields WHERE structure_table=:table ORDER BY ordinal"), {"table": table}).mappings().all()
    type_lookup = {item["dict_type"]: item for item in _dictionary_type_rows()}
    for row in rows:
        types = mappings.get(str(row["field_name"]).casefold(), [])
        fields.append({"name": row["field_name"], "label": row["label"], "data_type": row["data_type"], "column_type": row["column_type"], "nullable": bool(row["nullable"]), "length": row["length"], "precision": row["precision"], "scale": row["scale"], "dictionary_types": types, "dictionaries": [type_lookup[t] for t in types if t in type_lookup], "has_value_dictionary": bool(types)})
    for ordinal, item in enumerate(fields, start=1):
        item["ordinal"] = ordinal
    return {**structures[table], "fields": fields}


def list_dictionary_types(search: str = "") -> list[dict[str, Any]]:
    rows = _dictionary_type_rows()
    keyword = _normalized_label(search)
    if not keyword:
        return rows
    return [
        item
        for item in rows
        if keyword in _normalized_label(item["dict_type"])
        or keyword in _normalized_label(item["dict_name"])
        or keyword in _normalized_label(item["note"])
    ]


def _dictionary_items(dict_type: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    types = {item["dict_type"]: item for item in _dictionary_type_rows()}
    if dict_type not in types:
        raise DatabaseCatalogError(f"代码字典不存在: {dict_type}")
    metadata = types[dict_type]
    if metadata["kind"] == "unit":
        statement = text(
            "SELECT code, name, NULL AS parent_code, sort_no, source_no, note, "
            "admin_region, unit_type, protection_level, competent_department, source_table "
            "FROM dic_unit WHERE dict_type = :dict_type ORDER BY sort_no, code"
        )
    else:
        statement = text(
            "SELECT code, name, parent_code, sort_no, NULL AS source_no, note, "
            "NULL AS admin_region, NULL AS unit_type, NULL AS protection_level, "
            "NULL AS competent_department, NULL AS source_table "
            "FROM dic_code WHERE dict_type = :dict_type ORDER BY sort_no, code"
        )
    with _dictionary_engine().connect() as connection:
        rows = connection.execute(statement, {"dict_type": dict_type}).mappings().all()
    items = [{key: row[key] for key in row.keys()} for row in rows]
    levels: dict[str, int] = {}
    parent_lookup = {str(item["code"]): item.get("parent_code") for item in items}

    def level(code: str, seen: set[str] | None = None) -> int:
        if code in levels:
            return levels[code]
        parent = parent_lookup.get(code)
        if not parent:
            levels[code] = 0
            return 0
        path = set(seen or ())
        if code in path:
            return 0
        path.add(code)
        levels[code] = level(str(parent), path) + 1
        return levels[code]

    for item in items:
        item["code"] = str(item["code"])
        item["name"] = str(item["name"])
        item["level"] = level(item["code"])
    return metadata, items


def dictionary_type_detail(dict_type: str) -> dict[str, Any]:
    metadata, items = _dictionary_items(dict_type)
    return {**metadata, "items": items}


def dictionary_value_options(
    field_name: str,
    values: Iterable[Any] | None = None,
    *,
    label: str | None = None,
    source_labels: dict[str, str] | None = None,
    dictionary_types: Iterable[str] | None = None,
    include_dictionary_items: bool = False,
) -> dict[str, Any]:
    if dictionary_types is None:
        dictionaries = resolve_field_dictionaries(field_name, label)
    else:
        type_lookup = {str(item["dict_type"]): item for item in _dictionary_type_rows()}
        dictionaries = [
            type_lookup[str(dict_type)]
            for dict_type in dictionary_types
            if str(dict_type) in type_lookup
        ]
    actual = []
    seen_actual: set[str] = set()
    for value in values or []:
        if value is None or str(value) == "":
            continue
        normalized = str(value)
        if normalized not in seen_actual:
            seen_actual.add(normalized)
            actual.append(normalized)
    item_lookup: dict[str, dict[str, Any]] = {}
    all_items: list[dict[str, Any]] = []
    for dictionary in dictionaries:
        _, items = _dictionary_items(str(dictionary["dict_type"]))
        for item in items:
            enriched = {**item, "dict_type": dictionary["dict_type"]}
            item_lookup.setdefault(str(item["code"]), enriched)
            all_items.append(enriched)

    dictionary_values = list(dict.fromkeys(str(item["code"]) for item in all_items))
    source_values = (
        list(dict.fromkeys([*dictionary_values, *actual]))
        if include_dictionary_items and dictionary_values
        else actual or dictionary_values
    )
    options = []
    authoritative_labels = source_labels or {}
    for value in source_values:
        item = item_lookup.get(value)
        inferred_parent = None
        if item is None:
            ancestors = [
                candidate
                for candidate in all_items
                if str(candidate["code"]) != value
                and value.startswith(str(candidate["code"]))
            ]
            if ancestors:
                inferred_parent = max(
                    ancestors,
                    key=lambda candidate: len(str(candidate["code"])),
                )
        name = authoritative_labels.get(value) or (str(item["name"]) if item else value)
        options.append(
            {
                "value": value,
                "label": name,
                "display": name if name == value else f"{value} - {name}",
                "parent_code": (
                    item.get("parent_code")
                    if item
                    else inferred_parent.get("code") if inferred_parent else None
                ),
                "level": (
                    int(item.get("level") or 0)
                    if item
                    else int(inferred_parent.get("level") or 0) + 1
                    if inferred_parent
                    else 0
                ),
                "dict_type": (
                    item.get("dict_type")
                    if item
                    else inferred_parent.get("dict_type") if inferred_parent else None
                ),
                "present": value in seen_actual,
            }
        )
    return {
        "field": field_name,
        "dictionaries": dictionaries,
        "values": actual,
        "options": options,
    }


def dictionary_value_labels(
    field_name: str,
    values: Iterable[Any],
    *,
    label: str | None = None,
    source_labels: dict[str, str] | None = None,
    dictionary_types: Iterable[str] | None = None,
) -> dict[str, str]:
    payload = dictionary_value_options(
        field_name,
        values,
        label=label,
        source_labels=source_labels,
        dictionary_types=dictionary_types,
    )
    return {
        str(item["value"]): str(item["label"])
        for item in payload["options"]
        if item["label"] != item["value"]
    }


def value_label_maps(
    rows: Iterable[dict[str, Any]],
    fields: Iterable[dict[str, Any]],
) -> dict[str, dict[str, str]]:
    records = list(rows)
    result: dict[str, dict[str, str]] = {}
    for field in fields:
        name = str(field["name"])
        if not field.get("has_value_dictionary"):
            continue
        labels = dictionary_value_labels(
            name,
            (record.get(name) for record in records),
            label=str(field.get("label") or name),
            dictionary_types=[
                str(item["dict_type"]) for item in field.get("dictionaries", [])
            ],
        )
        if labels:
            result[name] = labels
    return result
