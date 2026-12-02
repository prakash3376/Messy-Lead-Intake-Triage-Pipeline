from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import Engine, select
from sqlalchemy.dialects.postgresql import insert

from .intake_models import IngestResponse, IntakePending, IntakeProcessing, IntakeSubmission
from .intake_tables import intake_audit_events, intake_records


@dataclass(frozen=True)
class IntakeResult:
    http_status: int
    body: IngestResponse | IntakePending | IntakeProcessing


def submit_intake(engine: Engine, submission: IntakeSubmission) -> IntakeResult:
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
            record = connection.execute(
                select(
                    intake_records.c.id,
                    intake_records.c.processing_state,
                    intake_records.c.response_status,
                    intake_records.c.response_body,
                ).where(intake_records.c.fingerprint == fingerprint)
            ).one()
            lead_id = record.id
            event_type = "DUPLICATE_RECEIVED"
            if record.processing_state == "COMPLETED":
                result = IntakeResult(
                    record.response_status, IngestResponse.model_validate(record.response_body)
                )
            elif record.processing_state == "PROCESSING":
                result = IntakeResult(202, IntakeProcessing(lead_id=str(lead_id)))
            else:
                result = IntakeResult(503, IntakePending(lead_id=str(lead_id)))
        else:
            result = IntakeResult(503, IntakePending(lead_id=str(lead_id)))

        connection.execute(
            intake_audit_events.insert().values(
                lead_id=lead_id,
                event_type=event_type,
                source=submission.source,
                external_id=submission.external_id,
            )
        )
    return result
