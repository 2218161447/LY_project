from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import SessionFactory
from app.models import FieldDictionaryBinding
from app.services.database_catalog_service import SYSTEM_COLUMNS, get_table_columns
from app.services.gdb_service import FIELD_ALIASES
from app.services.platform_service import PlatformError


def binding_to_dict(item: FieldDictionaryBinding) -> dict[str, Any]:
    return {
        "id": item.id,
        "database_name": item.database_name,
        "table_name": item.table_name,
        "field_name": item.field_name,
        "source_field_name": item.source_field_name,
        "label": item.label,
        "structure_tables": list(item.structure_tables or []),
        "structure_status": item.structure_status,
        "dictionary_types": list(item.dictionary_types or []),
        "candidate_types": list(item.candidate_types or []),
        "match_status": item.match_status,
        "match_method": item.match_method,
        "manual": item.manual,
        "updated_at": item.updated_at,
    }


def binding_lookup(database_name: str, table_name: str) -> dict[str, dict[str, Any]]:
    try:
        with SessionFactory() as session:
            rows = session.scalars(
                select(FieldDictionaryBinding).where(
                    FieldDictionaryBinding.database_name == database_name,
                    FieldDictionaryBinding.table_name == table_name,
                )
            )
            return {item.field_name.casefold(): binding_to_dict(item) for item in rows}
    except SQLAlchemyError:
        return {}


def list_table_bindings(
    session: Session,
    *,
    database_name: str,
    table_name: str,
) -> list[dict[str, Any]]:
    rows = session.scalars(
        select(FieldDictionaryBinding)
        .where(
            FieldDictionaryBinding.database_name == database_name,
            FieldDictionaryBinding.table_name == table_name,
        )
        .order_by(FieldDictionaryBinding.field_name)
    )
    return [binding_to_dict(item) for item in rows]


def _source_lookup(source_fields: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    return {
        str(item.get("source_name") or ""): item
        for item in source_fields or []
        if item.get("source_name")
    }


def sync_table_bindings(
    session: Session,
    *,
    database_name: str,
    table_name: str,
    field_mapping: dict[str, str] | None = None,
    source_fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    from app.services.dictionary_service import (
        _structure_field_rows,
        match_field_dictionaries,
        match_structure_dictionaries,
        match_structure_field,
    )

    columns = get_table_columns(database_name, table_name)
    structure_fields = _structure_field_rows()
    mapping = dict(field_mapping or {})
    sources = _source_lookup(source_fields)
    existing = {
        item.field_name.casefold(): item
        for item in session.scalars(
            select(FieldDictionaryBinding).where(
                FieldDictionaryBinding.database_name == database_name,
                FieldDictionaryBinding.table_name == table_name,
            )
        )
    }
    active_fields: set[str] = set()
    counts = {"matched": 0, "ambiguous": 0, "unmatched": 0, "manual": 0}

    for column in columns:
        field_name = str(column["name"])
        folded = field_name.casefold()
        if folded in SYSTEM_COLUMNS or column.get("category") in {"binary", "geometry"}:
            continue
        active_fields.add(folded)
        source_name = mapping.get(field_name)
        if source_name == "__geometry__":
            source_name = None
        source = sources.get(str(source_name or ""), {})
        source_label = str(source.get("label") or column.get("comment") or "").strip()
        structure_match = match_structure_field(
            str(source_name or field_name),
            source_label or None,
            structure_fields=structure_fields,
        )
        selected_structures = list(structure_match["selected"])
        structure_label = (
            str(selected_structures[0]["label"])
            if selected_structures and selected_structures[0].get("label")
            else ""
        )
        source_is_only_code = source_label.casefold() in {
            "",
            field_name.casefold(),
            str(source_name or "").casefold(),
        }
        label = str(
            ("" if source_is_only_code else source_label)
            or structure_label
            or FIELD_ALIASES.get(str(source_name or field_name).upper())
            or field_name
        ).strip()
        current = existing.get(folded)
        if current is not None and current.manual:
            current.source_field_name = source_name or current.source_field_name
            current.structure_tables = [
                str(entry["table_name"]) for entry in selected_structures
            ]
            current.structure_status = str(structure_match["status"])
            if not current.label or current.label == current.field_name:
                current.label = label
            current.match_status = (
                "ambiguous"
                if current.structure_status == "ambiguous"
                else "matched"
                if current.dictionary_types or current.structure_status == "matched"
                else "unmatched"
            )
            counts["manual"] += 1
            counts[current.match_status] = counts.get(current.match_status, 0) + 1
            continue

        match = match_structure_dictionaries(
            selected_structures
        ) or match_field_dictionaries(str(source_name or field_name), label)
        if match["status"] == "unmatched" and source_name and source_name != field_name:
            target_match = match_field_dictionaries(field_name, label)
            if target_match["status"] != "unmatched":
                match = target_match
        item = current or FieldDictionaryBinding(
            database_name=database_name,
            table_name=table_name,
            field_name=field_name,
            label=label,
        )
        item.source_field_name = source_name
        item.label = label
        item.structure_tables = [
            str(entry["table_name"]) for entry in selected_structures
        ]
        item.structure_status = str(structure_match["status"])
        item.dictionary_types = [entry["dict_type"] for entry in match["dictionaries"]]
        item.candidate_types = [entry["dict_type"] for entry in match["candidates"]]
        item.match_status = (
            "ambiguous"
            if "ambiguous" in {item.structure_status, str(match["status"])}
            else "matched"
            if "matched" in {item.structure_status, str(match["status"])}
            else "unmatched"
        )
        item.match_method = (
            str(match["method"])
            if match["status"] != "unmatched"
            else "structure_field"
            if item.structure_status == "matched"
            else "none"
        )
        item.manual = False
        session.add(item)
        counts[item.match_status] += 1

    stale = [item.id for key, item in existing.items() if key not in active_fields]
    if stale:
        session.execute(delete(FieldDictionaryBinding).where(FieldDictionaryBinding.id.in_(stale)))
    session.flush()
    return {
        "database_name": database_name,
        "table_name": table_name,
        "field_count": len(active_fields),
        **counts,
        "bindings": list_table_bindings(
            session,
            database_name=database_name,
            table_name=table_name,
        ),
    }


def set_manual_binding(
    session: Session,
    *,
    database_name: str,
    table_name: str,
    field_name: str,
    dictionary_types: list[str],
    label: str | None = None,
) -> dict[str, Any]:
    from app.services.dictionary_service import (
        list_dictionary_types,
        match_structure_field,
    )

    columns = get_table_columns(database_name, table_name)
    column = next(
        (item for item in columns if str(item["name"]).casefold() == field_name.casefold()),
        None,
    )
    if column is None or field_name.casefold() in SYSTEM_COLUMNS:
        raise PlatformError(f"字段不存在或不能关联字典: {field_name}")
    valid_types = {str(item["dict_type"]) for item in list_dictionary_types()}
    normalized = list(dict.fromkeys(str(item) for item in dictionary_types if item))
    unknown = sorted(set(normalized) - valid_types)
    if unknown:
        raise PlatformError(f"代码字典不存在: {', '.join(unknown)}")
    item = session.scalar(
        select(FieldDictionaryBinding).where(
            FieldDictionaryBinding.database_name == database_name,
            FieldDictionaryBinding.table_name == table_name,
            FieldDictionaryBinding.field_name == str(column["name"]),
        )
    )
    if item is None:
        item = FieldDictionaryBinding(
            database_name=database_name,
            table_name=table_name,
            field_name=str(column["name"]),
            label=label or str(column.get("comment") or column["name"]),
        )
        structure_match = match_structure_field(field_name, label)
        item.structure_tables = [
            str(entry["table_name"]) for entry in structure_match["selected"]
        ]
        item.structure_status = str(structure_match["status"])
    item.label = (label or item.label or str(column["name"])).strip()
    item.dictionary_types = normalized
    item.candidate_types = normalized
    item.match_status = (
        "matched"
        if normalized or item.structure_status == "matched"
        else "ambiguous"
        if item.structure_status == "ambiguous"
        else "unmatched"
    )
    item.match_method = "manual"
    item.manual = True
    session.add(item)
    session.commit()
    return binding_to_dict(item)
