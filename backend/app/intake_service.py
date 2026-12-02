import asyncio
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from .intake_models import IngestResponse, IntakePending, IntakeProcessing, IntakeSubmission
from .intake_tables import intake_audit_events, intake_records
from .pipeline import LeadPipeline
from .provider_limit import ProviderBusy
from .webhook_service import enqueue_delivery

PROCESSING_LEASE = timedelta(minutes=2)


@dataclass(frozen=True)
class IntakeResult:
    http_status: int
    body: IngestResponse | IntakePending | IntakeProcessing


def current_result(connection: Connection, lead_id: UUID) -> IntakeResult:
    record = connection.execute(
        select(
            intake_records.c.processing_state, intake_records.c.response_status, intake_records.c.response_body,
        ).where(intake_records.c.id == lead_id)
    ).one()
    if record.processing_state == "COMPLETED":
        return IntakeResult(record.response_status, IngestResponse.model_validate(record.response_body))
    if record.processing_state == "PROCESSING":
        return IntakeResult(202, IntakeProcessing(lead_id=str(lead_id)))
    return IntakeResult(503, IntakePending(lead_id=str(lead_id)))


def submit_intake(
    engine: Engine, submission: IntakeSubmission, pipeline: LeadPipeline | None = None,
) -> IntakeResult:
    """Persist a submission from any channel using a READ COMMITTED PostgreSQL engine."""
    normalized_text = submission.raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    fingerprint = sha256(normalized_text.encode("utf-8")).hexdigest()

    with engine.begin() as connection:
        statement = (
            insert(intake_records)
            .values(
                id=uuid4(),
                raw_text=submission.raw_text,
                source=submission.source,
                external_id=submission.external_id,
                fingerprint=fingerprint,
            )
            .on_conflict_do_nothing(constraint="uq_intake_records_fingerprint")
            .returning(intake_records.c.id)
        )
        lead_id = connection.execute(statement).scalar_one_or_none()
        event_type = "INTAKE_ACCEPTED"
        if lead_id is None:
            # READ COMMITTED gives this statement a fresh snapshot after the conflicting insert commits.
            lead_id = connection.execute(
                select(intake_records.c.id).where(intake_records.c.fingerprint == fingerprint)
            ).scalar_one()
            event_type = "DUPLICATE_RECEIVED"

        connection.execute(
            intake_audit_events.insert().values(
                lead_id=lead_id,
                event_type=event_type,
                source=submission.source,
                external_id=submission.external_id,
            )
        )
        if pipeline is None:
            return current_result(connection, lead_id)

        token = uuid4()
        record = connection.execute(
            intake_records.update().where(
                intake_records.c.id == lead_id,
                or_(
                    intake_records.c.processing_state == "PENDING",
                    and_(
                        intake_records.c.processing_state == "PROCESSING",
                        intake_records.c.updated_at <= func.clock_timestamp() - PROCESSING_LEASE,
                    ),
                ),
            ).values(
                processing_state="PROCESSING", processing_token=token, updated_at=func.clock_timestamp(),
            ).returning(intake_records.c.raw_text, intake_records.c.source, intake_records.c.external_id)
        ).one_or_none()
        if record is None:
            return current_result(connection, lead_id)
        connection.execute(intake_audit_events.insert().values(
            lead_id=lead_id, event_type="PROCESSING_STARTED", source=record.source, external_id=record.external_id,
        ))

    # External calls run after releasing the transaction and its database connection.
    try:
        processed = asyncio.run(pipeline.run(str(lead_id), record.raw_text))
    except ProviderBusy:
        with engine.begin() as connection:
            released = connection.execute(
                intake_records.update().where(
                    intake_records.c.id == lead_id, intake_records.c.processing_token == token,
                ).values(processing_state="PENDING", processing_token=None).returning(intake_records.c.id)
            ).scalar_one_or_none()
            if released is None:
                return current_result(connection, lead_id)
            connection.execute(intake_audit_events.insert().values(
                lead_id=lead_id, event_type="PROCESSING_DEFERRED", source=record.source, external_id=record.external_id,
            ))
        return IntakeResult(503, IntakePending(lead_id=str(lead_id), error="Provider is busy. Lead saved. Retry shortly."))
    with engine.begin() as connection:
        completed = connection.execute(
            intake_records.update().where(
                intake_records.c.id == lead_id, intake_records.c.processing_token == token,
            ).values(
                processing_state="COMPLETED", processing_token=None, response_status=201,
                response_body=processed.response.model_dump(mode="json"),
            ).returning(intake_records.c.id)
        ).scalar_one_or_none()
        if completed is None:
            return current_result(connection, lead_id)
        connection.execute(intake_audit_events.insert(), [
            {
                "lead_id": lead_id, "event_type": event.event_type, "source": record.source,
                "external_id": record.external_id, "details": event.details, "created_at": event.created_at,
            }
            for event in processed.events
        ])
        if processed.response.status == "AUTO_QUALIFIED":
            enqueue_delivery(connection, lead_id, processed.response.model_dump(mode="json"))
    return IntakeResult(201, processed.response)
