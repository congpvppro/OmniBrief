"""Owner authentication service, signed session cookies, rate limiting, and dev auto-login."""

from __future__ import annotations

import hmac
import ipaddress
import time
from collections import deque
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID

import jwt
from fastapi import Request

from app.core.actor import ActorContext
from app.core.config import Settings
from app.core.errors import (
    AuthenticationRequiredError,
    InvalidCredentialsError,
    RateLimitExceededError,
)

_JWT_ISSUER = "omnibrief"
_JWT_AUDIENCE = "omnibrief-web"
_JWT_ALGORITHM = "HS256"
_LOCAL_CLIENT_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_LOCAL_SERVER_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]", "testserver"})


class LoginRateLimiter:
    """In-memory sliding-window limiter protecting Owner login against brute-force attempts."""

    def __init__(self, *, max_attempts: int = 10, window_seconds: float = 60.0) -> None:
        self._max_attempts = max_attempts
        self._window_seconds = window_seconds
        self._failures: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        bucket = self._failures.setdefault(key, deque())
        cutoff = now - self._window_seconds
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        return bucket

    def check(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._prune(key, now)
        if len(bucket) >= self._max_attempts:
            raise RateLimitExceededError(
                "Too many failed sign-in attempts. Wait before trying again."
            )

    def record_failure(self, key: str) -> None:
        now = time.monotonic()
        bucket = self._prune(key, now)
        bucket.append(now)

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


class SessionTokenCodec:
    """Signs and verifies compact HS256 session tokens stored in HttpOnly cookies."""

    def __init__(self, *, secret_key: str, ttl_seconds: int) -> None:
        self._secret_key = secret_key
        self._ttl_seconds = ttl_seconds

    def encode(self, actor: ActorContext) -> str:
        now = datetime.now(UTC)
        payload = {
            "sub": str(actor.user_id),
            "email": actor.email,
            "iss": _JWT_ISSUER,
            "aud": _JWT_AUDIENCE,
            "iat": now,
            "exp": now + timedelta(seconds=self._ttl_seconds),
        }
        return jwt.encode(payload, self._secret_key, algorithm=_JWT_ALGORITHM)

    def decode(self, token: str) -> tuple[UUID, str]:
        try:
            payload = jwt.decode(
                token,
                self._secret_key,
                algorithms=[_JWT_ALGORITHM],
                issuer=_JWT_ISSUER,
                audience=_JWT_AUDIENCE,
                options={"require": ["sub", "email", "exp", "iat", "iss", "aud"]},
            )
            sub_raw = payload.get("sub")
            email_raw = payload.get("email")
            if not isinstance(sub_raw, str) or not isinstance(email_raw, str):
                raise AuthenticationRequiredError("Session token claims are invalid.")
            return UUID(sub_raw), email_raw
        except (jwt.PyJWTError, ValueError) as exc:
            raise AuthenticationRequiredError(
                "Session token is missing, invalid, or expired."
            ) from exc


class OwnerAuthService:
    """Single-owner authentication boundary backing ActorContext resolution."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._normalized_owner_email = settings.owner_email.strip().lower()
        self._codec = SessionTokenCodec(
            secret_key=settings.secret_key.get_secret_value(),
            ttl_seconds=settings.session_ttl_seconds,
        )
        self._rate_limiter = LoginRateLimiter()

    def authenticate(
        self,
        *,
        email: str,
        password: str,
        client_key: str = "unknown",
    ) -> tuple[ActorContext, str]:
        """Verify owner credentials with rate limiting and constant-time digest checks."""
        self._rate_limiter.check(client_key)

        email_ok = hmac.compare_digest(
            email.strip().lower().encode("utf-8"),
            self._normalized_owner_email.encode("utf-8"),
        )
        password_ok = hmac.compare_digest(
            password.encode("utf-8"),
            self._settings.owner_password.get_secret_value().encode("utf-8"),
        )
        if not (email_ok and password_ok):
            self._rate_limiter.record_failure(client_key)
            raise InvalidCredentialsError("Invalid owner email or password.")

        self._rate_limiter.reset(client_key)
        actor = ActorContext(
            user_id=self._settings.owner_id,
            email=self._normalized_owner_email,
            auth_mode="cookie",
        )
        return actor, self._codec.encode(actor)

    def verify_token(self, token: str) -> ActorContext:
        """Validate signed cookie token and bind it strictly to the configured Owner."""
        user_id, email = self._codec.decode(token)
        if user_id != self._settings.owner_id:
            raise AuthenticationRequiredError("Session does not belong to workspace owner.")
        return ActorContext(
            user_id=user_id,
            email=email,
            auth_mode="cookie",
        )

    def resolve_dev_auto_login(self, request: Request) -> ActorContext | None:
        """Return Owner ActorContext only for local direct/Docker requests in non-prod dev mode."""
        if self._settings.env == "production" or not self._settings.dev_auto_login:
            return None

        if "forwarded" in request.headers:
            return None

        host_header = request.headers.get("host", "").strip().lower()
        if not _is_local_host_header(host_header):
            return None

        client_host = request.client.host if request.client is not None else ""
        if not _is_local_or_private_host(client_host):
            return None

        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for is not None:
            hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
            if not hops or not all(_is_local_or_private_host(hop) for hop in hops):
                return None

        return ActorContext(
            user_id=self._settings.owner_id,
            email=self._normalized_owner_email,
            auth_mode="dev_auto_login",
        )


def _is_local_or_private_host(host: str) -> bool:
    if host in _LOCAL_CLIENT_HOSTS:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in _IPV4_DOCKER_LOCAL_NETWORKS)
    return addr in _IPV6_ULA_NETWORK


_IPV4_DOCKER_LOCAL_NETWORKS = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)
_IPV6_ULA_NETWORK = ipaddress.IPv6Network("fc00::/7")


def _is_local_host_header(host_header: str) -> bool:
    if not host_header:
        return False
    if host_header.startswith("[::1]"):
        return True
    hostname = host_header.split(":", 1)[0]
    return hostname in _LOCAL_SERVER_HOSTS


async def get_verified_actor(request: Request) -> ActorContext:
    """FastAPI dependency resolving a verified ActorContext or raising 401 RFC 9457."""
    settings = cast(Settings, request.app.state.container.settings)
    auth_service = cast(OwnerAuthService, request.app.state.container.owner_auth)

    session_token = request.cookies.get(settings.session_cookie_name)
    if session_token is not None:
        if not session_token:
            raise AuthenticationRequiredError("Session cookie is empty.")
        return auth_service.verify_token(session_token)

    dev_actor = auth_service.resolve_dev_auto_login(request)
    if dev_actor is not None:
        return dev_actor

    raise AuthenticationRequiredError("Authentication is required to access this resource.")
