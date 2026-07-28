from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.platform import router as platform_router
from app.api.report_designer import router as report_designer_router
from app.database import get_connection, init_platform_schema
from app.schemas import DetailExportRequest, PivotPreviewRequest
from app.services.excel_exporter import export_detail_excel
from app.services.field_service import list_fields
from app.services.query_builder import QueryValidationError, run_detail_query, run_pivot_query
from app.services.gdb_service import GdbError
from app.services.platform_service import PlatformConflict, PlatformError, PlatformNotFound
from app.settings import settings
from app.paths import BASE_DIR


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.auto_create_schema:
        init_platform_schema()
    yield


app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)


@app.middleware("http")
async def disable_frontend_cache(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


app.include_router(platform_router)
app.include_router(report_designer_router)
app.mount("/static", StaticFiles(directory=BASE_DIR / "web"), name="static")


@app.get("/", include_in_schema=False)
def web_app() -> FileResponse:
    return FileResponse(BASE_DIR / "web" / "index.html")


@app.exception_handler(PlatformNotFound)
async def platform_not_found_handler(_, exc: PlatformNotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(PlatformConflict)
async def platform_conflict_handler(_, exc: PlatformConflict) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(PlatformError)
async def platform_error_handler(_, exc: PlatformError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.exception_handler(GdbError)
async def gdb_error_handler(_, exc: GdbError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"detail": str(exc)})


@app.get("/api/fields")
def api_fields() -> dict[str, object]:
    return list_fields()


@app.post("/api/pivot/preview")
def api_pivot_preview(payload: PivotPreviewRequest) -> dict[str, object]:
    try:
        with get_connection() as connection:
            return run_pivot_query(
                connection,
                source_view="v_report_base",
                rows=payload.rows,
                columns=payload.columns,
                measures=payload.measures,
                filters=payload.filters,
                limit=payload.limit,
            )
    except QueryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/detail/export")
def api_detail_export(payload: DetailExportRequest) -> FileResponse:
    try:
        with get_connection() as connection:
            rows, columns = run_detail_query(
                connection,
                source_view="v_report_base",
                fields=payload.fields,
                filters=payload.filters,
                limit=payload.limit,
            )
        path = export_detail_excel(rows, columns)
        return FileResponse(
            path,
            filename=path.name,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
    except QueryValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
