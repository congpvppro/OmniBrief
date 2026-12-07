"""Shared outbound HTTP safety (SSRF/redirect checks) and bounded transient backoff."""

from __future__ import annotations

import asyncio
import ipaddress
import random
import socket
from collections.abc import Awaitable, Callable, Sequence
from urllib.parse import urljoin, urlparse

import httpx

RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})

HostResolver = Callable[[str], Awaitable[Sequence[str]]]

_BLOCKED_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "metadata.google.internal"})
_BLOCKED_SUFFIXES = (".local", ".internal", ".localhost")
_BLOCKED_IPV4_NETWORKS = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("100.64.0.0/10"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.0.0.0/24"),
    ipaddress.IPv4Network("192.168.0.0/16"),
    ipaddress.IPv4Network("198.18.0.0/15"),
    ipaddress.IPv4Network("224.0.0.0/4"),
    ipaddress.IPv4Network("240.0.0.0/4"),
)
_BLOCKED_IPV6_NETWORKS = (
    ipaddress.IPv6Network("::/128"),
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("fc00::/7"),
    ipaddress.IPv6Network("fe80::/10"),
    ipaddress.IPv6Network("ff00::/8"),
)


class UnsafeOutboundUrlError(ValueError):
    """Raised when an outbound URL violates scheme, host, or network safety policies."""


async def default_host_resolver(hostname: str) -> list[str]:
    """Resolve DNS addresses via the active event loop without blocking."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    return list({str(item[4][0]) for item in infos if item[4]})


def is_public_ip_address(raw_ip: str) -> bool:
    """Return True only when an IP literal is globally routable (not loopback/private/metadata)."""
    try:
        addr = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return not any(addr in net for net in _BLOCKED_IPV4_NETWORKS)
    if addr.ipv4_mapped is not None:
        return not any(addr.ipv4_mapped in net for net in _BLOCKED_IPV4_NETWORKS)
    return not any(addr in net for net in _BLOCKED_IPV6_NETWORKS)


async def validate_outbound_url(
    raw_url: str,
    *,
    host_resolver: HostResolver | None = None,
) -> str:
    """Ensure URL targets an external HTTP(S) host resolving strictly to public IPs."""
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise UnsafeOutboundUrlError("Outbound URL must use http or https with a valid host.")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeOutboundUrlError("Outbound URL must not embed user credentials.")

    hostname = parsed.hostname.lower().rstrip(".")
    if hostname in _BLOCKED_HOSTNAMES or hostname.endswith(_BLOCKED_SUFFIXES):
        raise UnsafeOutboundUrlError("Outbound URL targets a forbidden internal hostname.")

    if _is_ip_literal(hostname):
        if not is_public_ip_address(hostname):
            raise UnsafeOutboundUrlError("Outbound URL targets a non-public IP literal.")
    elif (legacy_ipv4 := _parse_legacy_ipv4_literal(hostname)) is not None:
        if not is_public_ip_address(legacy_ipv4):
            raise UnsafeOutboundUrlError("Outbound URL targets a non-public IP literal.")
    else:
        resolver = host_resolver if host_resolver is not None else default_host_resolver
        try:
            resolved_ips = await resolver(hostname)
        except OSError as exc:
            raise UnsafeOutboundUrlError("Outbound hostname could not be resolved safely.") from exc
        if not resolved_ips or not all(is_public_ip_address(ip) for ip in resolved_ips):
            raise UnsafeOutboundUrlError("Outbound URL resolves to a non-public IP address.")

    return raw_url


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _parse_legacy_ipv4_literal(host: str) -> str | None:
    """Decode shorthand/decimal/hex/octal IPv4 hostnames (e.g. `127.1`, `2130706433`)."""
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return socket.inet_ntoa(packed)


async def safe_http_request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    timeout_seconds: float,
    headers: dict[str, str],
    json_body: object | None = None,
    host_resolver: HostResolver | None = None,
    max_redirects: int = 5,
) -> httpx.Response:
    """Perform SSRF-validated HTTP request checking initial target and every redirect hop."""
    current_url = await validate_outbound_url(url, host_resolver=host_resolver)
    upper_method = method.upper()
    for _ in range(max_redirects + 1):
        if upper_method == "GET" and json_body is None:
            response = await client.get(
                current_url,
                timeout=timeout_seconds,
                follow_redirects=False,
                headers=headers,
            )
        else:
            response = await client.request(
                upper_method,
                current_url,
                timeout=timeout_seconds,
                follow_redirects=False,
                headers=headers,
                json=json_body,
            )
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                return response
            next_url = urljoin(current_url, location)
            current_url = await validate_outbound_url(next_url, host_resolver=host_resolver)
            continue
        return response
    raise UnsafeOutboundUrlError("Too many HTTP redirects on outbound request.")


async def safe_http_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout_seconds: float,
    headers: dict[str, str],
    host_resolver: HostResolver | None = None,
    max_redirects: int = 5,
) -> httpx.Response:
    """Perform HTTP GET while validating the initial target and every redirect hop against SSRF."""
    return await safe_http_request(
        client,
        "GET",
        url,
        timeout_seconds=timeout_seconds,
        headers=headers,
        host_resolver=host_resolver,
        max_redirects=max_redirects,
    )


async def sleep_backoff(attempt: int, retry_after: str | None) -> None:
    """Sleep with bounded exponential backoff + jitter, honoring numeric Retry-After."""
    if retry_after is not None:
        try:
            delay = min(float(retry_after), 5.0)
            if delay > 0:
                await asyncio.sleep(delay)
                return
        except ValueError:
            pass
    base = 0.25 * (2**attempt)
    await asyncio.sleep(base + random.uniform(0.0, 0.15))
