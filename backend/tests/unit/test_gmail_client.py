"""Unit tests for the read-only Gmail REST adapter, quota pacing, and bounded retries."""

from __future__ import annotations

import httpx
import pytest

from app.modules.email.errors import (
    GmailApiError,
    GmailHistoryExpiredError,
    GmailUnauthorizedError,
)
from app.modules.email.gmail_client import HttpGmailClient


class _FakeClockAndSleeper:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleeper(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.mark.asyncio
async def test_http_gmail_client_five_readonly_methods_and_sent_threads() -> None:
    recorded_requests: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        recorded_requests.append((request.method, str(request.url)))
        assert request.headers["Authorization"] == "Bearer access-123"
        path = request.url.path
        if path.endswith("/users/me/profile"):
            return httpx.Response(
                200,
                json={"emailAddress": "owner@gmail.com", "historyId": "9001"},
            )
        if path.endswith("/users/me/messages"):
            assert request.url.params["q"] == "in:inbox"
            return httpx.Response(
                200,
                json={"messages": [{"id": "m1"}, {"id": "m2"}], "nextPageToken": "p2"},
            )
        if path.endswith("/users/me/messages/m1"):
            assert request.url.params["format"] == "full"
            return httpx.Response(200, json={"id": "m1", "threadId": "t1"})
        if path.endswith("/users/me/threads"):
            assert request.url.params["q"] == "in:sent"
            return httpx.Response(200, json={"threads": [{"id": "t1"}, {"id": "t99"}]})
        if path.endswith("/users/me/history"):
            assert request.url.params["startHistoryId"] == "9000"
            assert request.url.params["historyTypes"] == "messageAdded"
            assert request.url.params["labelId"] == "INBOX"
            return httpx.Response(
                200,
                json={
                    "historyId": "9005",
                    "history": [
                        {
                            "messagesAdded": [
                                {"message": {"id": "m3", "labelIds": ["INBOX"]}},
                                {"message": {"id": "m4", "labelIds": ["SENT"]}},
                            ]
                        }
                    ],
                },
            )
        raise AssertionError(f"Unexpected Gmail endpoint called: {request.method} {request.url}")

    timer = _FakeClockAndSleeper()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = HttpGmailClient(
            http_client=http_client,
            rate_per_min=120,
            sleeper=timer.sleeper,
            clock=timer.clock,
        )
        profile = await client.get_profile(access_token="access-123")
        assert profile.email_address == "owner@gmail.com"
        assert profile.history_id == "9001"

        page = await client.list_messages(
            access_token="access-123",
            query="in:inbox",
            max_results=20,
        )
        assert page.message_ids == ("m1", "m2")
        assert page.next_page_token == "p2"

        msg = await client.get_message(access_token="access-123", message_id="m1")
        assert msg["id"] == "m1"

        sent = await client.list_sent_thread_ids(access_token="access-123", thread_ids=["t1"])
        assert "t1" in sent

        hist = await client.list_history(access_token="access-123", start_history_id="9000")
        assert hist.added_message_ids == ("m3",)
        assert hist.latest_history_id == "9005"

    # Rate=120/min => 0.5s pacing interval between consecutive calls (4 intervals for 5 requests).
    assert len(timer.sleeps) == 4
    assert all(pytest.approx(0.5) == s for s in timer.sleeps)
    assert all(method == "GET" for method, _ in recorded_requests)


@pytest.mark.asyncio
async def test_http_gmail_client_halves_pace_on_429_and_403_quota_and_retries_5xx() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "1"})
        if attempts == 2:
            return httpx.Response(
                403,
                json={"error": {"errors": [{"reason": "userRateLimitExceeded"}]}},
            )
        if attempts == 3:
            return httpx.Response(503, json={"error": {"message": "Backend Error"}})
        return httpx.Response(200, json={"emailAddress": "owner@gmail.com", "historyId": "10"})

    timer = _FakeClockAndSleeper()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = HttpGmailClient(
            http_client=http_client,
            rate_per_min=100,
            max_retries=3,
            base_backoff_seconds=0.5,
            max_backoff_seconds=4.0,
            sleeper=timer.sleeper,
            clock=timer.clock,
        )
        profile = await client.get_profile(access_token="access-123")
        assert profile.history_id == "10"
        # Halved twice (100 -> 50 -> 25) upon 429 and 403 quota throttling.
        assert client.effective_rate_per_min == 25

        # Resetting pacing for a new run restores the configured base rate.
        client.reset_pacing()
        assert client.effective_rate_per_min == 100

    assert attempts == 4
    assert len(timer.sleeps) >= 3


@pytest.mark.asyncio
async def test_http_gmail_client_raises_on_expired_history_404_401_and_exhausted_5xx() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/users/me/history"):
            return httpx.Response(404, json={"error": {"message": "Start history id too old"}})
        if path.endswith("/users/me/profile"):
            return httpx.Response(401, json={"error": {"message": "Invalid Credentials"}})
        return httpx.Response(502, json={"error": {"message": "Bad Gateway"}})

    timer = _FakeClockAndSleeper()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = HttpGmailClient(
            http_client=http_client,
            rate_per_min=100,
            max_retries=2,
            base_backoff_seconds=0.25,
            sleeper=timer.sleeper,
            clock=timer.clock,
        )
        with pytest.raises(GmailHistoryExpiredError):
            await client.list_history(access_token="tok", start_history_id="1")

        with pytest.raises(GmailUnauthorizedError):
            await client.get_profile(access_token="tok")

        with pytest.raises(GmailApiError):
            await client.get_message(access_token="tok", message_id="m1")
