import asyncio
import logging
from datetime import timedelta
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import Connection, Engine, Row, and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from yarl import URL

from .intake_tables import intake_audit_events, intake_records
from .webhook_models import WebhookDelivery, WebhookSetting
from .webhook_tables import webhook_deliveries, webhook_settings
from .webhook_transport import DeliveryOutcome, post_delivery

delivery = webhook_deliveries.c
CLAIM_LEASE = timedelta(minutes=2)
logger = logging.getLogger(__name__)


def get_setting(engine: Engine) -> WebhookSetting:
    with engine.connect() as connection:
        destination = connection.scalar(select(webhook_settings.c.destination).where(webhook_settings.c.id == 1))
    return WebhookSetting(configured=bool(destination), hostname=URL(destination).raw_host if destination else None)


def set_setting(engine: Engine, destination: str | None) -> WebhookSetting:
    statement = insert(webhook_settings).values(id=1, destination=destination)
    with engine.begin() as connection:
        connection.execute(statement.on_conflict_do_update(
            index_elements=[webhook_settings.c.id], set_={"destination": destination},
        ))
    return WebhookSetting(configured=bool(destination), hostname=URL(destination).raw_host if destination else None)


def to_delivery(row: Row) -> WebhookDelivery:
    return WebhookDelivery(
        delivery_id=row.id, transition=row.transition, status=row.status,
        hostname=URL(row.destination).raw_host if row.destination else None,
        attempt_count=row.attempt_count, created_at=row.created_at, last_attempt_at=row.last_attempt_at,
        finished_at=row.finished_at, http_status=row.http_status, error=row.error,
    )


def list_deliveries(connection: Connection, lead_id: UUID) -> list[WebhookDelivery]:
    rows = connection.execute(select(webhook_deliveries).where(delivery.lead_id == lead_id).order_by(delivery.created_at))
    return [to_delivery(row) for row in rows]


def audit_delivery(connection: Connection, row: Row, event: str) -> None:
    lead = intake_records.c
    details = to_delivery(row).model_dump(mode="json")
    values = select(lead.id, lead.source, lead.external_id).where(lead.id == row.lead_id)
    source = connection.execute(values).one()
    connection.execute(intake_audit_events.insert().values(
        lead_id=row.lead_id, source=source.source, external_id=source.external_id, event_type=event, details=details,
    ))


def enqueue_delivery(connection: Connection, lead_id: UUID, payload: dict) -> None:
    destination = connection.scalar(select(webhook_settings.c.destination).where(webhook_settings.c.id == 1))
    delivery_id = uuid4()
    status = "QUEUED" if destination else "NOT_CONFIGURED"
    row = connection.execute(
        insert(webhook_deliveries).values(
            id=delivery_id, lead_id=lead_id, transition=payload["status"], status=status, destination=destination,
            payload={**payload, "delivery_id": str(delivery_id)}, finished_at=None if destination else func.now(),
        ).on_conflict_do_nothing(constraint="uq_webhook_deliveries_transition").returning(*delivery)
    ).one_or_none()
    if row is not None:
        audit_delivery(connection, row, f"WEBHOOK_{status}")


def retry_delivery(engine: Engine, lead_id: UUID, delivery_id: UUID, attempt_count: int) -> WebhookDelivery:
    selection = (delivery.id == delivery_id, delivery.lead_id == lead_id)
    with engine.begin() as connection:
        row = connection.execute(
            select(webhook_deliveries).where(*selection).with_for_update()
        ).one_or_none()
        if row is None:
            raise HTTPException(404, "Webhook delivery not found.")
        if row.status == "NOT_CONFIGURED":
            raise HTTPException(409, "No destination was configured for this delivery.")
        if row.status != "FAILED" or row.attempt_count != attempt_count:
            return to_delivery(row)
        row = connection.execute(webhook_deliveries.update().where(*selection).values(
            status="QUEUED", error=None, http_status=None, finished_at=None,
        ).returning(*delivery)).one()
        audit_delivery(connection, row, "WEBHOOK_RETRY_QUEUED")
        return to_delivery(row)


def process_delivery(engine: Engine) -> bool:
    clock = func.clock_timestamp()
    with engine.begin() as connection:
        candidate = connection.execute(
            select(webhook_deliveries).where(or_(
                delivery.status == "QUEUED",
                and_(delivery.status == "SENDING", delivery.claim_expires_at <= clock),
            )).order_by(delivery.created_at, delivery.id).limit(1).with_for_update(skip_locked=True)
        ).one_or_none()
        if candidate is None:
            return False
        statement = webhook_deliveries.update().where(delivery.id == candidate.id)
        if candidate.status == "SENDING":
            interrupted = connection.execute(statement.values(
                status="FAILED", error="Delivery was interrupted. Receiver outcome is unknown.",
                finished_at=clock, claim_token=None, claim_expires_at=None,
            ).returning(*delivery)).one()
            audit_delivery(connection, interrupted, "WEBHOOK_FAILED")
            return True
        claimed = connection.execute(statement.values(
            status="SENDING", attempt_count=delivery.attempt_count + 1, last_attempt_at=clock,
            claim_token=uuid4(), claim_expires_at=clock + CLAIM_LEASE,
        ).returning(*delivery)).one()
        audit_delivery(connection, claimed, "WEBHOOK_ATTEMPT_STARTED")

    try:
        outcome = asyncio.run(post_delivery(claimed.destination, claimed.payload, claimed.id))
    except Exception as error:
        logger.warning("Webhook transport failed (%s)", type(error).__name__)
        outcome = DeliveryOutcome(error="The webhook transport failed unexpectedly.")
    status = "FAILED" if outcome.error else "DELIVERED"
    with engine.begin() as connection:
        row = connection.execute(statement.where(delivery.claim_token == claimed.claim_token).values(
            status=status, http_status=outcome.http_status, error=outcome.error, finished_at=clock,
            claim_token=None, claim_expires_at=None,
        ).returning(*delivery)).one_or_none()
        if row is not None:
            audit_delivery(connection, row, f"WEBHOOK_{status}")
    return True


async def run_webhook_worker(engine: Engine, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            if await asyncio.to_thread(process_delivery, engine):
                continue
        except Exception as error:
            logger.warning("Webhook worker will resume after a storage error (%s)", type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=1)
        except TimeoutError:
            pass
