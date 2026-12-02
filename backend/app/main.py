import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import create_engine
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


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


settings = Settings()
engine = (
    create_engine(
        settings.database_url.get_secret_value(),
        isolation_level="READ COMMITTED",
        pool_pre_ping=True,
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
    if engine is None or pipeline is None:
        yield
        return
    stop = asyncio.Event()
    workers = asyncio.create_task(run_batch_workers(engine, pipeline, stop))
    try:
        yield
    finally:
        stop.set()
        await workers


app = FastAPI(title="Messy Lead Intake & Triage Pipeline", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
)


@app.exception_handler(RequestValidationError)
async def handle_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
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
