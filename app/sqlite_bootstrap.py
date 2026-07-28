from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import text

from app.database import engine
from app.paths import BASE_DIR


DICTIONARY_SCHEMA = """
CREATE TABLE IF NOT EXISTS dic_type (
  dict_type TEXT PRIMARY KEY, dict_name TEXT NOT NULL, note TEXT
);
CREATE TABLE IF NOT EXISTS dic_code (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dict_type TEXT NOT NULL, code TEXT NOT NULL,
  name TEXT NOT NULL, parent_code TEXT, sort_no INTEGER NOT NULL DEFAULT 0, note TEXT,
  UNIQUE(dict_type, code)
);
CREATE TABLE IF NOT EXISTS dic_unit (
  id INTEGER PRIMARY KEY AUTOINCREMENT, dict_type TEXT NOT NULL, code TEXT NOT NULL,
  name TEXT NOT NULL, admin_region TEXT, unit_type TEXT, protection_level TEXT,
  competent_department TEXT, source_table TEXT, source_no TEXT,
  sort_no INTEGER NOT NULL DEFAULT 0, note TEXT, UNIQUE(dict_type, code)
);
CREATE TABLE IF NOT EXISTS dic_field_mapping (
  structure_table TEXT NOT NULL, field_name TEXT NOT NULL, dict_type TEXT NOT NULL,
  PRIMARY KEY(structure_table, field_name, dict_type)
);
CREATE TABLE IF NOT EXISTS dictionary_structures (
  table_name TEXT PRIMARY KEY, name TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS dictionary_fields (
  structure_table TEXT NOT NULL, field_name TEXT NOT NULL, label TEXT NOT NULL,
  data_type TEXT NOT NULL, column_type TEXT NOT NULL, ordinal INTEGER NOT NULL,
  nullable INTEGER NOT NULL DEFAULT 1, length INTEGER, precision INTEGER, scale INTEGER,
  PRIMARY KEY(structure_table, field_name)
);
CREATE INDEX IF NOT EXISTS ix_dic_code_type ON dic_code(dict_type, sort_no, code);
CREATE INDEX IF NOT EXISTS ix_dic_unit_type ON dic_unit(dict_type, sort_no, code);
"""


def _sqlite_type(field: dict) -> tuple[str, str]:
    source = str(field.get("source_type") or "字符型")
    length = int(field.get("length") or 0)
    scale = int(field.get("decimal_places") or 0)
    if source in {"整型", "Integer", "Integer(Int16)", "Integer(Int32)"}:
        return "integer", "INTEGER"
    if source in {"浮点型", "双精度", "Real", "Float", "Double"}:
        return "decimal", "REAL"
    if "日期" in source or source in {"Date", "DateTime"}:
        return "datetime", "DATETIME"
    return "varchar", f"VARCHAR({length or 255})"


def initialize_dictionary() -> None:
    with engine.begin() as connection:
        for statement in DICTIONARY_SCHEMA.split(";"):
            if statement.strip():
                connection.exec_driver_sql(statement)
        count = int(connection.execute(text("SELECT COUNT(*) FROM dic_type")).scalar() or 0)
    if count:
        return

    from scripts.apply_dictionary_update import C1_TYPE_CODES, UNIT_TYPES, build_factor_rows

    rules = json.loads((BASE_DIR / "configs/dictionaries/gx_survey_rules_2026.json").read_text(encoding="utf-8"))
    b1 = json.loads((BASE_DIR / "configs/dictionaries/gx_b1_structure_2026.json").read_text(encoding="utf-8"))
    with engine.begin() as connection:
        for section in rules["factor_dictionaries"]:
            dict_type = C1_TYPE_CODES[section["dict_name"]]
            connection.execute(text("INSERT INTO dic_type VALUES (:t,:n,:note)"), {"t": dict_type, "n": section["dict_name"], "note": "广西调查细则附件C.1"})
            rows = build_factor_rows(section, [])
            connection.execute(text("INSERT INTO dic_code (dict_type,code,name,parent_code,sort_no,note) VALUES (:dict_type,:code,:name,:parent_code,:sort_no,:note)"), rows)
        for source, (dict_type, name) in UNIT_TYPES.items():
            connection.execute(text("INSERT INTO dic_type VALUES (:t,:n,:note)"), {"t": dict_type, "n": name, "note": f"广西调查细则附件{source}"})
            rows = []
            for index, item in enumerate(rules["unit_dictionaries"][source], 1):
                rows.append({"dict_type": dict_type, "code": str(item["code"]), "name": item["name"], "admin_region": item.get("admin_region"), "unit_type": item.get("unit_type"), "protection_level": item.get("protection_level"), "competent_department": item.get("competent_department"), "source_table": source, "source_no": item.get("source_no"), "sort_no": index, "note": None})
            connection.execute(text("INSERT INTO dic_unit (dict_type,code,name,admin_region,unit_type,protection_level,competent_department,source_table,source_no,sort_no,note) VALUES (:dict_type,:code,:name,:admin_region,:unit_type,:protection_level,:competent_department,:source_table,:source_no,:sort_no,:note)"), rows)

        structure = "lcszy_b1"
        connection.execute(text("INSERT INTO dictionary_structures VALUES (:t,:n)"), {"t": structure, "n": b1["structure_name"]})
        columns = []
        for ordinal, field in enumerate(b1["fields"], 1):
            data_type, column_type = _sqlite_type(field)
            columns.append(f'"{field["field_name"]}" {column_type}')
            connection.execute(text("INSERT INTO dictionary_fields VALUES (:s,:f,:l,:d,:c,:o,1,:length,:precision,:scale)"), {"s": structure, "f": field["field_name"], "l": field["label"], "d": data_type, "c": column_type, "o": ordinal, "length": field.get("length"), "precision": field.get("length"), "scale": field.get("decimal_places")})
        connection.exec_driver_sql(f'CREATE TABLE IF NOT EXISTS "{structure}" ({", ".join(columns)})')


def initialize_local_workspace() -> None:
    from app.models import Workspace
    from app.database import SessionFactory
    from sqlalchemy import select
    from app.settings import settings
    with SessionFactory() as session:
        if session.scalar(select(Workspace.id).where(Workspace.status != "deleted")) is None:
            session.add(Workspace(code=settings.db_name, name="本机林草资源库", description="SQLite 单机数据集", database_name=settings.db_name, database_managed=True))
            session.commit()
