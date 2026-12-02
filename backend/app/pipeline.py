from dataclasses import dataclass
from datetime import UTC, datetime

from .enrichment import enrich_lead
from .extraction import OPTIONAL_FIELDS, GeminiExtractor
from .intake_models import EnrichmentResult, ExtractedLead, IngestResponse
from .routing import route_lead


@dataclass(frozen=True)
class PipelineEvent:
    event_type: str
    details: dict
    created_at: datetime


@dataclass(frozen=True)
class PipelineResult:
    response: IngestResponse
    events: tuple[PipelineEvent, ...]


class LeadPipeline:
    def __init__(self, extractor: GeminiExtractor):
        self.extractor = extractor

    async def run(self, lead_id: str, raw_text: str) -> PipelineResult:
        extraction = await self.extractor.extract(raw_text)
        extracted = extraction.lead
        extraction_event = PipelineEvent(
            "EXTRACTION_SUCCEEDED" if extracted is not None else "EXTRACTION_FAILED",
            {"errors": list(extraction.errors), "attempts": len(extraction.errors) + int(extracted is not None)},
            datetime.now(UTC),
        )
        if extracted is not None:
            enrichment = await enrich_lead(extracted)
        else:
            enrichment = EnrichmentResult(
                domain_valid=False, is_free_email=False, website_live=False,
                website_status_code=None, website_title=None,
                enrichment_errors=["enrichment_skipped_extraction_failed"],
            )
        enrichment_event = PipelineEvent(
            "ENRICHMENT_COMPLETED" if extracted is not None else "ENRICHMENT_SKIPPED",
            enrichment.model_dump(mode="json"), datetime.now(UTC),
        )

        status, reason = route_lead(raw_text, extracted, extraction.actionable, enrichment)
        response = IngestResponse(
            lead_id=lead_id, status=status, routing_reason=reason, enrichment=enrichment,
            extracted=extracted if extracted is not None else ExtractedLead(
                contact_name=None, email=None, company_name=None, company_domain=None,
                budget=None, intent="UNKNOWN", urgency="LOW", summary="Extraction unavailable.",
                confidence_score=0.0, missing_fields=list(OPTIONAL_FIELDS),
            ),
        )
        routing_event = PipelineEvent("ROUTED", {"status": status, "reason": reason}, datetime.now(UTC))
        return PipelineResult(response, (extraction_event, enrichment_event, routing_event))
