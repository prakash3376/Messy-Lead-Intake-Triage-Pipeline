import re

from .enrichment import email_domain
from .intake_models import EnrichmentResult, ExtractedLead, RoutingStatus

MIN_CONFIDENCE = 0.75
SPAM_PATTERNS = (
    re.compile(r"^\s*buy\s+(?:cheap\s+)?(?:followers|likes|subscribers)\b", re.IGNORECASE),
    re.compile(r"^\s*click\s+here\s+to\s+(?:claim|collect)\s+(?:your|a)\s+(?:prize|reward)\b", re.IGNORECASE),
)


def route_lead(
    raw_text: str, extracted: ExtractedLead | None, actionable: bool, enrichment: EnrichmentResult,
) -> tuple[RoutingStatus, str]:
    if extracted is None:
        return "NEEDS_REVIEW", "Extraction failed. Review the original lead text."
    if extracted.intent == "SPAM" or any(pattern.search(raw_text) for pattern in SPAM_PATTERNS):
        return "REJECTED", "The message was identified as spam."
    content = [char.casefold() for char in raw_text if char.isalnum()]
    if not content or (len(content) >= 5 and len(set(content)) == 1):
        return "REJECTED", "The message contains no readable request."
    if not actionable:
        return "REJECTED", "The message contains no actionable request."
    if extracted.intent == "SUPPORT":
        return "NEEDS_REVIEW", "Support requests require human review."
    if extracted.intent not in {"SALES", "PARTNERSHIP"}:
        return "NEEDS_REVIEW", "The request has no confirmed sales or partnership intent."
    if extracted.confidence_score < MIN_CONFIDENCE:
        return "NEEDS_REVIEW", "Extraction confidence is below 0.75."
    if not email_domain(extracted.email):
        return "NEEDS_REVIEW", "No usable contact email was provided."
    if enrichment.domain_valid and not enrichment.is_free_email:
        return "AUTO_QUALIFIED", "Actionable request with a verified business email domain."
    if enrichment.website_live:
        return "AUTO_QUALIFIED", "Actionable request with a usable email and a verified company website."
    if enrichment.is_free_email:
        return "NEEDS_REVIEW", "The contact uses a free email domain and the company website was not verified."
    return "NEEDS_REVIEW", "Neither the business email domain nor the company website was verified."
