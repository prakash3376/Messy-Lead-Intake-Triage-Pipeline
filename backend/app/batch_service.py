from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel
from sqlalchemy import Engine, select

from .batch_tables import csv_batch_rows, csv_batches
from .csv_upload import parse_csv
from .intake_models import RoutingStatus

RowStatus = Literal["QUEUED", "PROCESSING", "COMPLETED", "INVALID", "FAILED"]


class BatchCreated(BaseModel):
    batch_id: UUID
    total_rows: int
    status_url: str


class BatchCounts(BaseModel):
    queued: int = 0
    processing: int = 0
    completed: int = 0
    invalid: int = 0
    failed: int = 0


class BatchRow(BaseModel):
    row_number: int
    status: RowStatus
    lead_id: UUID | None
    routing_status: RoutingStatus | None
    error: str | None


class BatchStatus(BaseModel):
    batch_id: UUID
    status: Literal["QUEUED", "PROCESSING", "COMPLETED"]
    created_at: datetime
    total_rows: int
    processed_rows: int
    counts: BatchCounts
    warning: str | None
    rows: list[BatchRow]


def create_batch(engine: Engine, data: bytes) -> BatchCreated:
    parsed, warning = parse_csv(data)
    batch_id = uuid4()
    rows = []
    for row in parsed:
        fields = row.submission.model_dump() if row.submission else dict(raw_text=None, source=None, external_id=None)
        rows.append(dict(
            batch_id=batch_id, row_number=row.row_number,
            status="QUEUED" if row.submission else "INVALID", error=row.error, **fields,
        ))
    with engine.begin() as connection:
        connection.execute(csv_batches.insert().values(id=batch_id, warning=warning))
        connection.execute(csv_batch_rows.insert(), rows)
    return BatchCreated(batch_id=batch_id, total_rows=len(rows), status_url=f"/api/batches/{batch_id}")


def get_batch(engine: Engine, batch_id: UUID) -> BatchStatus | None:
    with engine.connect() as connection:
        batch = connection.execute(select(csv_batches).where(csv_batches.c.id == batch_id)).one_or_none()
        if batch is None:
            return None
        fields = csv_batch_rows.c
        records = connection.execute(select(
            fields.row_number, fields.status, fields.lead_id, fields.routing_status, fields.error,
        ).where(fields.batch_id == batch_id).order_by(fields.row_number)).mappings()
        rows = [BatchRow.model_validate(record) for record in records]
    statuses = [row.status for row in rows]
    counts = BatchCounts(**{state: statuses.count(state.upper()) for state in BatchCounts.model_fields})
    processed = counts.completed + counts.invalid + counts.failed
    if processed == len(rows):
        status = "COMPLETED"
    elif counts.processing or counts.completed or counts.failed:
        status = "PROCESSING"
    else:
        status = "QUEUED"
    return BatchStatus(
        batch_id=batch_id, created_at=batch.created_at, status=status, total_rows=len(rows),
        processed_rows=processed, counts=counts, warning=batch.warning, rows=rows,
    )
