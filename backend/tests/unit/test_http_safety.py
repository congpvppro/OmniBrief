"""Unit tests for outbound SSRF protection (`validate_outbound_url` and `safe_http_get`)."""

from __future__ import annotations

import httpx
import pytest

from app.infrastructure.http_safety import (
    UnsafeOutboundUrlError,
    safe_http_get,
    safe_http_request,
    validate_outbound_url,
)


async def _public_dns(_hostname: str) -> list[str]:
    return ["93.184.216.34"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "unsafe_url",
    [
        "file:///etc/passwd",
        "ftp://example.com/feed.xml",
        "javascript:alert(1)",
        "not-a-url",
        "http://localhost/feed.xml",
        "http://LOCALHOST./feed.xml",
        "http://localhost.localdomain/feed.xml",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://service.internal/rss.xml",
        "http://printer.local/rss.xml",
        "http://127.0.0.1/feed.xml",
        "http://127.0.0.1:8080/feed.xml",
        "http://127.1/feed.xml",
        "http://2130706433/feed.xml",
        "http://0x7f000001/feed.xml",
        "http://0.0.0.0/feed.xml",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/feed.xml",
        "http://172.16.0.1/feed.xml",
        "http://192.168.1.1/feed.xml",
        "http://[::1]/feed.xml",
        "http://[::]/feed.xml",
        "http://[fc00::1]/feed.xml",
        "http://[fd12:3456:789a::1]/feed.xml",
        "http://[fe80::1]/feed.xml",
        "http://[::ffff:127.0.0.1]/feed.xml",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "https://user:pass@example.com/feed.xml",
    ],
)
async def test_validate_outbound_url_rejects_unsafe_schemes_hosts_and_ips(
    unsafe_url: str,
) -> None:
    with pytest.raises(UnsafeOutboundUrlError):
        await validate_outbound_url(unsafe_url, host_resolver=_public_dns)


@pytest.mark.asyncio
async def test_validate_outbound_url_rejects_hostname_resolving_to_private_ip() -> None:
    async def _private_dns(_hostname: str) -> list[str]:
        return ["93.184.216.34", "10.0.0.5"]

    with pytest.raises(UnsafeOutboundUrlError):
        await validate_outbound_url(
            "https://dual-dns.example.com/rss.xml", host_resolver=_private_dns
        )


@pytest.mark.asyncio
async def test_validate_outbound_url_accepts_public_https_url() -> None:
    url = "https://simonwillison.net/atom/everything/"
    result = await validate_outbound_url(url, host_resolver=_public_dns)
    assert result == url


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://127.0.0.1:8080/internal",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/secret",
        "http://[::1]/secret",
        "file:///etc/passwd",
    ],
)
async def test_safe_http_get_rejects_ssrf_redirect_targets(redirect_target: str) -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://public.example.com/feed.xml":
            return httpx.Response(302, headers={"Location": redirect_target})
        raise AssertionError(f"Unsafe redirect target should never be requested: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(UnsafeOutboundUrlError):
            await safe_http_get(
                client,
                "https://public.example.com/feed.xml",
                timeout_seconds=5.0,
                headers={"User-Agent": "OmniBrief-Test"},
                host_resolver=_public_dns,
            )


@pytest.mark.asyncio
async def test_safe_http_get_follows_safe_public_redirect() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://public.example.com/old-rss":
            return httpx.Response(301, headers={"Location": "https://cdn.example.com/feed.xml"})
        if str(request.url) == "https://cdn.example.com/feed.xml":
            return httpx.Response(200, text="<rss/>")
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        resp = await safe_http_get(
            client,
            "https://public.example.com/old-rss",
            timeout_seconds=5.0,
            headers={"User-Agent": "OmniBrief-Test"},
            host_resolver=_public_dns,
        )
    assert resp.status_code == 200
    assert resp.text == "<rss/>"


@pytest.mark.asyncio
async def test_safe_http_request_post_rejects_ssrf_redirect() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://public.example.com/api":
            return httpx.Response(307, headers={"Location": "http://127.0.0.1:8080/internal"})
        raise AssertionError(f"Unsafe redirect target should never be requested: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        with pytest.raises(UnsafeOutboundUrlError):
            await safe_http_request(
                client,
                "POST",
                "https://public.example.com/api",
                timeout_seconds=5.0,
                headers={"User-Agent": "OmniBrief-Test"},
                json_body={"query": "ai"},
                host_resolver=_public_dns,
            )
