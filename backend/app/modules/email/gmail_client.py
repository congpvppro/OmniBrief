"""Strictly read-only Gmail REST adapter using only the 5 permitted `gmail.readonly` methods."""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from time import monotonic

import httpx

from app.modules.email.errors import (
    GmailApiError,
    GmailHistoryExpiredError,
    GmailUnauthorizedError,
)
from app.modules.email.ports import (
    GmailHistoryPage,
    GmailMessageListPage,
    GmailProfile,
)

_MAX_SENT_THREAD_PAGES = 50
_QUOTA_ERROR_REASONS = frozenset(
    {
        "ratelimitexceeded",
        "userratelimitexceeded",
        "quotaexceeded",
        "dailylimitexceeded",
    }
)


def _is_quota_403(response: httpx.Response) -> bool:
    if response.status_code != 403:
        return False
    try:
        payload = response.json()
    except ValueError:
        return False
    if not isinstance(payload, Mapping):
        return False
    error_obj = payload.get("error")
    if not isinstance(error_obj, Mapping):
        return False
    errors = error_obj.get("errors")
    if isinstance(errors, Sequence) and not isinstance(errors, (str, bytes)):
        for item in errors:
            if isinstance(item, Mapping):
                reason = str(item.get("reason") or "").strip().lower()
                if reason in _QUOTA_ERROR_REASONS:
                    return True
    status_text = str(error_obj.get("status") or "").strip().lower()
    return status_text == "resource_exhausted"


def _parse_retry_after(response: httpx.Response, *, max_backoff: float) -> float | None:
    raw = response.headers.get("Retry-After")
    if not raw:
        return None
    try:
        parsed = float(raw.strip())
    except ValueError:
        return None
    if parsed <= 0:
        return None
    return min(parsed, max_backoff)


class HttpGmailClient:
    """Async `httpx` client implementing the 5 read-only Gmail REST methods with quota pacing."""

    def __init__(
        self,
        *,
        http_client: httpx.AsyncClient,
        base_url: str = "https://gmail.googleapis.com/gmail/v1",
        rate_per_min: int = 100,
        timeout_seconds: float = 15.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 8.0,
        sleeper: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = monotonic,
        jitter_fn: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self._http_client = http_client
        self._base_url = base_url.rstrip("/")
        self._base_rate_per_min = max(1, rate_per_min)
        self._effective_rate_per_min = self._base_rate_per_min
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._base_backoff_seconds = base_backoff_seconds
        self._max_backoff_seconds = max_backoff_seconds
        self._sleeper = sleeper
        self._clock = clock
        self._jitter_fn = jitter_fn
        self._last_request_at: float | None = None

    @property
    def effective_rate_per_min(self) -> int:
        """Current active pacing rate (halved upon quota throttling)."""
        return self._effective_rate_per_min

    def reset_pacing(self) -> None:
        """Restore the configured baseline pacing rate at the start of a sync run."""
        self._effective_rate_per_min = self._base_rate_per_min
        self._last_request_at = None

    async def _pace(self) -> None:
        min_interval = 60.0 / float(max(1, self._effective_rate_per_min))
        now = self._clock()
        if self._last_request_at is not None:
            elapsed = now - self._last_request_at
            if elapsed < min_interval:
                await self._sleeper(min_interval - elapsed)
                now = self._clock()
        self._last_request_at = now

    def _halve_pace(self) -> None:
        self._effective_rate_per_min = max(1, self._effective_rate_per_min // 2)

    def _backoff_seconds(self, attempt: int) -> float:
        capped = float(
            min(
                self._max_backoff_seconds,
                self._base_backoff_seconds * (2**attempt),
            )
        )
        factor = max(0.5, min(1.0, float(self._jitter_fn(0.5, 1.0))))
        return float(capped * factor)

    async def _get_json(
        self,
        *,
        access_token: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        not_found_exc: Exception | None = None,
    ) -> dict[str, object]:
        url = f"{self._base_url}{path}"
        headers = {"Authorization": f"Bearer {access_token}"}

        for attempt in range(self._max_retries + 1):
            await self._pace()
            try:
                response = await self._http_client.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=self._timeout_seconds,
                )
            except httpx.TransportError as exc:
                if attempt >= self._max_retries:
                    raise GmailApiError("Unable to reach Gmail API after retries.") from exc
                await self._sleeper(self._backoff_seconds(attempt))
                continue

            if response.status_code == 401:
                raise GmailUnauthorizedError("Gmail access token is expired or unauthorized.")

            if response.status_code == 404 and not_found_exc is not None:
                raise not_found_exc

            is_throttled = response.status_code == 429 or _is_quota_403(response)
            is_server_err = 500 <= response.status_code < 600
            if is_throttled or is_server_err:
                if is_throttled:
                    self._halve_pace()
                if attempt >= self._max_retries:
                    raise GmailApiError(
                        f"Gmail API returned {response.status_code} after bounded retries."
                    )
                retry_after = (
                    _parse_retry_after(response, max_backoff=self._max_backoff_seconds)
                    if is_throttled
                    else None
                )
                delay = retry_after if retry_after is not None else self._backoff_seconds(attempt)
                await self._sleeper(delay)
                continue

            if response.status_code >= 400:
                raise GmailApiError(
                    f"Gmail API rejected request with status {response.status_code}."
                )

            try:
                payload = response.json()
            except ValueError as exc:
                raise GmailApiError("Gmail API returned malformed JSON payload.") from exc
            if not isinstance(payload, dict):
                raise GmailApiError("Gmail API returned unexpected JSON structure.")
            return payload

        raise GmailApiError("Gmail API request failed after bounded retries.")

    async def get_profile(self, *, access_token: str) -> GmailProfile:
        """Call `users.getProfile` to obtain Gmail address and current `historyId`."""
        payload = await self._get_json(access_token=access_token, path="/users/me/profile")
        raw_email = payload.get("emailAddress")
        raw_history = payload.get("historyId")
        email_addr = raw_email.strip().lower() if isinstance(raw_email, str) and raw_email else None
        return GmailProfile(
            email_address=email_addr,
            history_id=str(raw_history) if raw_history is not None else None,
        )

    async def list_messages(
        self,
        *,
        access_token: str,
        query: str,
        max_results: int,
        page_token: str | None = None,
    ) -> GmailMessageListPage:
        """Call `users.messages.list` with bounded `maxResults` and optional `pageToken`."""
        params: dict[str, str | int] = {
            "q": query,
            "maxResults": max(1, min(max_results, 500)),
        }
        if page_token:
            params["pageToken"] = page_token
        payload = await self._get_json(
            access_token=access_token,
            path="/users/me/messages",
            params=params,
        )
        raw_messages = payload.get("messages")
        ids: list[str] = []
        if isinstance(raw_messages, Sequence) and not isinstance(raw_messages, (str, bytes)):
            for item in raw_messages:
                if isinstance(item, Mapping):
                    msg_id = item.get("id")
                    if isinstance(msg_id, str) and msg_id:
                        ids.append(msg_id)
        next_token = payload.get("nextPageToken")
        return GmailMessageListPage(
            message_ids=tuple(ids),
            next_page_token=next_token if isinstance(next_token, str) and next_token else None,
        )

    async def get_message(self, *, access_token: str, message_id: str) -> dict[str, object]:
        """Call `users.messages.get` with `format=full` for MIME/header extraction."""
        return await self._get_json(
            access_token=access_token,
            path=f"/users/me/messages/{message_id}",
            params={"format": "full"},
        )

    async def list_sent_thread_ids(
        self,
        *,
        access_token: str,
        target_thread_ids: Collection[str] | None = None,
        thread_ids: Collection[str] | None = None,
    ) -> set[str]:
        """Call `users.threads.list(q='in:sent')` to identify threads the Owner replied to."""
        raw_targets = target_thread_ids if target_thread_ids is not None else thread_ids
        target_ids = {tid for tid in (raw_targets or ()) if tid}
        if raw_targets is not None and not target_ids:
            return set()

        sent_ids: set[str] = set()
        page_token: str | None = None
        for _ in range(_MAX_SENT_THREAD_PAGES):
            params: dict[str, str | int] = {"q": "in:sent", "maxResults": 500}
            if page_token:
                params["pageToken"] = page_token
            payload = await self._get_json(
                access_token=access_token,
                path="/users/me/threads",
                params=params,
            )
            raw_threads = payload.get("threads")
            if isinstance(raw_threads, Sequence) and not isinstance(raw_threads, (str, bytes)):
                for item in raw_threads:
                    if isinstance(item, Mapping):
                        tid = item.get("id")
                        if isinstance(tid, str) and tid and (not target_ids or tid in target_ids):
                            sent_ids.add(tid)
            if target_ids and len(sent_ids) >= len(target_ids):
                break
            next_token = payload.get("nextPageToken")
            if not isinstance(next_token, str) or not next_token:
                break
            page_token = next_token

        return sent_ids

    async def list_history(
        self,
        *,
        access_token: str,
        start_history_id: str,
        page_token: str | None = None,
    ) -> GmailHistoryPage:
        """Call `users.history.list` for `messageAdded` in `INBOX`; raises on 404 expiry."""
        params: dict[str, str | int] = {
            "startHistoryId": start_history_id,
            "historyTypes": "messageAdded",
            "labelId": "INBOX",
        }
        if page_token:
            params["pageToken"] = page_token
        payload = await self._get_json(
            access_token=access_token,
            path="/users/me/history",
            params=params,
            not_found_exc=GmailHistoryExpiredError("Gmail history cursor has expired."),
        )

        added_ids: list[str] = []
        seen_ids: set[str] = set()
        raw_history = payload.get("history")
        if isinstance(raw_history, Sequence) and not isinstance(raw_history, (str, bytes)):
            for event in raw_history:
                if not isinstance(event, Mapping):
                    continue
                messages_added = event.get("messagesAdded")
                if not isinstance(messages_added, Sequence) or isinstance(
                    messages_added, (str, bytes)
                ):
                    continue
                for added in messages_added:
                    if not isinstance(added, Mapping):
                        continue
                    msg = added.get("message")
                    if not isinstance(msg, Mapping):
                        continue
                    msg_id = msg.get("id")
                    if not isinstance(msg_id, str) or not msg_id:
                        continue
                    raw_labels = msg.get("labelIds")
                    if isinstance(raw_labels, Sequence) and not isinstance(
                        raw_labels, (str, bytes)
                    ):
                        if "INBOX" not in [str(lbl) for lbl in raw_labels]:
                            continue
                    if msg_id not in seen_ids:
                        seen_ids.add(msg_id)
                        added_ids.append(msg_id)

        raw_latest_history = payload.get("historyId")
        next_token = payload.get("nextPageToken")
        return GmailHistoryPage(
            added_message_ids=tuple(added_ids),
            latest_history_id=str(raw_latest_history) if raw_latest_history is not None else None,
            next_page_token=next_token if isinstance(next_token, str) and next_token else None,
        )
