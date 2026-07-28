from __future__ import annotations

from typing import Any

from sqlalchemy import String, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.database import SessionFactory
from app.models import FieldDictionaryBinding
from app.services.database_catalog_service import DatabaseCatalogError, validate_identifier
from app.services.dictionary_service import _dictionary_engine


STRUCTURE_PREFIX = "lcszy_"
ALLOWED_FIELD_TYPES = {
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
}


def _structure_name(value: str) -> str:
    name = validate_identifier(value, "字典结构表名称")
    if not name.casefold().startswith(STRUCTURE_PREFIX):
        raise DatabaseCatalogError(f"字典结构表名称必须以 {STRUCTURE_PREFIX} 开头")
    return name


def _field_name(value: str) -> str:
    return validate_identifier(value, "字段名称")


def _dictionary_type(value: str) -> str:
    return validate_identifier(value, "字典类型编码")


def _literal(connection, value: str | None) -> str:
    processor = connection.dialect.type_descriptor(
        String()
    ).literal_processor(connection.dialect)
    return processor(value or "")


def _table_exists(connection, table_name: str) -> bool:
    return bool(
        connection.execute(
            text(
                "SELECT 1 FROM dictionary_structures WHERE table_name = :table_name"
            ),
            {"table_name": table_name},
        ).first()
    )


def _column_exists(connection, table_name: str, field_name: str) -> bool:
    return bool(
        connection.execute(
            text(
                "SELECT 1 FROM dictionary_fields WHERE structure_table = :table_name "
                "AND field_name = :field_name"
            ),
            {"table_name": table_name, "field_name": field_name},
        ).first()
    )


def _type_exists(connection, dict_type: str) -> bool:
    return bool(
        connection.execute(
            text("SELECT 1 FROM dic_type WHERE dict_type = :dict_type"),
            {"dict_type": dict_type},
        ).first()
    )


def ensure_dictionary_mapping_table(connection) -> None:
    connection.execute(
        text(
            "CREATE TABLE IF NOT EXISTS dic_field_mapping ("
            "structure_table TEXT NOT NULL, field_name TEXT NOT NULL, dict_type TEXT NOT NULL, "
            "PRIMARY KEY (structure_table, field_name, dict_type))"
        )
    )


def _replace_structure_binding_reference(old_name: str, new_name: str | None) -> None:
    try:
        with SessionFactory() as session:
            changed = False
            for item in session.scalars(select(FieldDictionaryBinding)):
                structures = list(item.structure_tables or [])
                if old_name not in structures:
                    continue
                item.structure_tables = list(
                    dict.fromkeys(
                        new_name if value == old_name else value
                        for value in structures
                        if value != old_name or new_name
                    )
                )
                item.structure_status = "matched" if item.structure_tables else "unmatched"
                if not item.structure_tables and not item.dictionary_types:
                    item.match_status = "unmatched"
                    item.match_method = "none"
                changed = True
            if changed:
                session.commit()
    except SQLAlchemyError:
        return


def _remove_structure_field_binding_reference(table_name: str, field_name: str) -> None:
    field_key = field_name.casefold()
    try:
        with SessionFactory() as session:
            changed = False
            for item in session.scalars(select(FieldDictionaryBinding)):
                if table_name not in (item.structure_tables or []):
                    continue
                bound_names = {
                    str(item.field_name or "").casefold(),
                    str(item.source_field_name or "").casefold(),
                }
                if field_key not in bound_names:
                    continue
                item.structure_tables = [
                    value for value in (item.structure_tables or []) if value != table_name
                ]
                item.structure_status = "matched" if item.structure_tables else "unmatched"
                if not item.structure_tables and not item.dictionary_types:
                    item.match_status = "unmatched"
                    item.match_method = "none"
                changed = True
            if changed:
                session.commit()
    except SQLAlchemyError:
        return


def _replace_dictionary_binding_reference(old_type: str, new_type: str | None) -> None:
    try:
        with SessionFactory() as session:
            changed = False
            for item in session.scalars(select(FieldDictionaryBinding)):
                dictionaries = list(item.dictionary_types or [])
                candidates = list(item.candidate_types or [])
                if old_type not in dictionaries and old_type not in candidates:
                    continue
                item.dictionary_types = list(
                    dict.fromkeys(
                        new_type if value == old_type else value
                        for value in dictionaries
                        if value != old_type or new_type
                    )
                )
                item.candidate_types = list(
                    dict.fromkeys(
                        new_type if value == old_type else value
                        for value in candidates
                        if value != old_type or new_type
                    )
                )
                if item.dictionary_types:
                    item.match_status = "matched"
                elif item.structure_status == "matched":
                    item.match_status = "matched"
                    item.match_method = "structure_field"
                elif item.candidate_types:
                    item.match_status = "ambiguous"
                else:
                    item.match_status = "unmatched"
                    item.match_method = "none"
                changed = True
            if changed:
                session.commit()
    except SQLAlchemyError:
        return


def _field_definition(payload: dict[str, Any]) -> str:
    data_type = str(payload.get("data_type") or "").casefold()
    if data_type not in ALLOWED_FIELD_TYPES:
        raise DatabaseCatalogError(f"不支持的数据类型: {data_type}")
    if data_type in {"varchar", "char"}:
        default_length = 255 if data_type == "varchar" else 1
        length = int(payload.get("length") or default_length)
        maximum = 10000 if data_type == "varchar" else 255
        if length < 1 or length > maximum:
            raise DatabaseCatalogError(f"{data_type} 长度必须在 1 至 {maximum} 之间")
        sql_type = f"{data_type.upper()}({length})"
    elif data_type == "decimal":
        precision = int(payload.get("precision") or 18)
        scale = int(payload.get("scale") or 2)
        if precision < 1 or precision > 65 or scale < 0 or scale > 30 or scale > precision:
            raise DatabaseCatalogError("DECIMAL 精度必须为 1～65，小数位必须为 0～30 且不能大于精度")
        sql_type = f"DECIMAL({precision},{scale})"
    else:
        sql_type = {
            "text": "TEXT",
            "integer": "INT",
            "bigint": "BIGINT",
            "double": "DOUBLE",
            "date": "DATE",
            "datetime": "DATETIME",
            "boolean": "TINYINT(1)",
        }[data_type]
    nullable = "NULL" if payload.get("nullable", True) else "NOT NULL"
    return f"{sql_type} {nullable}"


def _field_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    definition = _field_definition(payload)
    data_type = str(payload.get("data_type") or "varchar").casefold()
    return {
        "data_type": data_type,
        "column_type": definition.rsplit(" ", 1)[0],
        "nullable": int(bool(payload.get("nullable", True))),
        "length": int(payload.get("length") or 0) or None,
        "precision": int(payload.get("precision") or 0) or None,
        "scale": int(payload.get("scale") or 0) if data_type == "decimal" else None,
    }


def _save_field_mappings(
    connection,
    *,
    table_name: str,
    field_name: str,
    dictionary_types: list[str],
) -> None:
    ensure_dictionary_mapping_table(connection)
    normalized = list(dict.fromkeys(_dictionary_type(value) for value in dictionary_types if value))
    unknown = [
        value for value in normalized if not _type_exists(connection, value)
    ]
    if unknown:
        raise DatabaseCatalogError(f"代码字典不存在: {', '.join(unknown)}")
    connection.execute(
        text(
            "DELETE FROM dic_field_mapping "
            "WHERE structure_table=:table_name AND field_name=:field_name"
        ),
        {"table_name": table_name, "field_name": field_name},
    )
    if normalized:
        connection.execute(
            text(
                "INSERT INTO dic_field_mapping "
                "(structure_table, field_name, dict_type) "
                "VALUES (:table_name, :field_name, :dict_type)"
            ),
            [
                {
                    "table_name": table_name,
                    "field_name": field_name,
                    "dict_type": value,
                }
                for value in normalized
            ],
        )


def create_dictionary_structure(*, table_name: str, name: str) -> dict[str, Any]:
    table = _structure_name(table_name)
    display_name = str(name).strip()
    if not display_name:
        raise DatabaseCatalogError("字段结构名称不能为空")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if _table_exists(connection, table):
            raise DatabaseCatalogError(f"字段结构已经存在: {table}")
        connection.execute(text("INSERT INTO dictionary_structures(table_name,name) VALUES (:t,:n)"), {"t": table, "n": display_name})
        connection.exec_driver_sql(f"CREATE TABLE IF NOT EXISTS `{table}` (`record_id` INTEGER)")
        ensure_dictionary_mapping_table(connection)
    return {"table_name": table, "name": display_name, "field_count": 0}


def update_dictionary_structure(
    table_name: str,
    *,
    new_table_name: str | None,
    name: str,
    confirmation: str | None,
) -> dict[str, Any]:
    table = _structure_name(table_name)
    target = _structure_name(new_table_name or table)
    display_name = str(name).strip()
    if not display_name:
        raise DatabaseCatalogError("字段结构名称不能为空")
    if target != table and confirmation != table:
        raise DatabaseCatalogError(f"修改物理名称前请输入原名称 {table} 确认")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _table_exists(connection, table):
            raise DatabaseCatalogError(f"字段结构不存在: {table}")
        ensure_dictionary_mapping_table(connection)
        if target != table:
            if _table_exists(connection, target):
                raise DatabaseCatalogError(f"目标字段结构已经存在: {target}")
            connection.exec_driver_sql(f"ALTER TABLE `{table}` RENAME TO `{target}`")
            connection.execute(text("UPDATE dictionary_fields SET structure_table=:target WHERE structure_table=:source"), {"target": target, "source": table})
            connection.execute(
                text(
                    "UPDATE dic_field_mapping SET structure_table=:target "
                    "WHERE structure_table=:source"
                ),
                {"target": target, "source": table},
            )
        connection.execute(text("UPDATE dictionary_structures SET table_name=:target,name=:name WHERE table_name=:source"), {"target": target, "name": display_name, "source": table})
    if target != table:
        _replace_structure_binding_reference(table, target)
    return {"table_name": target, "name": display_name}


def delete_dictionary_structure(table_name: str, *, confirmation: str) -> None:
    table = _structure_name(table_name)
    if confirmation != table:
        raise DatabaseCatalogError(f"请输入 {table} 确认删除")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _table_exists(connection, table):
            raise DatabaseCatalogError(f"字段结构不存在: {table}")
        ensure_dictionary_mapping_table(connection)
        connection.exec_driver_sql(f"DROP TABLE `{table}`")
        connection.execute(text("DELETE FROM dictionary_fields WHERE structure_table=:table_name"), {"table_name": table})
        connection.execute(text("DELETE FROM dictionary_structures WHERE table_name=:table_name"), {"table_name": table})
        connection.execute(
            text("DELETE FROM dic_field_mapping WHERE structure_table=:table_name"),
            {"table_name": table},
        )
    _replace_structure_binding_reference(table, None)


def create_dictionary_structure_field(
    table_name: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    table = _structure_name(table_name)
    field = _field_name(str(payload.get("field_name") or ""))
    label = str(payload.get("label") or "").strip()
    if not label:
        raise DatabaseCatalogError("字段中文名称不能为空")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _table_exists(connection, table):
            raise DatabaseCatalogError(f"字段结构不存在: {table}")
        if _column_exists(connection, table, field):
            raise DatabaseCatalogError(f"字段已经存在: {field}")
        definition = _field_definition(payload)
        connection.exec_driver_sql(f"ALTER TABLE `{table}` ADD COLUMN `{field}` {definition}")
        meta = _field_metadata(payload)
        ordinal = int(connection.execute(text("SELECT COALESCE(MAX(ordinal),0)+1 FROM dictionary_fields WHERE structure_table=:t"), {"t": table}).scalar_one())
        connection.execute(text("INSERT INTO dictionary_fields VALUES (:t,:f,:l,:d,:c,:o,:n,:length,:precision,:scale)"), {"t":table,"f":field,"l":label,"d":meta["data_type"],"c":meta["column_type"],"o":ordinal,"n":meta["nullable"],"length":meta["length"],"precision":meta["precision"],"scale":meta["scale"]})
        _save_field_mappings(
            connection,
            table_name=table,
            field_name=field,
            dictionary_types=list(payload.get("dictionary_types") or []),
        )
    return {"table_name": table, "field_name": field, "label": label}


def update_dictionary_structure_field(
    table_name: str,
    field_name: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    table = _structure_name(table_name)
    field = _field_name(field_name)
    target = _field_name(str(payload.get("field_name") or field))
    label = str(payload.get("label") or "").strip()
    if not label:
        raise DatabaseCatalogError("字段中文名称不能为空")
    if target != field and payload.get("confirmation") != field:
        raise DatabaseCatalogError(f"修改字段代码前请输入原代码 {field} 确认")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _table_exists(connection, table) or not _column_exists(connection, table, field):
            raise DatabaseCatalogError(f"字段不存在: {table}.{field}")
        if target != field and _column_exists(connection, table, target):
            raise DatabaseCatalogError(f"目标字段已经存在: {target}")
        _field_definition(payload)
        if target != field:
            connection.exec_driver_sql(f"ALTER TABLE `{table}` RENAME COLUMN `{field}` TO `{target}`")
        meta = _field_metadata(payload)
        connection.execute(text("UPDATE dictionary_fields SET field_name=:target,label=:label,data_type=:d,column_type=:c,nullable=:n,length=:length,precision=:precision,scale=:scale WHERE structure_table=:table AND field_name=:field"), {"target":target,"label":label,"d":meta["data_type"],"c":meta["column_type"],"n":meta["nullable"],"length":meta["length"],"precision":meta["precision"],"scale":meta["scale"],"table":table,"field":field})
        ensure_dictionary_mapping_table(connection)
        if target != field:
            connection.execute(
                text(
                    "UPDATE dic_field_mapping SET field_name=:target "
                    "WHERE structure_table=:table_name AND field_name=:source"
                ),
                {"target": target, "table_name": table, "source": field},
            )
        _save_field_mappings(
            connection,
            table_name=table,
            field_name=target,
            dictionary_types=list(payload.get("dictionary_types") or []),
        )
    return {"table_name": table, "field_name": target, "label": label}


def delete_dictionary_structure_field(
    table_name: str,
    field_name: str,
    *,
    confirmation: str,
) -> None:
    table = _structure_name(table_name)
    field = _field_name(field_name)
    if confirmation != field:
        raise DatabaseCatalogError(f"请输入 {field} 确认删除")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _table_exists(connection, table) or not _column_exists(connection, table, field):
            raise DatabaseCatalogError(f"字段不存在: {table}.{field}")
        connection.exec_driver_sql(f"ALTER TABLE `{table}` DROP COLUMN `{field}`")
        connection.execute(text("DELETE FROM dictionary_fields WHERE structure_table=:table_name AND field_name=:field_name"), {"table_name": table, "field_name": field})
        ensure_dictionary_mapping_table(connection)
        connection.execute(
            text(
                "DELETE FROM dic_field_mapping "
                "WHERE structure_table=:table_name AND field_name=:field_name"
            ),
            {"table_name": table, "field_name": field},
        )
    _remove_structure_field_binding_reference(table, field)


def create_dictionary_type(
    *,
    dict_type: str,
    dict_name: str,
    note: str | None,
) -> dict[str, Any]:
    code = _dictionary_type(dict_type)
    name = str(dict_name).strip()
    if not name:
        raise DatabaseCatalogError("字典名称不能为空")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if _type_exists(connection, code):
            raise DatabaseCatalogError(f"代码字典已经存在: {code}")
        connection.execute(
            text(
                "INSERT INTO dic_type (dict_type, dict_name, note) "
                "VALUES (:dict_type, :dict_name, :note)"
            ),
            {"dict_type": code, "dict_name": name, "note": note or None},
        )
    return {"dict_type": code, "dict_name": name, "note": note or ""}


def update_dictionary_type(
    dict_type: str,
    *,
    new_dict_type: str | None,
    dict_name: str,
    note: str | None,
    confirmation: str | None,
) -> dict[str, Any]:
    code = _dictionary_type(dict_type)
    target = _dictionary_type(new_dict_type or code)
    name = str(dict_name).strip()
    if not name:
        raise DatabaseCatalogError("字典名称不能为空")
    if target != code and confirmation != code:
        raise DatabaseCatalogError(f"修改字典编码前请输入原编码 {code} 确认")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _type_exists(connection, code):
            raise DatabaseCatalogError(f"代码字典不存在: {code}")
        if target != code and _type_exists(connection, target):
            raise DatabaseCatalogError(f"目标字典编码已经存在: {target}")
        ensure_dictionary_mapping_table(connection)
        if target != code:
            connection.execute(
                text("UPDATE dic_code SET dict_type=:target WHERE dict_type=:source"),
                {"target": target, "source": code},
            )
            connection.execute(
                text("UPDATE dic_unit SET dict_type=:target WHERE dict_type=:source"),
                {"target": target, "source": code},
            )
            connection.execute(
                text("UPDATE dic_field_mapping SET dict_type=:target WHERE dict_type=:source"),
                {"target": target, "source": code},
            )
        connection.execute(
            text(
                "UPDATE dic_type SET dict_type=:target, dict_name=:dict_name, note=:note "
                "WHERE dict_type=:source"
            ),
            {
                "target": target,
                "dict_name": name,
                "note": note or None,
                "source": code,
            },
        )
    if target != code:
        _replace_dictionary_binding_reference(code, target)
    return {"dict_type": target, "dict_name": name, "note": note or ""}


def delete_dictionary_type(dict_type: str, *, confirmation: str) -> None:
    code = _dictionary_type(dict_type)
    if confirmation != code:
        raise DatabaseCatalogError(f"请输入 {code} 确认删除")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _type_exists(connection, code):
            raise DatabaseCatalogError(f"代码字典不存在: {code}")
        ensure_dictionary_mapping_table(connection)
        connection.execute(text("DELETE FROM dic_code WHERE dict_type=:dict_type"), {"dict_type": code})
        connection.execute(text("DELETE FROM dic_unit WHERE dict_type=:dict_type"), {"dict_type": code})
        connection.execute(
            text("DELETE FROM dic_field_mapping WHERE dict_type=:dict_type"),
            {"dict_type": code},
        )
        connection.execute(text("DELETE FROM dic_type WHERE dict_type=:dict_type"), {"dict_type": code})
    _replace_dictionary_binding_reference(code, None)


def create_dictionary_item(dict_type: str, payload: dict[str, Any]) -> dict[str, Any]:
    return _save_dictionary_item(dict_type, None, payload)


def update_dictionary_item(
    dict_type: str,
    item_code: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    return _save_dictionary_item(dict_type, item_code, payload)


def _save_dictionary_item(
    dict_type: str,
    current_code: str | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    dictionary = _dictionary_type(dict_type)
    code = str(payload.get("code") or "").strip()
    name = str(payload.get("name") or "").strip()
    if not code or len(code) > 50:
        raise DatabaseCatalogError("代码不能为空且不能超过 50 个字符")
    if not name:
        raise DatabaseCatalogError("中文含义不能为空")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        if not _type_exists(connection, dictionary):
            raise DatabaseCatalogError(f"代码字典不存在: {dictionary}")
        unit_kind = bool(
            connection.execute(
                text("SELECT 1 FROM dic_unit WHERE dict_type=:dict_type LIMIT 1"),
                {"dict_type": dictionary},
            ).first()
        )
        table = "dic_unit" if unit_kind else "dic_code"
        if current_code is not None:
            exists = connection.execute(
                text(f"SELECT 1 FROM {table} WHERE dict_type=:dict_type AND code=:code"),
                {"dict_type": dictionary, "code": current_code},
            ).first()
            if not exists:
                raise DatabaseCatalogError(f"代码项目不存在: {current_code}")
            if code != current_code and payload.get("confirmation") != current_code:
                raise DatabaseCatalogError(f"修改代码前请输入原代码 {current_code} 确认")
        duplicate = connection.execute(
            text(
                f"SELECT 1 FROM {table} WHERE dict_type=:dict_type AND code=:code "
                + ("AND code<>:current_code" if current_code is not None else "")
            ),
            {
                "dict_type": dictionary,
                "code": code,
                **({"current_code": current_code} if current_code is not None else {}),
            },
        ).first()
        if duplicate:
            raise DatabaseCatalogError(f"代码已经存在: {code}")
        sort_no = int(payload.get("sort_no") or 0) or int(
            connection.execute(
                text(f"SELECT COALESCE(MAX(sort_no), 0) + 1 FROM {table} WHERE dict_type=:dict_type"),
                {"dict_type": dictionary},
            ).scalar_one()
        )
        if unit_kind:
            values = {
                "dict_type": dictionary,
                "code": code,
                "name": name,
                "admin_region": payload.get("admin_region") or None,
                "unit_type": payload.get("unit_type") or None,
                "protection_level": payload.get("protection_level") or None,
                "competent_department": payload.get("competent_department") or None,
                "source_table": payload.get("source_table") or dictionary.split("_", 1)[0],
                "source_no": payload.get("source_no") or None,
                "sort_no": sort_no,
                "note": payload.get("note") or None,
            }
            if current_code is None:
                connection.execute(
                    text(
                        "INSERT INTO dic_unit "
                        "(dict_type, code, name, admin_region, unit_type, protection_level, "
                        "competent_department, source_table, source_no, sort_no, note) "
                        "VALUES (:dict_type, :code, :name, :admin_region, :unit_type, "
                        ":protection_level, :competent_department, :source_table, "
                        ":source_no, :sort_no, :note)"
                    ),
                    values,
                )
            else:
                values["current_code"] = current_code
                connection.execute(
                    text(
                        "UPDATE dic_unit SET code=:code, name=:name, admin_region=:admin_region, "
                        "unit_type=:unit_type, protection_level=:protection_level, "
                        "competent_department=:competent_department, source_table=:source_table, "
                        "source_no=:source_no, sort_no=:sort_no, note=:note "
                        "WHERE dict_type=:dict_type AND code=:current_code"
                    ),
                    values,
                )
        else:
            parent_code = str(payload.get("parent_code") or "").strip() or None
            if parent_code == code:
                raise DatabaseCatalogError("上级代码不能与当前代码相同")
            if parent_code and not connection.execute(
                text(
                    "SELECT 1 FROM dic_code "
                    "WHERE dict_type=:dict_type AND code=:parent_code"
                ),
                {"dict_type": dictionary, "parent_code": parent_code},
            ).first():
                raise DatabaseCatalogError(f"上级代码不存在: {parent_code}")
            ancestor = parent_code
            visited: set[str] = set()
            while ancestor and ancestor not in visited:
                if current_code is not None and ancestor == current_code:
                    raise DatabaseCatalogError("不能把当前代码移动到自己的下级，层级关系会形成循环")
                visited.add(ancestor)
                ancestor = connection.execute(
                    text(
                        "SELECT parent_code FROM dic_code "
                        "WHERE dict_type=:dict_type AND code=:code"
                    ),
                    {"dict_type": dictionary, "code": ancestor},
                ).scalar_one_or_none()
            if current_code is not None and code != current_code:
                connection.execute(
                    text(
                        "UPDATE dic_code SET parent_code=:code "
                        "WHERE dict_type=:dict_type AND parent_code=:current_code"
                    ),
                    {
                        "dict_type": dictionary,
                        "code": code,
                        "current_code": current_code,
                    },
                )
            values = {
                "dict_type": dictionary,
                "code": code,
                "name": name,
                "parent_code": parent_code,
                "sort_no": sort_no,
                "note": payload.get("note") or None,
            }
            if current_code is None:
                connection.execute(
                    text(
                        "INSERT INTO dic_code "
                        "(dict_type, code, name, parent_code, sort_no, note) "
                        "VALUES (:dict_type, :code, :name, :parent_code, :sort_no, :note)"
                    ),
                    values,
                )
            else:
                values["current_code"] = current_code
                connection.execute(
                    text(
                        "UPDATE dic_code SET code=:code, name=:name, parent_code=:parent_code, "
                        "sort_no=:sort_no, note=:note "
                        "WHERE dict_type=:dict_type AND code=:current_code"
                    ),
                    values,
                )
    return {"dict_type": dictionary, "code": code, "name": name}


def delete_dictionary_item(
    dict_type: str,
    item_code: str,
    *,
    confirmation: str,
) -> None:
    dictionary = _dictionary_type(dict_type)
    code = str(item_code)
    if confirmation != code:
        raise DatabaseCatalogError(f"请输入 {code} 确认删除")
    engine = _dictionary_engine()
    with engine.begin() as connection:
        unit_kind = bool(
            connection.execute(
                text("SELECT 1 FROM dic_unit WHERE dict_type=:dict_type LIMIT 1"),
                {"dict_type": dictionary},
            ).first()
        )
        if unit_kind:
            result = connection.execute(
                text("DELETE FROM dic_unit WHERE dict_type=:dict_type AND code=:code"),
                {"dict_type": dictionary, "code": code},
            )
        else:
            children = int(
                connection.execute(
                    text(
                        "SELECT COUNT(*) FROM dic_code "
                        "WHERE dict_type=:dict_type AND parent_code=:code"
                    ),
                    {"dict_type": dictionary, "code": code},
                ).scalar_one()
            )
            if children:
                raise DatabaseCatalogError(f"代码 {code} 还有 {children} 个下级，请先修改或删除下级代码")
            result = connection.execute(
                text("DELETE FROM dic_code WHERE dict_type=:dict_type AND code=:code"),
                {"dict_type": dictionary, "code": code},
            )
        if not result.rowcount:
            raise DatabaseCatalogError(f"代码项目不存在: {code}")
