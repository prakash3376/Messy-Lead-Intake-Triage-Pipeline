import asyncio
import os
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from app.extraction import ExtractionResult, GeminiExtractor
from app.intake_models import MAX_RAW_TEXT_LENGTH, ExtractedLead
from app.intake_tables import intake_audit_events, intake_records
from app.main import app
from app.pipeline import LeadPipeline

ENDPOINT = "/api/ingest"


class IntakeValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_input_returns_400_without_accessing_storage(self):
        cases = [
            ({}, "raw_text"),
            ({"raw_text": ""}, "raw_text"),
            ({"raw_text": " \n\t"}, "raw_text"),
            ({"raw_text": 123}, "raw_text"),
            ({"raw_text": None}, "raw_text"),
            ({"raw_text": ["text"]}, "raw_text"),
            ({"raw_text": "x" * (MAX_RAW_TEXT_LENGTH + 1)}, "raw_text"),
            ({"raw_text": "text\x00"}, "raw_text"),
            ({"raw_text": "text", "source": "csv"}, "source"),
            ({"raw_text": "text", "external_id": 123}, "external_id"),
        ]
        with patch("app.main.submit_intake") as submit:
            client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app), base_url="http://test"))
            for payload, field in cases:
                with self.subTest(field=field, input_type=type(payload.get(field)).__name__):
                    response = await client.post(ENDPOINT, json={"source": "email", **payload})
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["field"], field)
                    self.assertTrue(response.json()["error"])
            for body in (b"", b"{", b'{"raw_text":"\\ud800","source":"email"}'):
                response = await client.post(ENDPOINT, content=body, headers={"Content-Type": "application/json"})
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["error"])
            submit.assert_not_called()


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "Set TEST_DATABASE_URL to a PostgreSQL test database")
class IntakePostgresTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(os.environ["TEST_DATABASE_URL"])
        schema = f"test_intake_{uuid4().hex}"
        admin = create_engine(url)
        cls.addClassCleanup(admin.dispose)
        with admin.begin() as connection:
            connection.execute(CreateSchema(schema))

        def drop_schema():
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))

        cls.addClassCleanup(drop_schema)
        options = f"{url.query.get('options', '')} -csearch_path={schema}".strip()
        schema_url = url.update_query_dict({"options": options})
        cls.engine = create_engine(schema_url, isolation_level="READ COMMITTED")
        cls.addClassCleanup(cls.engine.dispose)
        config = Config(Path(__file__).resolve().parents[1] / "alembic.ini")
        with patch.dict(os.environ, DATABASE_URL=schema_url.render_as_string(hide_password=False)):
            command.upgrade(config, "head")
            command.check(config)

    async def asyncSetUp(self):
        self.enterContext(patch("app.main.engine", self.engine))
        self.enterContext(patch("app.main.pipeline", None))
        self.client = await self.enterAsyncContext(
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test")
        )

    async def submit(self, raw_text, source="email", external_id=None):
        return await self.client.post(
            ENDPOINT, json={"raw_text": raw_text, "source": source, "external_id": external_id}
        )

    async def test_preserves_original_while_deduplicating_normalized_text(self):
        raw_text = "  Synthetic  demo request\r\nFrom Example Co  "
        first = await self.submit(raw_text, "form", "original")
        duplicate = await self.submit("Synthetic  demo request\nFrom Example Co", "transcript", "repeat")
        different = await self.submit("Synthetic demo request\nFrom Example Co", "dm")
        self.assertEqual((first.status_code, duplicate.status_code, different.status_code), (503, 503, 503))
        self.assertEqual(first.json(), duplicate.json())
        self.assertEqual(first.json()["status"], "PENDING")
        self.assertNotEqual(first.json()["lead_id"], different.json()["lead_id"])
        lead_id = UUID(first.json()["lead_id"])
        with self.engine.connect() as connection:
            record = connection.execute(select(intake_records).filter_by(id=lead_id)).one()
            events = connection.execute(
                select(intake_audit_events).filter_by(lead_id=lead_id).order_by(intake_audit_events.c.id)
            ).all()
        self.assertEqual((record.raw_text, record.source, record.external_id), (raw_text, "form", "original"))
        self.assertEqual(record.processing_state, "PENDING")
        self.assertIsNotNone(record.created_at.tzinfo)
        self.assertIsNotNone(record.updated_at.tzinfo)
        self.assertEqual(
            [(e.event_type, e.source, e.external_id) for e in events],
            [("INTAKE_ACCEPTED", "form", "original"), ("DUPLICATE_RECEIVED", "transcript", "repeat")],
        )

    async def test_concurrent_submissions_create_one_lead(self):
        raw_text = "Synthetic request submitted simultaneously"
        sources = ["form", "email", "dm", "transcript"] * 2
        responses = await asyncio.gather(*(self.submit(raw_text, source) for source in sources))
        self.assertEqual({response.status_code for response in responses}, {503})
        lead_ids = {UUID(response.json()["lead_id"]) for response in responses}
        with self.engine.connect() as connection:
            rows = connection.execute(select(intake_records.c.id).filter_by(raw_text=raw_text)).scalars().all()
            self.assertEqual(len(rows), 1)
            events = connection.scalars(select(intake_audit_events.c.event_type).filter_by(lead_id=rows[0])).all()
        self.assertEqual(lead_ids, set(rows))
        self.assertCountEqual(events, ["INTAKE_ACCEPTED"] + ["DUPLICATE_RECEIVED"] * 7)

    async def test_in_progress_duplicate_and_completed_replay(self):
        for original_status in (200, 201):
            with self.subTest(original_status=original_status):
                raw_text = f"Synthetic replay test {original_status}"
                first = await self.submit(raw_text)
                lead_id = first.json()["lead_id"]
                lead = intake_records.update().where(intake_records.c.id == UUID(lead_id))
                with self.engine.begin() as connection:
                    connection.execute(lead.values(processing_state="PROCESSING"))
                processing = await self.submit(raw_text, "dm")
                self.assertEqual(processing.status_code, 202)
                self.assertEqual(processing.json(), {"lead_id": lead_id, "status": "PROCESSING"})

                body = {
                    "lead_id": lead_id,
                    "status": "NEEDS_REVIEW",
                    "extracted": {
                        "contact_name": None, "email": None, "company_name": None, "company_domain": None,
                        "intent": "UNKNOWN", "urgency": "LOW", "budget": None, "summary": "Synthetic test",
                        "confidence_score": 0.1,
                        "missing_fields": ["contact_name", "email", "company_name", "company_domain", "budget"],
                    },
                    "enrichment": {
                        "domain_valid": False, "is_free_email": False, "website_live": False,
                        "website_status_code": None, "website_title": None, "enrichment_errors": [],
                    },
                    "routing_reason": "Synthetic test fixture",
                }
                with self.engine.begin() as connection:
                    connection.execute(lead.values(
                        processing_state="COMPLETED", response_status=original_status, response_body=body,
                    ))
                replay = await self.submit(raw_text, "transcript")
                self.assertEqual(replay.status_code, original_status)
                self.assertEqual(replay.json(), body)

    async def test_pipeline_claim_concurrency_completion_and_replay(self):
        raw_text = "Synthetic pricing request from Alex, alex@sample.example"
        extracted = ExtractedLead(
            contact_name="Alex", email="alex@sample.example", company_name=None, company_domain=None,
            intent="SALES", urgency="LOW", budget=None, summary="A pricing request", confidence_score=0.75,
            missing_fields=["company_name", "company_domain", "budget"],
        )
        started, release = Event(), Event()

        async def extract(_):
            started.set()
            if not await asyncio.to_thread(release.wait, 5):
                raise AssertionError("Processing test did not release extraction")
            return ExtractionResult(extracted, True)

        extractor = GeminiExtractor(SecretStr("test"), "test-model")
        with patch("app.main.pipeline", LeadPipeline(extractor)), patch.object(
            extractor, "extract", side_effect=extract,
        ) as send, patch("app.enrichment.check_mx", new_callable=AsyncMock, return_value=(True, None)):
            task = asyncio.create_task(self.submit(raw_text))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 5))
                duplicate = await self.submit(raw_text, "dm")
                self.assertEqual(duplicate.status_code, 202)
            finally:
                release.set()
                original = await task
            self.assertEqual(original.status_code, 201)
            self.assertEqual(original.json()["status"], "AUTO_QUALIFIED")
            self.assertEqual(duplicate.json()["lead_id"], original.json()["lead_id"])
            replay = await self.submit(raw_text, "transcript")
            self.assertEqual((replay.status_code, replay.json()), (201, original.json()))
            send.assert_awaited_once_with(raw_text)

        lead_id = UUID(original.json()["lead_id"])
        with self.engine.connect() as connection:
            record = connection.execute(select(intake_records).filter_by(id=lead_id)).one()
            events = connection.execute(
                select(intake_audit_events).filter_by(lead_id=lead_id).order_by(intake_audit_events.c.id)
            ).all()
        self.assertEqual(record.response_body, original.json())
        self.assertEqual(record.processing_state, "COMPLETED")
        self.assertIsNone(record.processing_token)
        stages = [event for event in events if event.details is not None]
        self.assertEqual([event.event_type for event in stages], ["EXTRACTION_SUCCEEDED", "ENRICHMENT_COMPLETED", "ROUTED"])
        self.assertTrue(all(event.created_at.tzinfo for event in stages))

    async def test_expired_claim_can_be_recovered_and_extraction_failure_is_retained(self):
        raw_text = "Synthetic abandoned processing attempt"
        pending = await self.submit(raw_text)
        lead_id = UUID(pending.json()["lead_id"])
        with self.engine.begin() as connection:
            connection.execute(intake_records.update().where(intake_records.c.id == lead_id).values(
                processing_state="PROCESSING", processing_token=uuid4(), updated_at=datetime.now(UTC) - timedelta(minutes=3),
            ))
        extractor = GeminiExtractor(SecretStr("test"), "test-model")
        with patch("app.main.pipeline", LeadPipeline(extractor)), patch.object(
            extractor, "_request", return_value=b"{",
        ) as send:
            response = await self.submit(raw_text, "form")
        self.assertEqual(send.await_count, 2)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["lead_id"], str(lead_id))
        self.assertEqual(response.json()["status"], "NEEDS_REVIEW")
        with self.engine.connect() as connection:
            event = connection.execute(select(intake_audit_events).filter_by(
                lead_id=lead_id, event_type="EXTRACTION_FAILED",
            )).one()
        self.assertEqual(event.details, {"errors": ["gemini_invalid_output"] * 2, "attempts": 2})
