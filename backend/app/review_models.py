from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator

from .enrichment import email_domain, normalize_domain
from .extraction import OPTIONAL_FIELDS
from .intake_models import EnrichmentResult, ExtractedLead, LeadFields, RoutingStatus, Source
from .webhook_models import WebhookDelivery

LeadFilter = Literal["AUTO_QUALIFIED", "NEEDS_REVIEW", "APPROVED", "REJECTED"]
LeadStatus = RoutingStatus | Literal["APPROVED", "PENDING", "PROCESSING"]


class ReviewFields(LeadFields):
    @field_validator(*OPTIONAL_FIELDS, "summary", mode="after")
    @classmethod
    def validate_text(cls, value: str | None, info) -> str | None:
        if value is not None:
            value = value.strip() or None
        if info.field_name == "summary" and not value:
            raise ValueError("Summary is required.")
        if value is None:
            return None
        maximum = 2000 if info.field_name == "summary" else 255
        if len(value) > maximum or "\x00" in value or any("\ud800" <= c <= "\udfff" for c in value):
            raise ValueError(f"Use valid text with at most {maximum} characters.")
        if info.field_name == "email" and email_domain(value) is None:
            raise ValueError("Enter a valid email address.")
        if info.field_name == "company_domain":
            try:
                return normalize_domain(value)
            except ValueError:
                raise ValueError("Enter a company hostname without a URL path.") from None
        return value

    def to_extracted(self) -> ExtractedLead:
        return ExtractedLead(
            **self.model_dump(), missing_fields=[field for field in OPTIONAL_FIELDS if getattr(self, field) is None],
        )


class ReviewAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["APPROVE", "REJECT"]


class LeadSummary(BaseModel):
    lead_id: UUID
    source: Source
    status: LeadStatus
    company_name: str | None
    contact_name: str | None
    email: str | None
    summary: str | None
    created_at: datetime


class LeadPage(BaseModel):
    leads: list[LeadSummary]
    total: int


class TraceEvent(BaseModel):
    id: int
    event_type: str
    source: Source
    external_id: str | None
    details: dict | None
    created_at: datetime


class LeadDetail(BaseModel):
    lead_id: UUID
    source: Source
    status: LeadStatus
    raw_text: str
    external_id: str | None
    created_at: datetime
    extracted: ExtractedLead | None
    enrichment: EnrichmentResult | None
    routing_reason: str | None
    review_reason: str | None
    trace: list[TraceEvent]
    webhook_deliveries: list[WebhookDelivery]
