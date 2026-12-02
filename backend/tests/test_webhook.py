import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

from app.webhook_transport import MAX_RESPONSE_BYTES, DestinationError, DeliveryOutcome, post_delivery, resolve_destination


class WebhookTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocked_destinations_are_never_posted(self):
        for destination in (
            "http://receiver.example/", "https://127.0.0.1/", "https://office.internal/",
            "https://user@receiver.example/", "https://receiver.example:8443/", "https://receiver.example/#test",
        ):
            with self.subTest(destination=destination), patch("app.webhook_transport.public_addresses") as dns:
                with self.assertRaises(DestinationError):
                    await resolve_destination(destination)
                dns.assert_not_called()

        async def records(_host, kind):
            return [SimpleNamespace(address="8.8.8.8" if kind == "A" else "fd00::1")]

        with patch("app.enrichment._dns_records", side_effect=records), patch("app.webhook_transport.aiohttp.ClientSession") as session:
            outcome = await post_delivery("https://receiver.example/hook", {}, uuid4())
        self.assertIn("private or reserved", outcome.error)
        session.assert_not_called()

    async def test_delivery_success_redirect_http_failure_and_size_limit(self):
        delivery_id = uuid4()
        cases = [
            (204, asyncio.IncompleteReadError(b"", MAX_RESPONSE_BYTES + 1), DeliveryOutcome(204)),
            (307, b"", DeliveryOutcome(307, "Webhook redirects are blocked. Use the final destination URL.")),
            (503, b"", DeliveryOutcome(503, "Receiver returned HTTP 503.")),
            (200, b"x" * (MAX_RESPONSE_BYTES + 1), DeliveryOutcome(200, "Receiver response exceeded 32 KiB.")),
        ]
        for status, response_body, expected in cases:
            with self.subTest(status=status):
                session, client = MagicMock(), MagicMock()
                session.return_value.__aenter__.return_value = client
                read = AsyncMock(side_effect=response_body) if isinstance(response_body, Exception) else AsyncMock(return_value=response_body)
                client.post.return_value.__aenter__.return_value = SimpleNamespace(
                    status=status, content=SimpleNamespace(readexactly=read),
                )
                with patch("app.webhook_transport.public_addresses", return_value=["8.8.8.8"]), patch(
                    "app.webhook_transport.aiohttp.ClientSession", session,
                ), patch("app.webhook_transport.aiohttp.TCPConnector") as connector:
                    result = await post_delivery("https://receiver.example/test", {"lead_id": "synthetic"}, delivery_id)
                    resolver = connector.call_args.kwargs["resolver"]
                    self.assertEqual((await resolver.resolve("receiver.example", 443))[0]["host"], "8.8.8.8")
                self.assertEqual(result, expected)
                client.post.assert_called_once()
                self.assertFalse(client.post.call_args.kwargs["allow_redirects"])
                self.assertEqual(client.post.call_args.kwargs["headers"]["Idempotency-Key"], str(delivery_id))
                if 200 <= status < 300:
                    read.assert_awaited_once_with(MAX_RESPONSE_BYTES + 1)
                else:
                    read.assert_not_called()

    async def test_slow_body_times_out_and_keeps_status(self):
        session, client = MagicMock(), MagicMock()
        session.return_value.__aenter__.return_value = client
        client.post.return_value.__aenter__.return_value = SimpleNamespace(
            status=202, content=SimpleNamespace(readexactly=lambda _: asyncio.sleep(1)),
        )
        with patch("app.webhook_transport.public_addresses", return_value=["8.8.8.8"]), patch(
            "app.webhook_transport.aiohttp.ClientSession", session,
        ), patch("app.webhook_transport.aiohttp.TCPConnector"):
            outcome = await post_delivery("https://receiver.example/test", {}, uuid4(), timeout_seconds=0.01)
        self.assertEqual(outcome, DeliveryOutcome(202, "Webhook request timed out."))
