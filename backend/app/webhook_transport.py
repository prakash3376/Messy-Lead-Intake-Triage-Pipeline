import asyncio
from dataclasses import dataclass
from uuid import UUID

import aiohttp
from yarl import URL

from .enrichment import PinnedResolver, WebsiteError, public_addresses, validate_website_url

WEBHOOK_TIMEOUT = 5
MAX_RESPONSE_BYTES = 32 * 1024


class DestinationError(ValueError):
    pass


@dataclass(frozen=True)
class DeliveryOutcome:
    http_status: int | None = None
    error: str | None = None


async def resolve_destination(value: str) -> tuple[URL, str, list[str]]:
    try:
        url = URL(value)
        if url.scheme != "https" or "#" in value or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError
        host = validate_website_url(url)
    except (ValueError, WebsiteError):
        raise DestinationError("Use a public HTTPS URL on port 443 without credentials or a fragment.") from None
    try:
        return url, host, await public_addresses(host)
    except WebsiteError as error:
        if str(error) == "website_nonpublic_address":
            raise DestinationError("The destination resolves to a private or reserved address.") from None
        raise DestinationError("The destination could not be verified in DNS.") from None


async def post_delivery(
    destination: str, payload: dict, delivery_id: UUID, timeout_seconds: float = WEBHOOK_TIMEOUT,
) -> DeliveryOutcome:
    status = None
    try:
        async with asyncio.timeout(timeout_seconds):
            url, host, addresses = await resolve_destination(destination)
            connector = aiohttp.TCPConnector(resolver=PinnedResolver(host, addresses), use_dns_cache=False)
            async with aiohttp.ClientSession(
                connector=connector, trust_env=False, auto_decompress=False, cookie_jar=aiohttp.DummyCookieJar(),
                read_bufsize=MAX_RESPONSE_BYTES, max_field_size=4096, max_line_size=4096,
            ) as session:
                async with session.post(
                    url, json=payload, allow_redirects=False, headers={
                        "Idempotency-Key": str(delivery_id), "X-Delivery-ID": str(delivery_id), "Accept-Encoding": "identity",
                    },
                ) as response:
                    status = response.status
                    if 300 <= status < 400:
                        return DeliveryOutcome(status, "Webhook redirects are blocked. Use the final destination URL.")
                    if not 200 <= status < 300:
                        return DeliveryOutcome(status, f"Receiver returned HTTP {status}.")
                    try:
                        await response.content.readexactly(MAX_RESPONSE_BYTES + 1)
                    except asyncio.IncompleteReadError:
                        return DeliveryOutcome(status)
                    return DeliveryOutcome(status, "Receiver response exceeded 32 KiB.")
    except TimeoutError:
        return DeliveryOutcome(status, "Webhook request timed out.")
    except DestinationError as error:
        return DeliveryOutcome(status, str(error))
    except (aiohttp.ClientError, OSError):
        return DeliveryOutcome(status, "Could not read a complete response from the receiver.")
