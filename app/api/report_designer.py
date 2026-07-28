from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.platform import session_dependency
from app.schemas import (
    DesignerBindingPresetSave,
    DesignerReportRunRequest,
    DesignerTemplateCreate,
    DesignerTemplateVersionCreate,
)
from app.services.designer_report_service import (
    create_report_template,
    create_report_template_version,
    delete_report_binding_preset,
    delete_report_template,
    list_report_binding_presets,
    list_report_templates,
    publish_report_template_version,
    report_template_detail,
    run_designer_report,
    save_report_binding_preset,
)
from app.services.excel_exporter import export_report_excel


router = APIRouter(prefix="/api/report-templates", tags=["report-designer"])
SessionDep = Annotated[Session, Depends(session_dependency)]


@router.get("")
def api_list_report_templates(session: SessionDep) -> list[dict[str, object]]:
    return list_report_templates(session)


@router.post("", status_code=201)
def api_create_report_template(
    payload: DesignerTemplateCreate,
    session: SessionDep,
) -> dict[str, object]:
    template, _ = create_report_template(
        session,
        code=payload.code,
        name=payload.name,
        category=payload.category,
        config=payload.config,
        publish=payload.publish,
    )
    return report_template_detail(session, template.id)


@router.get("/{template_id}")
def api_report_template_detail(template_id: int, session: SessionDep) -> dict[str, object]:
    return report_template_detail(session, template_id)


@router.get("/{template_id}/bindings")
def api_list_report_bindings(
    template_id: int,
    session: SessionDep,
) -> list[dict[str, object]]:
    return list_report_binding_presets(session, template_id=template_id)


@router.post("/{template_id}/bindings", status_code=201)
def api_save_report_binding(
    template_id: int,
    payload: DesignerBindingPresetSave,
    session: SessionDep,
) -> dict[str, object]:
    return save_report_binding_preset(
        session,
        template_id=template_id,
        version_id=payload.version_id,
        name=payload.name,
        database_name=payload.database_name,
        table_name=payload.table_name,
        runtime_binding=payload.runtime_binding,
    )


@router.delete("/{template_id}/bindings/{binding_id}")
def api_delete_report_binding(
    template_id: int,
    binding_id: int,
    session: SessionDep,
) -> dict[str, object]:
    preset = delete_report_binding_preset(
        session,
        template_id=template_id,
        binding_id=binding_id,
    )
    return {"id": preset.id, "status": "deleted"}


@router.post("/{template_id}/versions", status_code=201)
def api_create_report_template_version(
    template_id: int,
    payload: DesignerTemplateVersionCreate,
    session: SessionDep,
) -> dict[str, object]:
    create_report_template_version(
        session,
        template_id=template_id,
        config=payload.config,
        publish=payload.publish,
        name=payload.name,
        preserve_bindings=payload.preserve_bindings,
    )
    return report_template_detail(session, template_id)


@router.post("/{template_id}/versions/{version_id}/publish")
def api_publish_report_template_version(
    template_id: int,
    version_id: int,
    session: SessionDep,
) -> dict[str, object]:
    publish_report_template_version(
        session,
        template_id=template_id,
        version_id=version_id,
    )
    return report_template_detail(session, template_id)


@router.delete("/{template_id}")
def api_delete_report_template(template_id: int, session: SessionDep) -> dict[str, object]:
    template = delete_report_template(session, template_id)
    return {"id": template.id, "status": template.status}


@router.post("/{template_id}/preview")
def api_preview_designer_report(
    template_id: int,
    payload: DesignerReportRunRequest,
    session: SessionDep,
) -> dict[str, object]:
    return run_designer_report(session, template_id=template_id, request=payload)


@router.post("/{template_id}/export")
def api_export_designer_report(
    template_id: int,
    payload: DesignerReportRunRequest,
    session: SessionDep,
) -> FileResponse:
    report_data = run_designer_report(session, template_id=template_id, request=payload)
    path = export_report_excel(
        report_data,
        statistic_unit=str(report_data.get("statistic_unit") or ""),
    )
    return FileResponse(
        path,
        filename=path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
