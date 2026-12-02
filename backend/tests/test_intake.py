import asyncio
import csv
import io
import json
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
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from app.batch_tables import csv_batch_rows
from app.batch_worker import claim_row
from app.csv_upload import MAX_CSV_BYTES, MAX_REQUEST_BYTES
from app.extraction import ExtractionError, ExtractionResult, GeminiExtractor
from app.intake_models import MAX_RAW_TEXT_LENGTH, ExtractedLead
from app.intake_tables import intake_audit_events, intake_records, provider_rate_limits
from app.main import app, lifespan
from app.pipeline import LeadPipeline
from app.provider_limit import GeminiRateLimiter, ProviderBusy
from app.webhook_service import process_delivery, set_setting
from app.webhook_tables import webhook_deliveries
from app.webhook_transport import DeliveryOutcome

ENDPOINT = "/api/ingest"
BATCH_ENDPOINT = "/api/batches"


def make_csv(rows):
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["source", "raw_text", "external_id"])
    writer.writerows(rows)
    return stream.getvalue().encode()


def make_extractor(limiter=None):
    extractor = GeminiExtractor(SecretStr("synthetic-test-key"), "test-model", limiter=limiter)

    async def provider(raw_text):
        if raw_text == "Synthetic malformed output":
            return b"{"
        if raw_text == "Synthetic provider failure":
            raise ExtractionError("gemini_http_503", retryable=True)
        model_output = dict(
            contact_name=None, email=None, company_name=None, company_domain=None, budget=None,
            intent="SALES", urgency="LOW", summary="Synthetic request", confidence_score=0.75,
            missing_fields=[], actionable=True,
        )
        return json.dumps({"candidates": [{
            "finishReason": "STOP", "content": {"parts": [{"text": json.dumps(model_output)}]},
        }]}).encode()

    extractor._request = AsyncMock(side_effect=provider)
    return extractor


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

    async def upload(self, content):
        return await self.client.post(BATCH_ENDPOINT, files={"file": ("batch.csv", content, "text/csv")})

    async def wait_for_batch(self, path):
        async with asyncio.timeout(10):
            while True:
                response = await self.client.get(path)
                self.assertEqual(response.status_code, 200)
                body = response.json()
                if body["status"] == "COMPLETED":
                    return body
                await asyncio.sleep(0.05)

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
        self.assertEqual([event.event_type for event in stages], [
            "EXTRACTION_SUCCEEDED", "ENRICHMENT_COMPLETED", "ROUTED", "WEBHOOK_NOT_CONFIGURED",
        ])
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

    async def test_mixed_csv_batch_and_direct_intake_share_provider_limit(self):
        multiline = "Synthetic main line\r\nSecond line with a comma, and a quote \""
        rows = [
            ("email", multiline, "original"), ("dm", multiline.replace("\r\n", "\n"), "duplicate"),
            ("", "Missing source", ""), ("form", "", ""), ("form",),
            ("csv", "Invalid source", ""), ("email", "Synthetic malformed output", ""),
            ("email", "Synthetic provider failure", ""),
        ] + [("transcript", f"Synthetic valid row {number}", "") for number in range(24)]
        limiter = GeminiRateLimiter(self.engine, timedelta(milliseconds=15))
        extractor = make_extractor(limiter)

        accepted = await self.upload(make_csv(rows))
        self.assertEqual(accepted.status_code, 202)
        self.assertEqual(accepted.json()["total_rows"], 32)
        path = accepted.headers["Location"]
        initial = (await self.client.get(path)).json()
        self.assertEqual(initial["counts"], dict(queued=28, processing=0, completed=0, invalid=4, failed=0))
        extractor._request.assert_not_called()

        with patch("app.main.pipeline", LeadPipeline(extractor)):
            async with lifespan(app):
                direct, batch = await asyncio.gather(
                    self.submit("Synthetic concurrent direct request"), self.wait_for_batch(path),
                )
        self.assertEqual(direct.status_code, 201)
        self.assertEqual(batch["counts"], dict(queued=0, processing=0, completed=26, invalid=4, failed=2))
        self.assertEqual(batch["processed_rows"], 32)
        result_rows = batch["rows"]
        self.assertEqual([row["row_number"] for row in result_rows[:3]], [2, 4, 6])
        self.assertEqual(result_rows[0]["lead_id"], result_rows[1]["lead_id"])
        self.assertIn("source", result_rows[2]["error"])
        self.assertIn("raw_text", result_rows[3]["error"])
        self.assertIn("Expected 3 fields", result_rows[4]["error"])
        self.assertTrue(all(row["routing_status"] == "NEEDS_REVIEW" for row in result_rows[6:8]))
        self.assertTrue(all(row["error"] for row in result_rows[6:8]))
        self.assertEqual(result_rows[-1]["status"], "COMPLETED")
        self.assertEqual(extractor._request.await_count, 30)
        with self.engine.connect() as connection:
            record = connection.execute(select(intake_records).filter_by(id=UUID(result_rows[0]["lead_id"]))).one()
        self.assertIn(record.raw_text, {multiline, multiline.replace("\r\n", "\n")})

    async def test_restart_reclaims_expired_row_and_replays_saved_lead(self):
        raw = "Synthetic lead finished before worker crash"
        accepted = await self.upload(make_csv([("email", raw, ""), ("form", "Synthetic still queued row", "")]))
        path = accepted.json()["status_url"]
        row = await asyncio.to_thread(claim_row, self.engine)
        self.assertEqual(str(row.batch_id), accepted.json()["batch_id"])
        extractor = make_extractor()
        with patch("app.main.pipeline", LeadPipeline(extractor)):
            # The lead committed, but the worker disappeared before marking the CSV row complete.
            original = await self.submit(raw)
            self.assertEqual(original.status_code, 201)
            async with lifespan(app):
                async with asyncio.timeout(3):
                    while True:
                        current = (await self.client.get(path)).json()
                        if current["counts"]["completed"] == 1:
                            break
                        await asyncio.sleep(0.05)
            self.assertEqual(current["rows"][0]["status"], "PROCESSING")
            with self.engine.begin() as connection:
                connection.execute(csv_batch_rows.update().where(
                    csv_batch_rows.c.batch_id == row.batch_id, csv_batch_rows.c.row_number == row.row_number,
                ).values(available_at=datetime.now(UTC) - timedelta(seconds=1)))
            async with lifespan(app):
                finished = await self.wait_for_batch(path)
        self.assertEqual(finished["counts"]["completed"], 2)
        self.assertEqual(finished["rows"][0]["lead_id"], original.json()["lead_id"])
        self.assertEqual(extractor._request.await_count, 2)

    async def test_limits_and_unknown_batch_through_http(self):
        cases = [
            (b"wrong,header\n", 400),
            (b"source,raw_text\n" + b"email,row\n" * 101, 413),
            (b"x" * (MAX_CSV_BYTES + 1), 413),
            (b"x" * (MAX_REQUEST_BYTES + 1), 413),
        ]
        for content, status in cases:
            self.assertEqual((await self.upload(content)).status_code, status)
        self.assertEqual((await self.client.get(f"{BATCH_ENDPOINT}/{uuid4()}")).status_code, 404)

    async def test_rate_limit_is_shared_across_instances(self):
        limiter_a = GeminiRateLimiter(self.engine, timedelta(seconds=1), max_wait_seconds=0.01)
        limiter_b = GeminiRateLimiter(self.engine, timedelta(seconds=1), max_wait_seconds=0.01)
        await asyncio.sleep(0.05)
        results = await asyncio.gather(limiter_a.acquire(), limiter_b.acquire(), return_exceptions=True)
        self.assertEqual(sum(result is None for result in results), 1)
        self.assertEqual(sum(isinstance(result, ProviderBusy) for result in results), 1)

    async def test_provider_capacity_defers_direct_intake_without_losing_lead(self):
        limiter = GeminiRateLimiter(self.engine, timedelta(seconds=10), max_wait_seconds=0.01)
        await asyncio.sleep(0.05)
        await limiter.acquire()
        extractor = make_extractor(limiter)
        raw = "Synthetic direct request deferred for provider capacity"
        with patch("app.main.pipeline", LeadPipeline(extractor)):
            pending = await self.submit(raw)
            self.assertEqual(pending.status_code, 503)
            self.assertEqual(pending.json()["status"], "PENDING")
            extractor._request.assert_not_called()
            with self.engine.begin() as connection:
                connection.execute(provider_rate_limits.update().values(next_start_at=func.clock_timestamp()))
            finished = await self.submit(raw)
        self.assertEqual(finished.status_code, 201)
        self.assertEqual(finished.json()["lead_id"], pending.json()["lead_id"])
        extractor._request.assert_awaited_once_with(raw)
        with self.engine.begin() as connection:
            connection.execute(provider_rate_limits.update().values(next_start_at=func.clock_timestamp()))

    async def test_review_preserves_original_response_and_is_idempotent(self):
        raw = "Synthetic human review request"
        extractor = make_extractor()
        with patch("app.main.pipeline", LeadPipeline(extractor)):
            received = await self.submit(raw)
            original = received.json()
            self.assertEqual(original["status"], "NEEDS_REVIEW")
            path = f"/api/leads/{original['lead_id']}"
            edits = {key: value for key, value in original["extracted"].items() if key != "missing_fields"}
            invalid = await self.client.patch(f"{path}/extracted", json={**edits, "company_domain": "http://invalid.test/path"})
            self.assertEqual(invalid.status_code, 422)
            saved = await self.client.patch(f"{path}/extracted", json={**edits, "company_name": "Reviewed Co"})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.json()["extracted"]["company_name"], "Reviewed Co")
            self.assertNotIn("company_name", saved.json()["extracted"]["missing_fields"])
            approvals = await asyncio.gather(*[
                self.client.post(f"{path}/review", json={"action": "APPROVE"}) for _ in range(2)
            ])
            self.assertEqual([reply.status_code for reply in approvals], [200, 200])
            self.assertEqual(approvals[0].json(), approvals[1].json())
            approved = approvals[0].json()
            self.assertEqual(approved["status"], "APPROVED")
            events = [event for event in approved["trace"] if event["event_type"].startswith("REVIEW_")]
            self.assertEqual([event["event_type"] for event in events], ["REVIEW_EDITED", "REVIEW_APPROVED"])
            self.assertEqual(events[0]["details"]["original_extraction"], original["extracted"])
            self.assertTrue(events[0]["created_at"])
            rejected = await self.client.post(f"{path}/review", json={"action": "REJECT"})
            self.assertEqual(rejected.status_code, 409)
            readonly = await self.client.patch(f"{path}/extracted", json=edits)
            self.assertEqual(readonly.status_code, 409)
            duplicate = await self.submit(raw, "dm")
            self.assertEqual(duplicate.json(), original)

    async def test_filtered_export_escapes_formulas_and_ignores_list_pagination(self):
        raw = "=Synthetic spreadsheet input"
        extractor = make_extractor()
        with patch("app.main.pipeline", LeadPipeline(extractor)):
            original = (await self.submit(raw)).json()
            another = (await self.submit("Synthetic export pagination match")).json()
            await self.submit("Synthetic export exclusion")
        for body in (original, another):
            path = f"/api/leads/{body['lead_id']}/review"
            self.assertEqual((await self.client.post(path, json={"action": "REJECT"})).status_code, 200)
            self.assertEqual((await self.client.post(path, json={"action": "REJECT"})).status_code, 200)
        page = await self.client.get("/api/leads", params={"status": "REJECTED", "limit": 1})
        self.assertEqual(page.json()["total"], 2)
        self.assertEqual(len(page.json()["leads"]), 1)
        download = await self.client.get("/api/leads/export", params={"status": "REJECTED"})
        self.assertEqual(download.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(download.content.decode("utf-8-sig"))))
        self.assertEqual({row["lead_id"] for row in rows}, {original["lead_id"], another["lead_id"]})
        self.assertTrue(all(row["status"] == "REJECTED" for row in rows))
        self.assertIn("'" + raw, [row["raw_text"] for row in rows])

    async def test_webhook_delivery_and_review_deduplication(self):
        path = "/api/settings/webhook"
        self.assertEqual((await self.client.get(path)).json(), {"configured": False, "hostname": None})
        invalid = await self.client.patch(path, json={"destination": "https://127.0.0.1/private-fake-secret"})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn("private-fake-secret", invalid.text)
        destination = "https://receiver.example/fixture-token?key=synthetic"
        with patch("app.webhook_transport.public_addresses", return_value=["8.8.8.8"]):
            configured = await self.client.patch(path, json={"destination": destination})
        self.assertEqual(configured.status_code, 200)
        self.assertEqual((await self.client.get(path)).json(), {"configured": True, "hostname": "receiver.example"})
        self.assertNotIn("fixture-token", configured.text)

        qualifier = make_extractor()
        qualified_fields = ExtractedLead(
            contact_name=None, email="sales@sample.example", company_name=None, company_domain=None,
            intent="SALES", urgency="LOW", budget=None, summary="Qualified synthetic lead", confidence_score=0.9,
            missing_fields=["contact_name", "company_name", "company_domain", "budget"],
        )
        with patch("app.main.pipeline", LeadPipeline(qualifier)), patch.object(
            qualifier, "extract", new_callable=AsyncMock, return_value=ExtractionResult(qualified_fields, True),
        ), patch("app.enrichment.check_mx", new_callable=AsyncMock, return_value=(True, None)):
            qualified = await self.submit("Synthetic qualification, sales@sample.example")
            duplicate = await self.submit("Synthetic qualification, sales@sample.example", "dm")
        self.assertEqual(qualified.json(), duplicate.json())
        self.assertEqual(qualified.json()["status"], "AUTO_QUALIFIED")

        with patch("app.main.pipeline", LeadPipeline(make_extractor())):
            queued = (await self.submit("Synthetic approval webhook")).json()
            rejected = (await self.submit("Synthetic rejected webhook")).json()
        edits = {key: value for key, value in queued["extracted"].items() if key != "missing_fields"}
        updated = await self.client.patch(f"/api/leads/{queued['lead_id']}/extracted", json={
            **edits, "company_name": "Synthetic reviewed company",
        })
        self.assertEqual(updated.status_code, 200)
        review_path = f"/api/leads/{queued['lead_id']}/review"
        approvals = await asyncio.gather(*[
            self.client.post(review_path, json={"action": "APPROVE"}) for _ in range(2)
        ])
        self.assertEqual([reply.status_code for reply in approvals], [200, 200])
        rejection = await self.client.post(f"/api/leads/{rejected['lead_id']}/review", json={"action": "REJECT"})
        self.assertEqual(rejection.json()["webhook_deliveries"], [])
        paths = [f"/api/leads/{body['lead_id']}" for body in (qualified.json(), queued)]
        for lead_path in paths:
            detail = (await self.client.get(lead_path)).json()
            self.assertEqual(len(detail["webhook_deliveries"]), 1)
            self.assertEqual(detail["webhook_deliveries"][0]["status"], "QUEUED")
            self.assertNotIn("fixture-token", json.dumps(detail))

        async def receiver(_destination, payload, _delivery_id):
            return DeliveryOutcome(202) if payload["status"] == "AUTO_QUALIFIED" else DeliveryOutcome(503, "Receiver returned HTTP 503.")

        with patch("app.webhook_service.post_delivery", side_effect=receiver) as send:
            await asyncio.gather(*[asyncio.to_thread(process_delivery, self.engine) for _ in range(4)])
        self.assertEqual(send.await_count, 2)
        self.assertTrue(all(call.args[0] == destination for call in send.await_args_list))
        approved_payload = next(call.args[1] for call in send.await_args_list if call.args[1]["status"] == "APPROVED")
        self.assertEqual(approved_payload["extracted"]["company_name"], "Synthetic reviewed company")
        self.assertNotIn("raw_text", approved_payload)
        success = (await self.client.get(paths[0])).json()["webhook_deliveries"][0]
        failed_detail = (await self.client.get(paths[1])).json()
        failed = failed_detail["webhook_deliveries"][0]
        self.assertEqual((success["status"], success["http_status"]), ("DELIVERED", 202))
        self.assertEqual((failed["status"], failed["attempt_count"], failed["http_status"]), ("FAILED", 1, 503))
        self.assertTrue(failed["last_attempt_at"] and failed["finished_at"])

        retry_path = f"{paths[1]}/webhook/{failed['delivery_id']}/retry"
        requests = await asyncio.gather(*[
            self.client.post(retry_path, json={"attempt_count": 1}) for _ in range(2)
        ])
        self.assertTrue(all(reply.json()["status"] == "QUEUED" for reply in requests))
        with patch("app.webhook_service.post_delivery", return_value=DeliveryOutcome(200)) as send:
            await asyncio.gather(*[asyncio.to_thread(process_delivery, self.engine) for _ in range(3)])
        self.assertEqual(send.await_count, 1)
        self.assertEqual(str(send.await_args.args[2]), failed["delivery_id"])
        self.assertEqual(send.await_args.args[1], approved_payload)
        self.assertEqual((await self.client.post(retry_path, json={"attempt_count": 1})).json()["status"], "DELIVERED")
        detail = (await self.client.get(paths[1])).json()
        self.assertEqual(detail["webhook_deliveries"][0]["attempt_count"], 2)
        events = [event for event in detail["trace"] if event["event_type"].startswith("WEBHOOK_")]
        self.assertEqual([event["event_type"] for event in events], [
            "WEBHOOK_QUEUED", "WEBHOOK_ATTEMPT_STARTED", "WEBHOOK_FAILED", "WEBHOOK_RETRY_QUEUED",
            "WEBHOOK_ATTEMPT_STARTED", "WEBHOOK_DELIVERED",
        ])
        self.assertEqual(events[2]["details"]["http_status"], 503)
        self.assertEqual(events[-1]["details"]["http_status"], 200)
        self.assertEqual((await self.client.patch(path, json={"destination": None})).json()["configured"], False)

    async def test_webhook_without_setting_and_interrupted_attempt(self):
        with patch("app.main.pipeline", LeadPipeline(make_extractor())):
            for text, configured in (("Synthetic webhook missing", False), ("Synthetic interrupted webhook", True)):
                set_setting(self.engine, "https://receiver.example/test" if configured else None)
                lead_id = (await self.submit(text)).json()["lead_id"]
                approved = (await self.client.post(f"/api/leads/{lead_id}/review", json={"action": "APPROVE"})).json()
                record = approved["webhook_deliveries"][0]
                self.assertEqual(record["status"], "QUEUED" if configured else "NOT_CONFIGURED")
                self.assertEqual(record["attempt_count"], 0)
        with self.engine.begin() as connection:
            connection.execute(webhook_deliveries.update().where(webhook_deliveries.c.id == UUID(record["delivery_id"])).values(
                status="SENDING", attempt_count=1, last_attempt_at=func.now(), claim_token=uuid4(),
                claim_expires_at=func.now() - timedelta(seconds=1),
            ))
        with patch("app.webhook_service.post_delivery") as send:
            self.assertTrue(await asyncio.to_thread(process_delivery, self.engine))
            send.assert_not_called()
        detail = (await self.client.get(f"/api/leads/{lead_id}")).json()
        self.assertEqual(detail["webhook_deliveries"][0]["status"], "FAILED")
        self.assertIn("interrupted", detail["webhook_deliveries"][0]["error"])
        set_setting(self.engine, None)
