import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import OperationalError, TimeoutError

from .batch_service import BatchCreated, BatchStatus, create_batch, get_batch
from .batch_worker import run_batch_workers
from .config import Settings
from .csv_upload import read_upload
from .extraction import GeminiExtractor
from .intake_models import (
    IngestResponse,
    IntakeError,
    IntakePending,
    IntakeProcessing,
    IntakeSubmission,
)
from .intake_service import submit_intake
from .pipeline import LeadPipeline
from .provider_limit import GeminiRateLimiter
from .review_models import LeadDetail, LeadFilter, LeadPage, ReviewAction, ReviewFields
from .review_service import export_leads, list_leads, read_lead, update_review
from .webhook_models import RetryWebhook, WebhookDelivery, WebhookSetting, WebhookSettingUpdate
from .webhook_service import get_setting, retry_delivery, run_webhook_worker, set_setting
from .webhook_transport import DestinationError, WEBHOOK_TIMEOUT, resolve_destination


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


settings = Settings()
engine = (
    create_engine(
        settings.database_url.get_secret_value(),
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={"connect_timeout": 5},
    )
    if settings.database_url is not None
    else None
)
pipeline = (
    LeadPipeline(GeminiExtractor(
        settings.gemini_api_key, settings.gemini_model,
        limiter=GeminiRateLimiter(engine, timedelta(seconds=60 / settings.gemini_requests_per_minute)),
    ))
    if engine is not None and settings.gemini_api_key and settings.gemini_api_key.get_secret_value().strip()
    else None
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if engine is None:
        yield
        return
    stop = asyncio.Event()
    workers = [asyncio.create_task(run_webhook_worker(engine, stop))]
    if pipeline is not None:
        workers.append(asyncio.create_task(run_batch_workers(engine, pipeline, stop)))
    try:
        yield
    finally:
        stop.set()
        await asyncio.gather(*workers)


app = FastAPI(title="Messy Lead Intake & Triage Pipeline", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "PATCH"],
)


@app.exception_handler(RequestValidationError)
async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
    if request.method == "PATCH" and request.url.path == "/api/settings/webhook":
        return JSONResponse(status_code=422, content={"detail": "Provide a valid HTTPS destination URL or null to clear it."})
    if request.method != "POST" or request.url.path != "/api/ingest":
        return await request_validation_exception_handler(request, exc)

    errors = exc.errors()
    error = next((item for item in errors if tuple(item["loc"]) == ("body", "raw_text")), errors[0])
    location = tuple(error["loc"])
    fields = {("body", "raw_text"), ("body", "source"), ("body", "external_id")}
    field = location[1] if location in fields else None
    if field is None:
        message = "Expected a JSON object containing raw_text and source."
    elif field == "raw_text" and error["type"] in {"missing", "string_type"}:
        message = "raw_text must be a non-empty string."
    else:
        message = error["msg"]

    body = IntakeError(error=message, field=field)
    return JSONResponse(status_code=400, content=body.model_dump(exclude_none=True))


@app.get("/api/health")
def health() -> HealthResponse:
    return HealthResponse()


@app.post(
    "/api/ingest",
    status_code=201,
    response_model=IngestResponse,
    responses={
        200: {"model": IngestResponse},
        202: {"model": IntakeProcessing, "description": "Duplicate is already being processed"},
        400: {"model": IntakeError},
        503: {
            "model": IntakePending | IntakeError,
            "description": "Processing or storage is temporarily unavailable",
        },
        "4XX": {"description": "Invalid request"},
    },
)
def ingest(submission: IntakeSubmission) -> JSONResponse:
    if engine is not None:
        try:
            result = submit_intake(engine, submission, pipeline)
        except (OperationalError, TimeoutError):
            pass
        else:
            return JSONResponse(status_code=result.http_status, content=result.body.model_dump(mode="json"))

    return JSONResponse(status_code=503, content={"error": "Intake storage is temporarily unavailable. Try again."})


@app.post("/api/batches", status_code=202, openapi_extra={
    "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object", "required": ["file"], "properties": {"file": {"type": "string", "format": "binary"}},
    }}}},
})
async def upload_batch(request: Request, response: Response) -> BatchCreated:
    if engine is None:
        raise HTTPException(503, "Batch storage is temporarily unavailable.")
    data = await read_upload(request)
    try:
        created = await run_in_threadpool(create_batch, engine, data)
    except (OperationalError, TimeoutError):
        raise HTTPException(503, "Batch storage is temporarily unavailable.") from None
    response.headers["Location"] = created.status_url
    return created


@app.get("/api/batches/{batch_id}")
def batch_status(batch_id: UUID, response: Response) -> BatchStatus:
    if engine is None:
        raise HTTPException(503, "Batch storage is temporarily unavailable.")
    try:
        result = get_batch(engine, batch_id)
    except (OperationalError, TimeoutError):
        raise HTTPException(503, "Batch storage is temporarily unavailable.") from None
    if result is None:
        raise HTTPException(404, "Batch not found.")
    response.headers["Cache-Control"] = "no-store"
    return result


def dashboard_engine() -> Engine:
    if engine is None:
        raise HTTPException(503, "Lead storage is temporarily unavailable.")
    return engine


DashboardEngine = Annotated[Engine, Depends(dashboard_engine)]


@app.get("/api/leads")
def get_leads(
    database: DashboardEngine, status: LeadFilter | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 25, offset: Annotated[int, Query(ge=0)] = 0,
) -> LeadPage:
    return list_leads(database, status, limit, offset)


@app.get("/api/leads/export")
def download_leads(database: DashboardEngine, status: LeadFilter | None = None) -> StreamingResponse:
    return StreamingResponse(export_leads(database, status), media_type="text/csv", headers={
        "Content-Disposition": 'attachment; filename="lead-intake.csv"', "Cache-Control": "no-store",
    })


@app.get("/api/leads/{lead_id}")
def lead_detail(lead_id: UUID, database: DashboardEngine) -> LeadDetail:
    with database.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        return read_lead(connection, lead_id)


@app.patch("/api/leads/{lead_id}/extracted")
def edit_extracted(lead_id: UUID, edits: ReviewFields, database: DashboardEngine) -> LeadDetail:
    return update_review(database, lead_id, edits=edits)


@app.post("/api/leads/{lead_id}/review")
def decide_review(lead_id: UUID, decision: ReviewAction, database: DashboardEngine) -> LeadDetail:
    return update_review(database, lead_id, action=decision.action)


@app.get("/api/settings/webhook")
def webhook_setting(database: DashboardEngine, response: Response) -> WebhookSetting:
    response.headers["Cache-Control"] = "no-store"
    return get_setting(database)


@app.patch("/api/settings/webhook")
async def save_webhook_setting(change: WebhookSettingUpdate, database: DashboardEngine) -> WebhookSetting:
    if change.destination is None:
        return await run_in_threadpool(set_setting, database, None)
    try:
        async with asyncio.timeout(WEBHOOK_TIMEOUT):
            url, _, _ = await resolve_destination(change.destination.get_secret_value().strip())
    except TimeoutError:
        raise HTTPException(422, "Destination validation timed out. Try again.") from None
    except DestinationError as error:
        raise HTTPException(422, str(error)) from None
    return await run_in_threadpool(set_setting, database, str(url))


@app.post("/api/leads/{lead_id}/webhook/{delivery_id}/retry")
def retry_webhook(
    lead_id: UUID, delivery_id: UUID, retry: RetryWebhook, database: DashboardEngine,
) -> WebhookDelivery:
    return retry_delivery(database, lead_id, delivery_id, retry.attempt_count)
