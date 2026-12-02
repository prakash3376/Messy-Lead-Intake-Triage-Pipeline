from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError, TimeoutError

from .config import Settings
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


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


settings = Settings()
pipeline = (
    LeadPipeline(GeminiExtractor(settings.gemini_api_key, settings.gemini_model))
    if settings.gemini_api_key and settings.gemini_api_key.get_secret_value().strip()
    else None
)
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

app = FastAPI(title="Messy Lead Intake & Triage Pipeline")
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
