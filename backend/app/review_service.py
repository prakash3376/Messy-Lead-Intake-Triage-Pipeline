import csv
import io
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Connection, Engine, func, select
from sqlalchemy.dialects.postgresql import JSONB, insert

from .intake_tables import intake_audit_events, intake_records
from .review_models import LeadDetail, LeadFilter, LeadPage, LeadSummary, ReviewFields
from .review_tables import lead_reviews
from .webhook_service import enqueue_delivery, list_deliveries

records = intake_records.c
reviews = lead_reviews.c
lead_join = intake_records.outerjoin(lead_reviews, records.id == reviews.lead_id)
status_column = func.coalesce(reviews.status, records.response_body["status"].astext, records.processing_state)
extraction = func.coalesce(reviews.extracted, records.response_body["extracted"], type_=JSONB)
review_reason = {
    "APPROVED": "Approved by a human reviewer.",
    "REJECTED": "Rejected by a human reviewer.",
}


def with_filter(statement, status: LeadFilter | None):
    return statement.where(status_column == status) if status is not None else statement


def list_leads(engine: Engine, status: LeadFilter | None, limit: int, offset: int) -> LeadPage:
    statement = select(
        records.id.label("lead_id"), records.source, status_column.label("status"), records.created_at,
        *(extraction[field].astext.label(field) for field in ("company_name", "contact_name", "email", "summary")),
    ).select_from(lead_join).order_by(records.created_at.desc(), records.id.desc())
    with engine.connect() as connection:
        total = connection.scalar(with_filter(select(func.count()).select_from(lead_join), status))
        rows = connection.execute(with_filter(statement, status).limit(limit).offset(offset)).mappings()
        return LeadPage(leads=[LeadSummary.model_validate(row) for row in rows], total=total)


def read_lead(connection: Connection, lead_id: UUID) -> LeadDetail:
    row = connection.execute(select(
        intake_records, reviews.status.label("review_status"), reviews.extracted.label("review_extracted"),
    ).select_from(lead_join).where(records.id == lead_id)).one_or_none()
    if row is None:
        raise HTTPException(404, "Lead not found.")
    original = row.response_body or {}
    trace = connection.execute(select(intake_audit_events).where(
        intake_audit_events.c.lead_id == lead_id,
    ).order_by(intake_audit_events.c.id)).mappings().all()
    return LeadDetail(
        lead_id=lead_id, source=row.source, raw_text=row.raw_text, external_id=row.external_id,
        created_at=row.created_at, status=row.review_status or original.get("status", row.processing_state),
        extracted=row.review_extracted or original.get("extracted"), enrichment=original.get("enrichment"),
        routing_reason=original.get("routing_reason"), review_reason=review_reason.get(row.review_status), trace=trace,
        webhook_deliveries=list_deliveries(connection, lead_id),
    )


def update_review(
    engine: Engine, lead_id: UUID, *, edits: ReviewFields | None = None, action: str | None = None,
) -> LeadDetail:
    with engine.begin() as connection:
        lead = connection.execute(select(intake_records).where(records.id == lead_id).with_for_update()).one_or_none()
        if lead is None:
            raise HTTPException(404, "Lead not found.")
        original = lead.response_body or {}
        review = connection.execute(select(lead_reviews).where(reviews.lead_id == lead_id)).one_or_none()
        status = review.status if review else original.get("status", lead.processing_state)
        target = {"APPROVE": "APPROVED", "REJECT": "REJECTED"}.get(action)
        if review and target == status:
            return read_lead(connection, lead_id)
        if status != "NEEDS_REVIEW":
            raise HTTPException(409, "Only leads that need review can be edited or decided.")

        previous = review.extracted if review else original["extracted"]
        extracted = edits.to_extracted().model_dump(mode="json") if edits else previous
        if target is None and extracted == previous:
            return read_lead(connection, lead_id)
        new_status = target or status
        statement = insert(lead_reviews).values(lead_id=lead_id, status=new_status, extracted=extracted)
        connection.execute(statement.on_conflict_do_update(
            index_elements=[reviews.lead_id], set_={"status": new_status, "extracted": extracted, "updated_at": func.now()},
        ))
        details = {"original_extraction": original["extracted"], "extracted": extracted}
        if target is None:
            details["previous_extraction"] = previous
        else:
            details["reason"] = review_reason[target]
        connection.execute(intake_audit_events.insert().values(
            lead_id=lead_id, source=lead.source, external_id=lead.external_id,
            event_type=f"REVIEW_{target}" if target else "REVIEW_EDITED", details=details,
        ))
        if target == "APPROVED":
            enqueue_delivery(connection, lead_id, {
                **original, "status": target, "extracted": extracted, "routing_reason": review_reason[target],
            })
        return read_lead(connection, lead_id)


EXPORT_FIELDS = (
    "contact_name", "email", "company_name", "company_domain", "intent", "urgency", "budget", "summary", "confidence_score",
)


def spreadsheet_safe(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(tuple("=+-@＝＋－＠"))
    ):
        return "'" + value
    return value


def export_leads(engine: Engine, status: LeadFilter | None):
    statement = select(
        records.id, status_column.label("status"), records.source, records.external_id, records.created_at,
        extraction.label("extracted"), records.response_body["routing_reason"].astext.label("original_reason"),
        reviews.status.label("review_status"), records.raw_text,
    ).select_from(lead_join).order_by(records.created_at.desc(), records.id.desc())
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, quoting=csv.QUOTE_ALL)
    writer.writerow((
        "lead_id", "status", "source", "external_id", "created_at", *EXPORT_FIELDS, "routing_reason", "review_reason", "raw_text",
    ))
    yield "\ufeff" + buffer.getvalue()
    buffer.seek(0)
    buffer.truncate()
    with engine.connect() as connection:
        for row in connection.execution_options(yield_per=250).execute(with_filter(statement, status)):
            extracted = row.extracted or {}
            values = (
                row.id, row.status, row.source, row.external_id, row.created_at.isoformat(),
                *(extracted.get(field) for field in EXPORT_FIELDS),
                row.original_reason, review_reason.get(row.review_status), row.raw_text,
            )
            writer.writerow(spreadsheet_safe(value) for value in values)
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate()
