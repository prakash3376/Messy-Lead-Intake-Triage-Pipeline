import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass
from html.parser import HTMLParser

import aiohttp
import dns.asyncresolver
import dns.exception
import dns.resolver
from aiohttp.abc import AbstractResolver, ResolveResult
from yarl import URL

from .intake_models import EnrichmentResult, ExtractedLead

DNS_TIMEOUT = 2
WEBSITE_TIMEOUT = 5
MAX_REDIRECTS = 3
MAX_WEBSITE_BYTES = 128 * 1024
FREE_EMAIL_DOMAINS = frozenset({
    "aol.com", "gmail.com", "googlemail.com", "gmx.com", "gmx.de", "hotmail.com", "icloud.com",
    "live.com", "mail.com", "me.com", "msn.com", "outlook.com", "pm.me", "proton.me", "protonmail.com",
    "yahoo.com", "yahoo.co.in", "yahoo.co.uk", "ymail.com", "zoho.com",
})
DOMAIN_PATTERN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
INTERNAL_SUFFIXES = (".internal", ".local", ".localhost", ".home.arpa", ".onion")
SPECIAL_IPV6 = tuple(map(ipaddress.ip_network, ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16", "2001::/32")))


def normalize_domain(value: str) -> str:
    try:
        domain = value.strip().removesuffix(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError("invalid_domain") from None
    if len(domain) > 253 or not DOMAIN_PATTERN.fullmatch(domain) or domain.endswith(INTERNAL_SUFFIXES):
        raise ValueError("invalid_domain")
    return domain


def email_domain(email: str | None) -> str | None:
    if email is None or len(email) > 254:
        return None
    local, _, domain = email.rpartition("@")
    if not re.fullmatch(r"[a-zA-Z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}", local) or not all(local.split(".")):
        return None
    try:
        return normalize_domain(domain)
    except ValueError:
        return None


def is_free_email_domain(domain: str) -> bool:
    return any(domain == provider or domain.endswith(f".{provider}") for provider in FREE_EMAIL_DOMAINS)


async def _dns_records(domain: str, record_type: str):
    try:
        return await dns.asyncresolver.resolve(domain, record_type, search=False, lifetime=DNS_TIMEOUT)
    except dns.resolver.NoAnswer:
        return ()


async def check_mx(domain: str) -> tuple[bool, str | None]:
    try:
        records = await _dns_records(domain, "MX")
        if any(record.exchange.to_text() != "." for record in records):
            return True, None
        return False, "email_mx_missing"
    except dns.exception.Timeout:
        return False, "email_dns_timeout"
    except (dns.exception.DNSException, OSError):
        return False, "email_dns_failed"


class WebsiteError(Exception):
    pass


async def public_addresses(host: str) -> list[str]:
    records = await asyncio.gather(_dns_records(host, "A"), _dns_records(host, "AAAA"), return_exceptions=True)
    addresses = []
    for answer in records:
        if isinstance(answer, dns.exception.Timeout):
            raise WebsiteError("website_dns_timeout")
        if isinstance(answer, (dns.exception.DNSException, OSError)):
            raise WebsiteError("website_dns_failed")
        if isinstance(answer, BaseException):
            raise answer
        for record in answer:
            address = ipaddress.ip_address(record.address)
            if (
                not address.is_global or address.is_multicast or address.is_reserved
                or (address.version == 6 and (address.ipv4_mapped or any(address in net for net in SPECIAL_IPV6)))
            ):
                raise WebsiteError("website_nonpublic_address")
            addresses.append(str(address))
    if not addresses:
        raise WebsiteError("website_dns_no_address")
    return addresses


class PinnedResolver(AbstractResolver):
    def __init__(self, hostname: str, addresses: list[str]):
        self.hostname = hostname
        self.addresses = addresses

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[ResolveResult]:
        if host != self.hostname:
            raise OSError("Website hostname changed after validation")
        return [
            ResolveResult(
                hostname=host, host=address, port=port,
                family=socket.AF_INET6 if ":" in address else socket.AF_INET,
                proto=0, flags=socket.AI_NUMERICHOST,
            )
            for address in self.addresses
        ]

    async def close(self) -> None:
        pass


class TitleParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.finished = False
        self.chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "title" and not self.finished:
            self.in_title = True

    def handle_endtag(self, tag):
        if tag == "title" and self.in_title:
            self.in_title = False
            self.finished = True

    def handle_data(self, data):
        if self.in_title:
            self.chunks.append(data)

    def title(self) -> str | None:
        text = "".join(self.chunks)
        return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:300] or None


@dataclass(frozen=True)
class WebsiteResult:
    status: int | None = None
    title: str | None = None
    error: str | None = None


def validate_website_url(url: URL) -> str:
    try:
        if url.scheme not in {"https", "http"} or url.raw_user is not None or url.raw_password is not None:
            raise ValueError
        if url.port != {"https": 443, "http": 80}[url.scheme]:
            raise ValueError
        host = normalize_domain(url.raw_host or "")
        if host != url.raw_host:
            raise ValueError
        return host
    except ValueError:
        raise WebsiteError("website_unsafe_destination") from None


async def check_website(domain: str, timeout_seconds: float = WEBSITE_TIMEOUT) -> WebsiteResult:
    status = None
    try:
        url = URL.build(scheme="https", host=normalize_domain(domain))
    except ValueError:
        return WebsiteResult(error="website_invalid_domain")
    try:
        async with asyncio.timeout(timeout_seconds):
            for hop in range(MAX_REDIRECTS + 1):
                host = validate_website_url(url)
                if is_free_email_domain(host):
                    return WebsiteResult(status, error="website_free_email_provider")
                addresses = await public_addresses(host)
                connector = aiohttp.TCPConnector(resolver=PinnedResolver(host, addresses), use_dns_cache=False)
                try:
                    async with aiohttp.ClientSession(
                        connector=connector, trust_env=False, auto_decompress=False,
                        cookie_jar=aiohttp.DummyCookieJar(),
                        headers={"Accept-Encoding": "identity"},
                    ) as session:
                        async with session.get(url, allow_redirects=False) as response:
                            status = response.status
                            if status in {301, 302, 303, 307, 308} and response.headers.get("Location"):
                                if hop == MAX_REDIRECTS:
                                    return WebsiteResult(status, error="website_redirect_limit")
                                try:
                                    url = url.join(URL(response.headers["Location"]))
                                except ValueError:
                                    raise WebsiteError("website_unsafe_destination") from None
                                continue
                            return await read_website(response)
                except aiohttp.ClientSSLError:
                    return WebsiteResult(status, error="website_tls_error")
                except aiohttp.ClientConnectorError:
                    if hop == 0 and status is None:
                        url = url.with_scheme("http")
                        continue
                    raise
    except TimeoutError:
        return WebsiteResult(status, error="website_timeout")
    except WebsiteError as error:
        return WebsiteResult(status, error=str(error))
    except (aiohttp.ClientError, OSError):
        return WebsiteResult(status, error="website_http_failed")
    raise AssertionError("Website request exhausted without a result")


async def read_website(response: aiohttp.ClientResponse) -> WebsiteResult:
    status = response.status
    if not 200 <= status < 300:
        return WebsiteResult(status, error=f"website_http_{status}")
    if response.content_type not in {"text/html", "application/xhtml+xml"}:
        return WebsiteResult(status)
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        return WebsiteResult(status, error="website_title_content_encoding")

    parser = TitleParser()
    try:
        data = await response.content.readexactly(MAX_WEBSITE_BYTES + 1)
        error = "website_body_limit"
    except asyncio.IncompleteReadError as incomplete:
        data = incomplete.partial
        error = None
    try:
        html = data[:MAX_WEBSITE_BYTES].decode(response.charset or "utf-8", errors="replace")
    except (LookupError, UnicodeError):
        html = data[:MAX_WEBSITE_BYTES].decode("utf-8", errors="replace")
    try:
        parser.feed(html)
    except AssertionError:
        return WebsiteResult(status, error="website_title_parse_failed")
    return WebsiteResult(status, parser.title(), error)


async def enrich_lead(lead: ExtractedLead) -> EnrichmentResult:
    domain = email_domain(lead.email)

    async def email_check():
        if domain:
            return await check_mx(domain)
        return False, "email_invalid" if lead.email else None

    async def website_check():
        if lead.company_domain:
            return await check_website(lead.company_domain)
        return WebsiteResult()

    (domain_valid, email_error), website = await asyncio.gather(email_check(), website_check())
    return EnrichmentResult(
        domain_valid=domain_valid,
        is_free_email=domain is not None and is_free_email_domain(domain),
        website_live=website.status is not None and 200 <= website.status < 300,
        website_status_code=website.status,
        website_title=website.title,
        enrichment_errors=[error for error in (email_error, website.error) if error],
    )
