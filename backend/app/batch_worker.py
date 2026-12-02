import asyncio
import logging
from datetime import timedelta
from uuid import UUID, uuid4

from sqlalchemy import Engine, Row, func, select
from sqlalchemy.exc import OperationalError, TimeoutError as DatabaseTimeout

from .batch_tables import csv_batch_rows
from .intake_models import IngestResponse, IntakeSubmission
from .intake_service import submit_intake
from .pipeline import LeadPipeline

WORKER_CONCURRENCY = 3
ROW_LEASE = timedelta(minutes=2)
ROW_RETRY_DELAY = timedelta(seconds=5)
logger = logging.getLogger(__name__)


def claim_row(engine: Engine) -> Row | None:
    fields = csv_batch_rows.c
    clock = func.clock_timestamp()
    with engine.begin() as connection:
        candidate = connection.execute(
            select(fields.batch_id, fields.row_number)
            .where(fields.status.in_(["QUEUED", "PROCESSING"]), fields.available_at <= clock)
            .order_by(fields.available_at, fields.batch_id, fields.row_number)
            .limit(1)
            .with_for_update(skip_locked=True)
        ).one_or_none()
        if candidate is None:
            return None
        return connection.execute(
            csv_batch_rows.update().where(
                fields.batch_id == candidate.batch_id, fields.row_number == candidate.row_number,
            ).values(
                status="PROCESSING", claim_token=uuid4(), available_at=clock + ROW_LEASE, updated_at=clock,
            ).returning(*fields)
        ).one()


def process_next_row(engine: Engine, pipeline: LeadPipeline) -> bool:
    row = claim_row(engine)
    if row is None:
        return False

    try:
        submission = IntakeSubmission(raw_text=row.raw_text, source=row.source, external_id=row.external_id)
        result = submit_intake(engine, submission, pipeline)
    except (OperationalError, DatabaseTimeout):
        # Leave the lease in place when storage is unavailable so the work can be resumed.
        raise
    except Exception as error:
        logger.warning("CSV row processing failed (%s)", type(error).__name__)
        values = dict(status="FAILED", error="Processing failed unexpectedly.")
    else:
        values = {"lead_id": UUID(result.body.lead_id), "error": None}
        if isinstance(result.body, IngestResponse):
            values.update(status="COMPLETED", routing_status=result.body.status)
            if "enrichment_skipped_extraction_failed" in result.body.enrichment.enrichment_errors:
                values.update(status="FAILED", error="Extraction failed. The saved lead needs review.")
        else:
            values.update(status="QUEUED", available_at=func.clock_timestamp() + ROW_RETRY_DELAY)

    fields = csv_batch_rows.c
    with engine.begin() as connection:
        connection.execute(csv_batch_rows.update().where(
            fields.batch_id == row.batch_id, fields.row_number == row.row_number, fields.claim_token == row.claim_token,
        ).values(**values, claim_token=None, updated_at=func.clock_timestamp()))
    return True


async def run_batch_workers(engine: Engine, pipeline: LeadPipeline, stop: asyncio.Event) -> None:
    async def work() -> None:
        while not stop.is_set():
            try:
                if await asyncio.to_thread(process_next_row, engine, pipeline):
                    continue
            except Exception as error:
                logger.warning("CSV worker will retry after a storage or claim error (%s)", type(error).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass

    await asyncio.gather(*(work() for _ in range(WORKER_CONCURRENCY)))
