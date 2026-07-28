from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Annotated, Iterator

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database import SessionFactory
from app.models import ImportBatch, ImportError, ImportLayer, ManagedTable, ModelField, Workspace
from app.paths import BASE_DIR
from app.schemas import (
    BatchPurgeRequest,
    DictionaryItemWrite,
    DictionaryStructureCreate,
    DictionaryStructureFieldWrite,
    DictionaryStructureUpdate,
    DictionaryTypeCreate,
    DictionaryTypeUpdate,
    FieldDictionaryBindingUpdate,
    ImportCommitRequest,
    LocalImportInspectRequest,
    DatabaseCreateRequest,
    DatabaseRegisterRequest,
    DatabaseUpdateRequest,
    DestructiveConfirmation,
    ManagedTableCreateRequest,
    ManagedTableUpdateRequest,
    PlatformDetailExportRequest,
    PlatformRecordQuery,
    WorkspaceCreate,
    WorkspaceUpdate,
)
from app.services.excel_exporter import export_detail_excel
from app.services.database_catalog_service import (
    DatabaseCatalogError,
    SYSTEM_COLUMNS,
    database_is_internal,
    database_details,
    get_table_columns,
    list_databases,
    list_table_details,
    list_tables,
    table_exists,
    table_is_protected,
)
from app.services.dictionary_service import (
    dictionary_structure_fields,
    dictionary_summary,
    dictionary_type_detail,
    dictionary_value_options,
    enrich_columns,
    list_dictionary_structures,
    list_dictionary_types,
)
from app.services.dictionary_admin_service import (
    create_dictionary_item,
    create_dictionary_structure,
    create_dictionary_structure_field,
    create_dictionary_type,
    delete_dictionary_item,
    delete_dictionary_structure,
    delete_dictionary_structure_field,
    delete_dictionary_type,
    update_dictionary_item,
    update_dictionary_structure,
    update_dictionary_structure_field,
    update_dictionary_type,
)
from app.services.field_dictionary_binding_service import (
    list_table_bindings,
    set_manual_binding,
    sync_table_bindings,
)
from app.services.gdb_service import (
    DIRECT_UPLOAD_EXTENSIONS,
    GdbError,
    SUPPORTED_UPLOAD_EXTENSIONS,
    SUPPORTED_UPLOAD_LABEL,
    inspect_datasource,
    prepare_uploaded_source,
    remove_import_directory,
    select_supported_directory_source,
)
from app.services.platform_service import (
    PlatformError,
    configure_layer,
    create_batch_from_inspection,
    create_database_registration,
    create_managed_table,
    create_workspace,
    delete_batch,
    delete_workspace,
    delete_database_registration,
    delete_managed_table,
    ensure_workspace_for_database,
    export_layer_records,
    get_batch,
    get_batch_layers,
    get_model_fields,
    get_workspace,
    import_batch,
    list_batches,
    list_data_models,
    list_distinct_values,
    list_records,
    list_workspaces,
    managed_table_lookup,
    purge_batch_data,
    set_current_batch,
    suggest_field_mapping,
    update_workspace,
    update_database_registration,
    update_managed_table,
)
from app.services.physical_table_service import (
    list_table_distinct_values,
    list_table_distinct_value_labels,
    reportable_table_fields,
)
from app.services.report_layout_service import import_excel_layout
from app.services.target_import_service import (
    configure_target_layer,
    export_target_records,
    get_target_mapping_suggestion,
    import_batch_to_target,
    list_target_distinct_values,
    list_target_records,
    target_layer_fields,
)
from app.settings import settings


router = APIRouter(prefix="/api", tags=["platform"])
logger = logging.getLogger(__name__)


def session_dependency() -> Iterator[Session]:
    with SessionFactory() as session:
        yield session


SessionDep = Annotated[Session, Depends(session_dependency)]


def workspace_to_dict(workspace) -> dict[str, object]:
    return {
        "id": workspace.id,
        "code": workspace.code,
        "name": workspace.name,
        "description": workspace.description,
        "database_name": workspace.database_name,
        "database_managed": workspace.database_managed,
        "status": workspace.status,
        "created_at": workspace.created_at,
        "updated_at": workspace.updated_at,
    }


def _enrich_inspection_fields(inspection: dict[str, object]) -> dict[str, object]:
    result = dict(inspection)
    source_fields = list(result.get("fields") or [])
    enriched = enrich_columns(
        [
            {
                **item,
                "name": item.get("source_name"),
                "comment": item.get("label") or "",
            }
            for item in source_fields
        ]
    )
    result["fields"] = [
        {
            **source,
            **{
                key: item.get(key)
                for key in (
                    "label",
                    "description",
                    "dictionary_type",
                    "dictionary_name",
                    "dictionaries",
                    "has_value_dictionary",
                    "dictionary_candidates",
                    "dictionary_binding_status",
                    "dictionary_structure_status",
                    "dictionary_structure_tables",
                )
            },
        }
        for source, item in zip(source_fields, enriched, strict=True)
    ]
    return result


def layer_to_dict(layer: ImportLayer) -> dict[str, object]:
    return {
        "id": layer.id,
        "batch_id": layer.batch_id,
        "model_version_id": layer.model_version_id,
        "source_name": layer.source_name,
        "geometry_type": layer.geometry_type,
        "source_srid": layer.source_srid,
        "feature_count": layer.feature_count,
        "fingerprint": layer.fingerprint,
        "status": layer.status,
        "inspection": _enrich_inspection_fields(dict(layer.inspection or {})),
        "field_mapping": layer.field_mapping,
        "storage_mode": layer.storage_mode,
        "target_database": layer.target_database,
        "target_table": layer.target_table,
        "target_table_mode": layer.target_table_mode,
        "target_geometry_column": layer.target_geometry_column,
        "imported_features": layer.imported_features,
        "failed_features": layer.failed_features,
        "error_message": layer.error_message,
    }


def batch_to_dict(session: Session, batch, *, include_layers: bool = False) -> dict[str, object]:
    result: dict[str, object] = {
        "id": batch.id,
        "workspace_id": batch.workspace_id,
        "name": batch.name,
        "stage_code": batch.stage_code,
        "data_period": batch.data_period,
        "status": batch.status,
        "source_file_name": batch.source_file_name,
        "sha256": batch.sha256,
        "schema_fingerprint": batch.schema_fingerprint,
        "total_features": batch.total_features,
        "imported_features": batch.imported_features,
        "failed_features": batch.failed_features,
        "is_current": batch.is_current,
        "error_message": batch.error_message,
        "created_at": batch.created_at,
        "completed_at": batch.completed_at,
    }
    if include_layers:
        result["layers"] = [layer_to_dict(layer) for layer in get_batch_layers(session, batch.id)]
    return result


def field_to_dict(field: ModelField) -> dict[str, object]:
    return {
        "id": field.id,
        "source_name": field.source_name,
        "target_name": field.target_name,
        "label": field.label,
        "source_type": field.source_type,
        "data_type": field.data_type,
        "ordinal": field.ordinal,
        "length": field.length,
        "precision": field.precision,
        "scale": field.scale,
        "nullable": field.nullable,
        "semantic_key": field.semantic_key,
        "unit": field.unit,
        "reportable": field.reportable,
    }


def managed_table_to_dict(item: ManagedTable) -> dict[str, object]:
    return {
        "id": item.id,
        "workspace_id": item.workspace_id,
        "database_name": item.database_name,
        "table_name": item.table_name,
        "display_name": item.display_name,
        "description": item.description,
        "schema_initialized": item.schema_initialized,
        "status": item.status,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
    }


def database_to_dict(details: dict[str, object], workspace: Workspace | None) -> dict[str, object]:
    database_name = str(details["name"])
    return {
        **details,
        "database_name": database_name,
        "bound": workspace is not None,
        "workspace_id": workspace.id if workspace else None,
        "display_name": workspace.name if workspace else database_name,
        "description": workspace.description if workspace else None,
        "database_managed": workspace.database_managed if workspace else False,
    }


@router.get("/workspaces")
def api_list_workspaces(session: SessionDep, include_deleted: bool = False) -> list[dict[str, object]]:
    return [
        workspace_to_dict(item)
        for item in list_workspaces(session, include_deleted=include_deleted)
        if not item.database_name or not database_is_internal(str(item.database_name))
    ]


@router.get("/databases")
def api_list_databases(session: SessionDep) -> list[dict[str, object]]:
    bound = {
        str(item.database_name).casefold(): item
        for item in list_workspaces(session)
        if item.database_name
    }
    try:
        names = list_databases()
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    result = []
    for name in names:
        try:
            details = database_details(name)
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
        result.append(database_to_dict(details, bound.get(name.casefold())))
    return result


@router.post("/databases", status_code=201)
def api_create_database(
    payload: DatabaseCreateRequest,
    session: SessionDep,
) -> dict[str, object]:
    workspace = create_database_registration(
        session,
        database_name=payload.database_name,
        display_name=payload.display_name,
        description=payload.description,
    )
    try:
        details = database_details(str(workspace.database_name))
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    return database_to_dict(details, workspace)


@router.get("/databases/{database_name}")
def api_database_detail(database_name: str, session: SessionDep) -> dict[str, object]:
    try:
        details = database_details(database_name)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    workspace = session.scalar(
        select(Workspace).where(
            func.lower(Workspace.database_name) == database_name.casefold(),
            Workspace.status != "deleted",
        )
    )
    return database_to_dict(details, workspace)


@router.post("/databases/{database_name}/register")
def api_register_database(
    database_name: str,
    payload: DatabaseRegisterRequest,
    session: SessionDep,
) -> dict[str, object]:
    workspace = ensure_workspace_for_database(
        session,
        database_name=database_name,
        display_name=payload.display_name,
        description=payload.description,
    )
    return workspace_to_dict(workspace)


@router.patch("/databases/{database_name}")
def api_update_database(
    database_name: str,
    payload: DatabaseUpdateRequest,
    session: SessionDep,
) -> dict[str, object]:
    workspace = update_database_registration(
        session,
        database_name=database_name,
        new_database_name=payload.database_name,
        display_name=payload.display_name,
        description=payload.description,
        confirmation=payload.confirmation,
    )
    current_name = str(workspace.database_name)
    try:
        details = database_details(current_name)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    return database_to_dict(details, workspace)


@router.post("/databases/{database_name}/drop")
def api_drop_database(
    database_name: str,
    payload: DestructiveConfirmation,
    session: SessionDep,
) -> dict[str, object]:
    delete_database_registration(
        session,
        database_name=database_name,
        confirmation=payload.confirmation,
    )
    return {"database_name": database_name, "deleted": True}


@router.get("/databases/{database_name}/tables")
def api_database_tables(database_name: str, session: SessionDep) -> list[dict[str, object]]:
    records = managed_table_lookup(session, database_name)
    try:
        details = list_table_details(database_name)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    return [
        {
            **item,
            "managed": str(item["name"]).casefold() in records,
            "display_name": (
                records[str(item["name"]).casefold()].display_name
                if str(item["name"]).casefold() in records
                else item["name"]
            ),
            "description": (
                records[str(item["name"]).casefold()].description
                if str(item["name"]).casefold() in records
                else None
            ),
            "schema_initialized": (
                records[str(item["name"]).casefold()].schema_initialized
                if str(item["name"]).casefold() in records
                else True
            ),
        }
        for item in details
    ]


@router.post("/databases/{database_name}/tables", status_code=201)
def api_create_managed_table(
    database_name: str,
    payload: ManagedTableCreateRequest,
    session: SessionDep,
) -> dict[str, object]:
    item = create_managed_table(
        session,
        database_name=database_name,
        **payload.model_dump(),
    )
    return managed_table_to_dict(item)


@router.patch("/databases/{database_name}/tables/{table_name}")
def api_update_managed_table(
    database_name: str,
    table_name: str,
    payload: ManagedTableUpdateRequest,
    session: SessionDep,
) -> dict[str, object]:
    item = update_managed_table(
        session,
        database_name=database_name,
        table_name=table_name,
        new_table_name=payload.table_name,
        display_name=payload.display_name,
        description=payload.description,
        confirmation=payload.confirmation,
    )
    return managed_table_to_dict(item)


@router.post("/databases/{database_name}/tables/{table_name}/drop")
def api_drop_managed_table(
    database_name: str,
    table_name: str,
    payload: DestructiveConfirmation,
    session: SessionDep,
) -> dict[str, object]:
    delete_managed_table(
        session,
        database_name=database_name,
        table_name=table_name,
        confirmation=payload.confirmation,
    )
    return {"database_name": database_name, "table_name": table_name, "deleted": True}


@router.get("/databases/{database_name}/tables/{table_name}/fields")
def api_database_table_fields(
    database_name: str,
    table_name: str,
    include_system: Annotated[bool, Query()] = False,
) -> list[dict[str, object]]:
    try:
        columns = enrich_columns(
            get_table_columns(database_name, table_name),
            database_name=database_name,
            table_name=table_name,
        )
        if not include_system:
            columns = [
                item
                for item in columns
                if str(item.get("name") or "").casefold() not in SYSTEM_COLUMNS
                and str(item.get("category") or "").casefold() not in {"binary", "geometry"}
            ]
        return columns
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.get("/databases/{database_name}/tables/{table_name}/dictionary-bindings")
def api_table_dictionary_bindings(
    database_name: str,
    table_name: str,
    session: SessionDep,
) -> list[dict[str, object]]:
    get_table_columns(database_name, table_name)
    return list_table_bindings(
        session,
        database_name=database_name,
        table_name=table_name,
    )


@router.post("/databases/{database_name}/tables/{table_name}/dictionary-bindings/auto")
def api_auto_link_table_dictionary(
    database_name: str,
    table_name: str,
    session: SessionDep,
) -> dict[str, object]:
    result = sync_table_bindings(
        session,
        database_name=database_name,
        table_name=table_name,
    )
    session.commit()
    return result


@router.patch(
    "/databases/{database_name}/tables/{table_name}/fields/{field_name}/dictionary-binding"
)
def api_update_field_dictionary_binding(
    database_name: str,
    table_name: str,
    field_name: str,
    payload: FieldDictionaryBindingUpdate,
    session: SessionDep,
) -> dict[str, object]:
    return set_manual_binding(
        session,
        database_name=database_name,
        table_name=table_name,
        field_name=field_name,
        dictionary_types=payload.dictionary_types,
        label=payload.label,
    )


@router.get("/databases/{database_name}/tables/{table_name}/report-fields")
def api_database_table_report_fields(database_name: str, table_name: str) -> dict[str, object]:
    try:
        return reportable_table_fields(database_name, table_name)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.get("/databases/{database_name}/tables/{table_name}/report-values")
def api_database_table_report_values(
    database_name: str,
    table_name: str,
    field: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, object]:
    try:
        values = list_table_distinct_values(
            database_name,
            table_name,
            field,
            limit=limit,
        )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    source = reportable_table_fields(database_name, table_name)
    metadata = next(
        (item for item in source["fields"] if str(item["name"]).casefold() == field.casefold()),
        None,
    )
    return dictionary_value_options(
        field,
        values,
        label=str(metadata.get("label") or field) if metadata else field,
        dictionary_types=[
            str(item["dict_type"]) for item in (metadata or {}).get("dictionaries", [])
        ] if metadata else None,
        source_labels=list_table_distinct_value_labels(
            database_name,
            table_name,
            field,
            values=values,
            limit=limit,
        ),
        include_dictionary_items=True,
    )


@router.get("/dictionaries/summary")
def api_dictionary_summary() -> dict[str, object]:
    return dictionary_summary()


@router.get("/dictionaries/structures")
def api_dictionary_structures() -> list[dict[str, object]]:
    return list_dictionary_structures()


@router.post("/dictionaries/structures", status_code=201)
def api_create_dictionary_structure(
    payload: DictionaryStructureCreate,
) -> dict[str, object]:
    try:
        return create_dictionary_structure(**payload.model_dump())
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.patch("/dictionaries/structures/{table_name}")
def api_update_dictionary_structure(
    table_name: str,
    payload: DictionaryStructureUpdate,
) -> dict[str, object]:
    try:
        return update_dictionary_structure(
            table_name,
            new_table_name=payload.table_name,
            name=payload.name,
            confirmation=payload.confirmation,
        )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.delete("/dictionaries/structures/{table_name}")
def api_delete_dictionary_structure(
    table_name: str,
    payload: DestructiveConfirmation,
) -> dict[str, object]:
    try:
        delete_dictionary_structure(table_name, confirmation=payload.confirmation)
        return {"table_name": table_name, "deleted": True}
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.get("/dictionaries/structures/{table_name}/fields")
def api_dictionary_structure_fields(table_name: str) -> dict[str, object]:
    try:
        return dictionary_structure_fields(table_name)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.post("/dictionaries/structures/{table_name}/fields", status_code=201)
def api_create_dictionary_structure_field(
    table_name: str,
    payload: DictionaryStructureFieldWrite,
) -> dict[str, object]:
    try:
        return create_dictionary_structure_field(table_name, payload.model_dump())
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.patch("/dictionaries/structures/{table_name}/fields/{field_name}")
def api_update_dictionary_structure_field(
    table_name: str,
    field_name: str,
    payload: DictionaryStructureFieldWrite,
) -> dict[str, object]:
    try:
        return update_dictionary_structure_field(
            table_name,
            field_name,
            payload.model_dump(),
        )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.delete("/dictionaries/structures/{table_name}/fields/{field_name}")
def api_delete_dictionary_structure_field(
    table_name: str,
    field_name: str,
    payload: DestructiveConfirmation,
) -> dict[str, object]:
    try:
        delete_dictionary_structure_field(
            table_name,
            field_name,
            confirmation=payload.confirmation,
        )
        return {"table_name": table_name, "field_name": field_name, "deleted": True}
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.get("/dictionaries/types")
def api_dictionary_types(
    search: Annotated[str, Query(max_length=100)] = "",
) -> list[dict[str, object]]:
    return list_dictionary_types(search)


@router.post("/dictionaries/types", status_code=201)
def api_create_dictionary_type(payload: DictionaryTypeCreate) -> dict[str, object]:
    try:
        return create_dictionary_type(**payload.model_dump())
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.patch("/dictionaries/types/{dict_type}")
def api_update_dictionary_type(
    dict_type: str,
    payload: DictionaryTypeUpdate,
) -> dict[str, object]:
    try:
        return update_dictionary_type(
            dict_type,
            new_dict_type=payload.dict_type,
            dict_name=payload.dict_name,
            note=payload.note,
            confirmation=payload.confirmation,
        )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.delete("/dictionaries/types/{dict_type}")
def api_delete_dictionary_type(
    dict_type: str,
    payload: DestructiveConfirmation,
) -> dict[str, object]:
    try:
        delete_dictionary_type(dict_type, confirmation=payload.confirmation)
        return {"dict_type": dict_type, "deleted": True}
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.get("/dictionaries/types/{dict_type}")
def api_dictionary_type_detail(dict_type: str) -> dict[str, object]:
    try:
        return dictionary_type_detail(dict_type)
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.post("/dictionaries/types/{dict_type}/items", status_code=201)
def api_create_dictionary_item(
    dict_type: str,
    payload: DictionaryItemWrite,
) -> dict[str, object]:
    try:
        return create_dictionary_item(dict_type, payload.model_dump())
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.patch("/dictionaries/types/{dict_type}/items/{item_code}")
def api_update_dictionary_item(
    dict_type: str,
    item_code: str,
    payload: DictionaryItemWrite,
) -> dict[str, object]:
    try:
        return update_dictionary_item(dict_type, item_code, payload.model_dump())
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.delete("/dictionaries/types/{dict_type}/items/{item_code}")
def api_delete_dictionary_item(
    dict_type: str,
    item_code: str,
    payload: DestructiveConfirmation,
) -> dict[str, object]:
    try:
        delete_dictionary_item(
            dict_type,
            item_code,
            confirmation=payload.confirmation,
        )
        return {"dict_type": dict_type, "code": item_code, "deleted": True}
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.post("/report-layouts/import", status_code=201)
async def api_import_report_layout(file: UploadFile = File(...)) -> dict[str, object]:
    content = await file.read(20 * 1024 * 1024 + 1)
    return import_excel_layout(content, file.filename or "template.xlsx")


@router.post("/workspaces", status_code=201)
def api_create_workspace(payload: WorkspaceCreate, session: SessionDep) -> dict[str, object]:
    workspace = create_workspace(session, **payload.model_dump())
    return workspace_to_dict(workspace)


@router.get("/workspaces/{workspace_id}")
def api_get_workspace(workspace_id: int, session: SessionDep) -> dict[str, object]:
    return workspace_to_dict(get_workspace(session, workspace_id))


@router.patch("/workspaces/{workspace_id}")
def api_update_workspace(
    workspace_id: int,
    payload: WorkspaceUpdate,
    session: SessionDep,
) -> dict[str, object]:
    workspace = update_workspace(
        session,
        workspace_id,
        **payload.model_dump(exclude_unset=True),
    )
    return workspace_to_dict(workspace)


@router.delete("/workspaces/{workspace_id}")
def api_delete_workspace(workspace_id: int, session: SessionDep) -> dict[str, object]:
    workspace = delete_workspace(session, workspace_id)
    return workspace_to_dict(workspace)


@router.get("/workspaces/{workspace_id}/tables")
def api_workspace_tables(workspace_id: int, session: SessionDep) -> list[dict[str, object]]:
    workspace = get_workspace(session, workspace_id)
    if not workspace.database_name:
        return []
    try:
        names = list_tables(str(workspace.database_name))
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc
    return [
        {
            "name": name,
            "database_name": workspace.database_name,
            "read_only": table_is_protected(str(workspace.database_name), name),
        }
        for name in names
    ]


@router.get("/workspaces/{workspace_id}/tables/{table_name}/fields")
def api_workspace_table_fields(
    workspace_id: int,
    table_name: str,
    session: SessionDep,
) -> list[dict[str, object]]:
    workspace = get_workspace(session, workspace_id)
    if not workspace.database_name:
        raise PlatformError("资料库尚未绑定 MySQL 数据库")
    try:
        return enrich_columns(
            get_table_columns(str(workspace.database_name), table_name),
            database_name=str(workspace.database_name),
            table_name=table_name,
        )
    except DatabaseCatalogError as exc:
        raise PlatformError(str(exc)) from exc


@router.get("/workspaces/{workspace_id}/batches")
def api_list_batches(
    workspace_id: int,
    session: SessionDep,
    include_deleted: bool = False,
) -> list[dict[str, object]]:
    return [
        batch_to_dict(session, item)
        for item in list_batches(session, workspace_id, include_deleted=include_deleted)
    ]


async def _save_upload(upload: UploadFile, target: Path) -> tuple[str, int]:
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    maximum = settings.max_upload_mb * 1024 * 1024
    with target.open("wb") as destination:
        while chunk := await upload.read(1024 * 1024):
            total += len(chunk)
            if total > maximum:
                raise GdbError(f"上传文件不能超过 {settings.max_upload_mb} MB")
            digest.update(chunk)
            destination.write(chunk)
    return digest.hexdigest(), total


def _validate_import_target(session: Session, workspace_id: int, target_table: str | None) -> Workspace:
    workspace = get_workspace(session, workspace_id)
    if workspace.database_name:
        if not target_table:
            raise PlatformError("请先选择一张目标数据表，再上传检查数据")
        try:
            if not table_exists(str(workspace.database_name), target_table):
                raise PlatformError(f"目标数据表不存在: {target_table}")
            if table_is_protected(str(workspace.database_name), target_table):
                raise PlatformError(f"系统保护表不能作为导入目标: {target_table}")
        except DatabaseCatalogError as exc:
            raise PlatformError(str(exc)) from exc
    return workspace


def _safe_upload_relative_path(filename: str | None, ordinal: int) -> PurePosixPath:
    value = (filename or f"file_{ordinal}").replace("\\", "/").strip("/")
    relative = PurePosixPath(value)
    if (
        not value
        or relative.is_absolute()
        or any(part in {"", ".", ".."} or ":" in part for part in relative.parts)
    ):
        raise GdbError(f"文件夹中包含不安全路径: {filename}")
    return relative


async def _save_upload_tree(files: list[UploadFile], destination: Path) -> tuple[str, int, str]:
    if not files:
        raise GdbError("请选择一个包含数据源的文件夹")
    destination.mkdir(parents=True, exist_ok=True)
    destination_root = destination.resolve()
    digest = hashlib.sha256()
    total = 0
    maximum = settings.max_upload_mb * 1024 * 1024
    relative_paths: list[PurePosixPath] = []
    for ordinal, upload in enumerate(files, start=1):
        relative = _safe_upload_relative_path(upload.filename, ordinal)
        relative_paths.append(relative)
        target = (destination / Path(*relative.parts)).resolve()
        try:
            target.relative_to(destination_root)
        except ValueError as exc:
            raise GdbError(f"文件夹中包含越界路径: {upload.filename}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        digest.update(str(relative).encode("utf-8"))
        digest.update(b"\0")
        with target.open("wb") as output:
            while chunk := await upload.read(1024 * 1024):
                total += len(chunk)
                if total > maximum:
                    raise GdbError(f"上传文件夹不能超过 {settings.max_upload_mb} MB")
                digest.update(chunk)
                output.write(chunk)
    root_names = {item.parts[0] for item in relative_paths if item.parts}
    source_name = next(iter(root_names)) if len(root_names) == 1 else "folder_upload"
    return digest.hexdigest(), total, source_name


@router.post("/imports/inspect", status_code=201)
async def api_inspect_import(
    session: SessionDep,
    workspace_id: Annotated[int, Form(gt=0)],
    name: Annotated[str, Form(min_length=1, max_length=200)],
    stage_code: Annotated[str, Form(min_length=1, max_length=64)] = "current",
    data_period: Annotated[date | None, Form()] = None,
    target_table: Annotated[str | None, Form(min_length=1, max_length=64)] = None,
    file: UploadFile = File(...),
) -> dict[str, object]:
    _validate_import_target(session, workspace_id, target_table)
    source_name = Path(file.filename or "").name
    if not source_name:
        raise GdbError("上传文件缺少文件名")
    if Path(source_name).suffix.lower() not in SUPPORTED_UPLOAD_EXTENSIONS:
        raise GdbError(f"不支持的文件格式，当前支持：{SUPPORTED_UPLOAD_LABEL}")
    upload_root = (BASE_DIR / settings.upload_dir / uuid.uuid4().hex).resolve()
    uploaded_path = upload_root / source_name
    try:
        sha256, _ = await _save_upload(file, uploaded_path)
        source_path = prepare_uploaded_source(
            uploaded_path,
            upload_root / "source",
            max_uncompressed_bytes=settings.max_upload_mb * 5 * 1024 * 1024,
        )
        inspection = inspect_datasource(source_path)
        batch = create_batch_from_inspection(
            session,
            workspace_id=workspace_id,
            name=name,
            stage_code=stage_code,
            data_period=data_period,
            source_file_name=source_name,
            source_path=source_path,
            sha256=sha256,
            inspection=inspection,
            target_table=target_table,
        )
        return batch_to_dict(session, batch, include_layers=True)
    except Exception:
        remove_import_directory(upload_root)
        raise
    finally:
        await file.close()


@router.post("/imports/inspect-folder", status_code=201)
async def api_inspect_import_folder(
    session: SessionDep,
    workspace_id: Annotated[int, Form(gt=0)],
    name: Annotated[str, Form(min_length=1, max_length=200)],
    stage_code: Annotated[str, Form(min_length=1, max_length=64)] = "current",
    data_period: Annotated[date | None, Form()] = None,
    target_table: Annotated[str | None, Form(min_length=1, max_length=64)] = None,
    files: list[UploadFile] = File(...),
) -> dict[str, object]:
    _validate_import_target(session, workspace_id, target_table)
    upload_root = (BASE_DIR / settings.upload_dir / uuid.uuid4().hex).resolve()
    source_root = upload_root / "source"
    try:
        sha256, _, source_name = await _save_upload_tree(files, source_root)
        source_path = select_supported_directory_source(source_root)
        inspection = inspect_datasource(source_path)
        batch = create_batch_from_inspection(
            session,
            workspace_id=workspace_id,
            name=name,
            stage_code=stage_code,
            data_period=data_period,
            source_file_name=source_name,
            source_path=source_path,
            sha256=sha256,
            inspection=inspection,
            target_table=target_table,
        )
        return batch_to_dict(session, batch, include_layers=True)
    except Exception:
        remove_import_directory(upload_root)
        raise
    finally:
        for upload in files:
            await upload.close()


@router.post("/imports/inspect-local", status_code=201)
def api_inspect_local_import(
    payload: LocalImportInspectRequest,
    session: SessionDep,
) -> dict[str, object]:
    if not settings.allow_local_import:
        raise PlatformError("本地路径导入未启用，请通过网页上传数据文件")
    source_path = Path(payload.source_path).resolve()
    if not source_path.exists():
        raise GdbError("本地数据源不存在")
    if source_path.is_file() and source_path.suffix.lower() not in DIRECT_UPLOAD_EXTENSIONS | {".shp"}:
        raise GdbError(f"本地数据源格式不受支持：{SUPPORTED_UPLOAD_LABEL}")
    inspection = inspect_datasource(source_path)
    digest = hashlib.sha256(str(source_path).encode("utf-8")).hexdigest()
    batch = create_batch_from_inspection(
        session,
        workspace_id=payload.workspace_id,
        name=payload.name,
        stage_code=payload.stage_code,
        data_period=payload.data_period,
        source_file_name=source_path.name,
        source_path=source_path,
        sha256=digest,
        inspection=inspection,
        target_table=payload.target_table,
    )
    return batch_to_dict(session, batch, include_layers=True)


@router.get("/imports/{batch_id}")
def api_get_batch(batch_id: int, session: SessionDep) -> dict[str, object]:
    return batch_to_dict(session, get_batch(session, batch_id), include_layers=True)


@router.post("/imports/{batch_id}/commit")
def api_commit_import(
    batch_id: int,
    payload: ImportCommitRequest,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    run_in_background: Annotated[bool, Query()] = True,
) -> dict[str, object]:
    batch = get_batch(session, batch_id)
    layers = get_batch_layers(session, batch.id)
    allowed_layer_ids = {layer.id for layer in layers}
    plans = {plan.layer_id: plan for plan in payload.layers}
    unknown = sorted(set(plans) - allowed_layer_ids)
    if unknown:
        raise PlatformError(f"导入计划包含其它批次的图层: {unknown}")
    workspace = get_workspace(session, batch.workspace_id)
    for layer in layers:
        plan = plans.get(layer.id)
        if workspace.database_name:
            if plan is None or not plan.target_table or not plan.target_table_mode:
                raise PlatformError(f"图层 {layer.source_name} 尚未选择目标数据表")
            configure_target_layer(
                session,
                layer_id=layer.id,
                target_table=plan.target_table,
                target_table_mode=plan.target_table_mode,
                field_mapping=plan.field_mapping,
                geometry_column=plan.geometry_column,
            )
        else:
            if plan is None:
                if layer.model_version_id is None:
                    raise PlatformError(f"图层 {layer.source_name} 缺少数据类型配置")
                configure_layer(session, layer_id=layer.id)
                continue
            configure_layer(
                session,
                layer_id=layer.id,
                model_version_id=plan.model_version_id,
                create_model_code=plan.create_model.code if plan.create_model else None,
                create_model_name=plan.create_model.name if plan.create_model else None,
                field_mapping=plan.field_mapping,
            )
    session.commit()
    if run_in_background:
        batch.status = "queued"
        session.commit()
        background_tasks.add_task(_run_import_background, batch.id)
        return batch_to_dict(session, batch, include_layers=True)
    imported = (
        import_batch_to_target(session, batch.id)
        if workspace.database_name
        else import_batch(session, batch.id)
    )
    return batch_to_dict(session, imported, include_layers=True)


def _run_import_background(batch_id: int) -> None:
    with SessionFactory() as session:
        try:
            batch = get_batch(session, batch_id)
            workspace = get_workspace(session, batch.workspace_id)
            if workspace.database_name:
                import_batch_to_target(session, batch_id)
            else:
                import_batch(session, batch_id)
        except Exception as exc:
            logger.exception("Background import failed for batch %s", batch_id)
            session.rollback()
            batch = session.get(ImportBatch, batch_id)
            if batch is None or batch.status in {"failed", "completed", "completed_with_errors"}:
                return
            batch.status = "failed"
            batch.imported_features = 0
            batch.failed_features = batch.total_features
            batch.error_message = str(exc)
            for layer in session.scalars(
                select(ImportLayer).where(ImportLayer.batch_id == batch_id)
            ):
                layer.status = "failed"
                layer.imported_features = 0
                layer.failed_features = layer.feature_count
                layer.error_message = str(exc)
            session.add(
                ImportError(
                    batch_id=batch_id,
                    message=f"后台导入失败: {exc}",
                )
            )
            session.commit()


@router.post("/imports/{batch_id}/set-current")
def api_set_current_batch(batch_id: int, session: SessionDep) -> dict[str, object]:
    return batch_to_dict(session, set_current_batch(session, batch_id))


@router.delete("/imports/{batch_id}")
def api_delete_batch(batch_id: int, session: SessionDep) -> dict[str, object]:
    return batch_to_dict(session, delete_batch(session, batch_id))


@router.post("/imports/{batch_id}/purge")
def api_purge_batch(
    batch_id: int,
    payload: BatchPurgeRequest,
    session: SessionDep,
) -> dict[str, object]:
    result = purge_batch_data(session, batch_id, confirmation=payload.confirmation)
    return {
        "batch": batch_to_dict(session, result["batch"]),
        "deleted_rows": result["deleted_rows"],
        "physical_rows": result["physical_rows"],
        "legacy_rows": result["legacy_rows"],
        "tables": result["tables"],
    }


@router.get("/imports/{batch_id}/errors")
def api_import_errors(batch_id: int, session: SessionDep) -> list[dict[str, object]]:
    get_batch(session, batch_id, include_deleted=True)
    errors = session.scalars(
        select(ImportError)
        .where(ImportError.batch_id == batch_id)
        .order_by(ImportError.id)
        .limit(1000)
    )
    return [
        {
            "id": item.id,
            "layer_id": item.layer_id,
            "source_fid": item.source_fid,
            "field_name": item.field_name,
            "message": item.message,
            "details": item.details,
            "created_at": item.created_at,
        }
        for item in errors
    ]


@router.get("/data-models")
def api_list_data_models(session: SessionDep) -> list[dict[str, object]]:
    return list_data_models(session)


@router.get("/data-models/{model_version_id}/fields")
def api_model_fields(model_version_id: int, session: SessionDep) -> list[dict[str, object]]:
    return [field_to_dict(item) for item in get_model_fields(session, model_version_id)]


@router.get("/layers/{layer_id}/fields")
def api_layer_fields(layer_id: int, session: SessionDep) -> list[dict[str, object]]:
    layer = session.get(ImportLayer, layer_id)
    if layer is None:
        raise PlatformError("图层不存在")
    if layer.storage_mode == "target_table":
        return target_layer_fields(session, layer_id)
    if layer.model_version_id is None:
        raise PlatformError("图层不存在或尚未绑定数据模型")
    return [field_to_dict(item) for item in get_model_fields(session, layer.model_version_id)]


@router.get("/layers/{layer_id}/mapping-suggestion")
def api_layer_mapping_suggestion(
    layer_id: int,
    model_version_id: Annotated[int, Query(gt=0)],
    session: SessionDep,
) -> dict[str, object]:
    return suggest_field_mapping(
        session,
        layer_id=layer_id,
        model_version_id=model_version_id,
    )


@router.get("/layers/{layer_id}/target-mapping")
def api_layer_target_mapping(
    layer_id: int,
    table: str,
    session: SessionDep,
) -> dict[str, object]:
    return get_target_mapping_suggestion(
        session,
        layer_id=layer_id,
        table_name=table,
    )


@router.get("/layers/{layer_id}/records")
def api_layer_records(
    layer_id: int,
    session: SessionDep,
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=200)] = 50,
    fields: Annotated[list[str] | None, Query()] = None,
) -> dict[str, object]:
    layer = session.get(ImportLayer, layer_id)
    if layer is not None and layer.storage_mode == "target_table":
        return list_target_records(
            session,
            layer_id=layer_id,
            page=page,
            page_size=page_size,
            selected_fields=fields,
        )
    return list_records(
        session,
        layer_id=layer_id,
        page=page,
        page_size=page_size,
        selected_fields=fields,
    )


@router.post("/layers/{layer_id}/records/preview")
def api_preview_layer_records(
    layer_id: int,
    payload: PlatformRecordQuery,
    session: SessionDep,
) -> dict[str, object]:
    layer = session.get(ImportLayer, layer_id)
    if layer is not None and layer.storage_mode == "target_table":
        return list_target_records(
            session,
            layer_id=layer_id,
            page=payload.page,
            page_size=payload.page_size,
            selected_fields=payload.fields,
            filters=payload.filters,
        )
    return list_records(
        session,
        layer_id=layer_id,
        page=payload.page,
        page_size=payload.page_size,
        selected_fields=payload.fields,
        filters=payload.filters,
    )


@router.post("/layers/{layer_id}/detail-export")
def api_export_layer_detail(
    layer_id: int,
    payload: PlatformDetailExportRequest,
    session: SessionDep,
) -> FileResponse:
    layer = session.get(ImportLayer, layer_id)
    if layer is not None and layer.storage_mode == "target_table":
        rows, columns = export_target_records(
            session,
            layer_id=layer_id,
            selected_fields=payload.fields,
            filters=payload.filters,
            limit=payload.limit,
            include_source_fid=payload.include_source_fid,
        )
    else:
        rows, columns = export_layer_records(
            session,
            layer_id=layer_id,
            selected_fields=payload.fields,
            filters=payload.filters,
            limit=payload.limit,
            include_source_fid=payload.include_source_fid,
        )
    path = export_detail_excel(rows, columns)
    return FileResponse(
        path,
        filename=path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@router.get("/layers/{layer_id}/distinct-values")
def api_layer_distinct_values(
    layer_id: int,
    field: str,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> dict[str, object]:
    layer = session.get(ImportLayer, layer_id)
    if layer is not None and layer.storage_mode == "target_table":
        return {
            "field": field,
            "values": list_target_distinct_values(
                session,
                layer_id=layer_id,
                field_name=field,
                limit=limit,
            ),
        }
    return {
        "field": field,
        "values": list_distinct_values(
            session,
            layer_id=layer_id,
            field_name=field,
            limit=limit,
        ),
    }
