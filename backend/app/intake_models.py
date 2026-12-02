from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from pydantic_core import PydanticCustomError

MAX_RAW_TEXT_LENGTH = 32_768
Source = Literal["email", "form", "dm", "transcript"]
RoutingStatus = Literal["AUTO_QUALIFIED", "NEEDS_REVIEW", "REJECTED"]
RawText = Annotated[str, StringConstraints(strict=True, max_length=MAX_RAW_TEXT_LENGTH)]
ExternalId = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=255)]


class IntakeSubmission(BaseModel):
    raw_text: RawText
    source: Source
    external_id: ExternalId | None = None

    @field_validator("raw_text", "external_id")
    @classmethod
    def validate_text_encoding(cls, value: str | None) -> str | None:
        if value is not None and ("\x00" in value or any("\ud800" <= c <= "\udfff" for c in value)):
            raise PydanticCustomError(
                "invalid_text_encoding", "Must be valid Unicode text without NUL characters."
            )
        return value

    @field_validator("raw_text")
    @classmethod
    def require_nonblank_text(cls, value: str) -> str:
        if not value.strip():
            raise PydanticCustomError("blank_raw_text", "raw_text must contain non-whitespace characters.")
        return value


class LeadFields(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    contact_name: str | None
    email: str | None
    company_name: str | None
    company_domain: str | None
    intent: Literal["SALES", "PARTNERSHIP", "SUPPORT", "SPAM", "UNKNOWN"]
    urgency: Literal["HIGH", "MEDIUM", "LOW"]
    budget: str | None
    summary: str
    confidence_score: float = Field(ge=0, le=1)


class ExtractedLead(LeadFields):
    missing_fields: list[str]


class EnrichmentResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    domain_valid: bool
    is_free_email: bool
    website_live: bool
    website_status_code: int | None
    website_title: str | None
    enrichment_errors: list[str]


class IngestResponse(BaseModel):
    lead_id: str
    status: RoutingStatus
    extracted: ExtractedLead
    enrichment: EnrichmentResult
    routing_reason: str


class IntakeError(BaseModel):
    error: str
    field: str | None = None


class IntakePending(BaseModel):
    lead_id: str
    status: Literal["PENDING"] = "PENDING"
    error: str = "Lead saved. Processing is temporarily unavailable."


class IntakeProcessing(BaseModel):
    lead_id: str
    status: Literal["PROCESSING"] = "PROCESSING"
