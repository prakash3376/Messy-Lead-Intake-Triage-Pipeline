from typing import Literal

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .config import Settings


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


app = FastAPI(title="Messy Lead Intake & Triage Pipeline")
app.add_middleware(
    CORSMiddleware,
    allow_origins=Settings().cors_origins,
    allow_methods=["GET"],
)


@app.get("/api/health")
def health() -> HealthResponse:
    return HealthResponse()
