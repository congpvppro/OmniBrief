"""Strictly read-only Gmail REST adapter using only the 5 permitted `gmail.readonly` methods."""

from __future__ import annotations

import asyncio
import base64
import random
import re
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import getaddresses
from time import monotonic
from urllib.parse import quote

import httpx

from app.modules.email.domain import compute_draft_version_token
from app.modules.email.errors import (
    GmailApiError,
    GmailDraftNotFoundError,
    GmailHistoryExpiredError,
    GmailSendTimeoutError,
    GmailUnauthorizedError,
)
from app.modules.email.ports import (
    GmailDraftRecord,
    GmailHistoryPage,
    GmailLabelRecord,
    GmailMessageLabelsRecord,
    GmailMessageListPage,
    GmailProfile,
    GmailSentMessageRecord,
    GmailTrashedMessageRecord,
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


def _decode_b64url(raw: object) -> str:
    if not isinstance(raw, str) or not raw:
        return ""
    padded = raw + "=" * ((4 - len(raw) % 4) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
    except ValueError:
        return ""


def _extract_plain_body(payload: Mapping[str, object]) -> str:
    mime_type = str(payload.get("mimeType") or "").lower()
    body_obj = payload.get("body")
    if mime_type == "text/plain" and isinstance(body_obj, Mapping):
        decoded = _decode_b64url(body_obj.get("data"))
        if decoded:
            return decoded
    parts = payload.get("parts")
    if isinstance(parts, Sequence) and not isinstance(parts, (str, bytes)):
        for part in parts:
            if isinstance(part, Mapping):
                found = _extract_plain_body(part)
                if found:
                    return found
    if isinstance(body_obj, Mapping):
        return _decode_b64url(body_obj.get("data"))
    return ""


def _parse_address_list(header_val: str) -> tuple[str, ...]:
    if not header_val.strip():
        return ()
    addrs = [addr.strip().lower() for _, addr in getaddresses([header_val]) if addr.strip()]
    return tuple(addrs)


_SAFE_GMAIL_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _safe_gmail_path_id(value: str, *, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned or ".." in cleaned or not _SAFE_GMAIL_ID_RE.match(cleaned):
        raise GmailApiError(f"Invalid Gmail {field_name} format.")
    return quote(cleaned, safe="")


def _reject_header_newlines(value: str, *, field_name: str) -> str:
    if "\r" in value or "\n" in value:
        raise GmailApiError(f"Header field `{field_name}` must not contain newline characters.")
    return value


def _build_raw_mime_message(
    *,
    to_emails: Sequence[str],
    subject: str,
    body_text: str,
    cc_emails: Sequence[str] = (),
    bcc_emails: Sequence[str] = (),
    idempotency_key: str | None = None,
) -> str:
    msg = EmailMessage()
    cleaned_to = [
        _reject_header_newlines(item.strip(), field_name="To") for item in to_emails if item.strip()
    ]
    cleaned_cc = [
        _reject_header_newlines(item.strip(), field_name="Cc") for item in cc_emails if item.strip()
    ]
    cleaned_bcc = [
        _reject_header_newlines(item.strip(), field_name="Bcc")
        for item in bcc_emails
        if item.strip()
    ]
    for addr_group, label in ((cleaned_to, "To"), (cleaned_cc, "Cc"), (cleaned_bcc, "Bcc")):
        for addr in addr_group:
            if "@" not in addr or any(ch.isspace() for ch in addr):
                raise GmailApiError(f"Invalid email address in `{label}` header.")
    safe_subject = _reject_header_newlines(subject or "", field_name="Subject")
    if cleaned_to:
        msg["To"] = ", ".join(cleaned_to)
    if cleaned_cc:
        msg["Cc"] = ", ".join(cleaned_cc)
    if cleaned_bcc:
        msg["Bcc"] = ", ".join(cleaned_bcc)
    msg["Subject"] = safe_subject
    if idempotency_key:
        msg["X-OmniBrief-Idempotency-Key"] = _reject_header_newlines(
            idempotency_key, field_name="X-OmniBrief-Idempotency-Key"
        )
    msg.set_content(body_text or "", charset="utf-8")
    return base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")


def _parse_gmail_draft_payload(payload: Mapping[str, object]) -> GmailDraftRecord:
    draft_id = str(payload.get("id") or "")
    msg_obj = payload.get("message")
    msg_map = msg_obj if isinstance(msg_obj, Mapping) else {}
    message_id = str(msg_map.get("id") or "")
    raw_thread = msg_map.get("threadId")
    thread_id = str(raw_thread) if isinstance(raw_thread, str) and raw_thread else None

    msg_payload = msg_map.get("payload")
    payload_map = msg_payload if isinstance(msg_payload, Mapping) else {}
    headers_map: dict[str, str] = {}
    raw_headers = payload_map.get("headers")
    if isinstance(raw_headers, Sequence) and not isinstance(raw_headers, (str, bytes)):
        for h in raw_headers:
            if isinstance(h, Mapping):
                name = str(h.get("name") or "").strip().lower()
                val = str(h.get("value") or "")
                if name:
                    headers_map[name] = val

    to_emails = _parse_address_list(headers_map.get("to", ""))
    cc_emails = _parse_address_list(headers_map.get("cc", ""))
    bcc_emails = _parse_address_list(headers_map.get("bcc", ""))
    subject = headers_map.get("subject", "")
    body_text = _extract_plain_body(payload_map)

    if not body_text and isinstance(msg_map.get("raw"), str):
        # Fallback if test/mock supplies plain decoded text
        raw_decoded = _decode_b64url(msg_map.get("raw"))
        if "\r\n\r\n" in raw_decoded:
            body_text = raw_decoded.split("\r\n\r\n", 1)[1].strip()
        elif "\n\n" in raw_decoded:
            body_text = raw_decoded.split("\n\n", 1)[1].strip()

    version_token = compute_draft_version_token(
        draft_id=draft_id,
        message_id=message_id,
        thread_id=thread_id,
        to_emails=to_emails,
        cc_emails=cc_emails,
        bcc_emails=bcc_emails,
        subject=subject,
        body_text=body_text,
    )
    return GmailDraftRecord(
        draft_id=draft_id,
        message_id=message_id,
        thread_id=thread_id,
        to_emails=to_emails,
        cc_emails=cc_emails,
        bcc_emails=bcc_emails,
        subject=subject,
        body_text=body_text,
        version_token=version_token,
        updated_at=datetime.now(UTC),
    )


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

    async def _request_json(
        self,
        *,
        method: str,
        access_token: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        json_body: Mapping[str, object] | None = None,
        not_found_exc: Exception | None = None,
        allow_retry: bool = True,
        raise_timeout_as_send_error: bool = False,
    ) -> dict[str, object]:
        url = f"{self._base_url}{path}"
        headers = {"Authorization": f"Bearer {access_token}"}
        max_attempts = (self._max_retries + 1) if allow_retry else 1

        for attempt in range(max_attempts):
            await self._pace()
            try:
                response = await self._http_client.request(
                    method=method,
                    url=url,
                    params=params,
                    json=dict(json_body) if json_body is not None else None,
                    headers=headers,
                    timeout=self._timeout_seconds,
                )
            except httpx.TransportError as exc:
                if raise_timeout_as_send_error:
                    raise GmailSendTimeoutError(
                        "Gmail send request timed out or lost connection in transit."
                    ) from exc
                if not allow_retry or attempt >= self._max_retries:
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
                if raise_timeout_as_send_error and response.status_code in {502, 503, 504}:
                    raise GmailSendTimeoutError(
                        f"Gmail send returned ambiguous upstream status {response.status_code}."
                    )
                if not allow_retry or attempt >= self._max_retries:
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

    async def _get_json(
        self,
        *,
        access_token: str,
        path: str,
        params: Mapping[str, str | int] | None = None,
        not_found_exc: Exception | None = None,
    ) -> dict[str, object]:
        return await self._request_json(
            method="GET",
            access_token=access_token,
            path=path,
            params=params,
            not_found_exc=not_found_exc,
            allow_retry=True,
        )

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
        safe_id = _safe_gmail_path_id(message_id, field_name="message_id")
        return await self._get_json(
            access_token=access_token,
            path=f"/users/me/messages/{safe_id}",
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

    async def create_draft(
        self,
        *,
        access_token: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftRecord:
        raw_mime = _build_raw_mime_message(
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        msg_body: dict[str, object] = {"raw": raw_mime}
        if thread_id:
            msg_body["threadId"] = thread_id
        payload = await self._request_json(
            method="POST",
            access_token=access_token,
            path="/users/me/drafts",
            json_body={"message": msg_body},
            allow_retry=False,
        )
        draft_id = str(payload.get("id") or "")
        if not draft_id:
            raise GmailApiError("Gmail drafts.create did not return a draft ID.")
        return await self.get_draft(access_token=access_token, draft_id=draft_id)

    async def update_draft(
        self,
        *,
        access_token: str,
        draft_id: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
    ) -> GmailDraftRecord:
        safe_draft_id = _safe_gmail_path_id(draft_id, field_name="draft_id")
        raw_mime = _build_raw_mime_message(
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
        )
        msg_body: dict[str, object] = {"raw": raw_mime}
        if thread_id:
            msg_body["threadId"] = thread_id
        await self._request_json(
            method="PUT",
            access_token=access_token,
            path=f"/users/me/drafts/{safe_draft_id}",
            json_body={"id": draft_id, "message": msg_body},
            not_found_exc=GmailDraftNotFoundError(f"Gmail Draft `{draft_id}` was not found."),
            allow_retry=False,
        )
        return await self.get_draft(access_token=access_token, draft_id=draft_id)

    async def get_draft(self, *, access_token: str, draft_id: str) -> GmailDraftRecord:
        safe_draft_id = _safe_gmail_path_id(draft_id, field_name="draft_id")
        payload = await self._get_json(
            access_token=access_token,
            path=f"/users/me/drafts/{safe_draft_id}",
            params={"format": "full"},
            not_found_exc=GmailDraftNotFoundError(f"Gmail Draft `{draft_id}` was not found."),
        )
        return _parse_gmail_draft_payload(payload)

    async def list_drafts(
        self, *, access_token: str, max_results: int = 20
    ) -> list[GmailDraftRecord]:
        payload = await self._get_json(
            access_token=access_token,
            path="/users/me/drafts",
            params={"maxResults": max(1, min(max_results, 50))},
        )
        raw_drafts = payload.get("drafts")
        results: list[GmailDraftRecord] = []
        if isinstance(raw_drafts, Sequence) and not isinstance(raw_drafts, (str, bytes)):
            for entry in raw_drafts[:max_results]:
                if isinstance(entry, Mapping) and isinstance(entry.get("id"), str):
                    results.append(
                        await self.get_draft(access_token=access_token, draft_id=str(entry["id"]))
                    )
        return results

    async def send_draft(
        self,
        *,
        access_token: str,
        draft_id: str,
        idempotency_key: str,
    ) -> GmailSentMessageRecord:
        del idempotency_key  # Draft IDempotency enforced via approval + version check
        payload = await self._request_json(
            method="POST",
            access_token=access_token,
            path="/users/me/drafts/send",
            json_body={"id": draft_id},
            not_found_exc=GmailDraftNotFoundError(f"Gmail Draft `{draft_id}` was not found."),
            allow_retry=False,
            raise_timeout_as_send_error=True,
        )
        raw_labels = payload.get("labelIds")
        labels = (
            tuple(str(lbl) for lbl in raw_labels)
            if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes))
            else ("SENT",)
        )
        return GmailSentMessageRecord(
            gmail_message_id=str(payload.get("id") or ""),
            thread_id=str(payload.get("threadId") or ""),
            label_ids=labels,
            reconciled=False,
        )

    async def send_message(
        self,
        *,
        access_token: str,
        to_emails: Sequence[str],
        subject: str,
        body_text: str,
        thread_id: str | None = None,
        cc_emails: Sequence[str] = (),
        bcc_emails: Sequence[str] = (),
        idempotency_key: str,
    ) -> GmailSentMessageRecord:
        raw_mime = _build_raw_mime_message(
            to_emails=to_emails,
            subject=subject,
            body_text=body_text,
            cc_emails=cc_emails,
            bcc_emails=bcc_emails,
            idempotency_key=idempotency_key,
        )
        body: dict[str, object] = {"raw": raw_mime}
        if thread_id:
            body["threadId"] = thread_id
        payload = await self._request_json(
            method="POST",
            access_token=access_token,
            path="/users/me/messages/send",
            json_body=body,
            allow_retry=False,
            raise_timeout_as_send_error=True,
        )
        raw_labels = payload.get("labelIds")
        labels = (
            tuple(str(lbl) for lbl in raw_labels)
            if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes))
            else ("SENT",)
        )
        return GmailSentMessageRecord(
            gmail_message_id=str(payload.get("id") or ""),
            thread_id=str(payload.get("threadId") or ""),
            label_ids=labels,
            reconciled=False,
        )

    async def find_sent_message_by_marker(
        self,
        *,
        access_token: str,
        idempotency_key: str,
    ) -> GmailSentMessageRecord | None:
        page = await self.list_messages(
            access_token=access_token,
            query="in:sent",
            max_results=10,
        )
        for msg_id in page.message_ids:
            msg = await self.get_message(access_token=access_token, message_id=msg_id)
            payload_obj = msg.get("payload")
            if isinstance(payload_obj, Mapping):
                raw_headers = payload_obj.get("headers")
                if isinstance(raw_headers, Sequence) and not isinstance(raw_headers, (str, bytes)):
                    for h in raw_headers:
                        if (
                            isinstance(h, Mapping)
                            and str(h.get("name") or "").lower() == "x-omnibrief-idempotency-key"
                            and str(h.get("value") or "") == idempotency_key
                        ):
                            raw_labels = msg.get("labelIds")
                            labels = (
                                tuple(str(lbl) for lbl in raw_labels)
                                if isinstance(raw_labels, Sequence)
                                and not isinstance(raw_labels, (str, bytes))
                                else ("SENT",)
                            )
                            return GmailSentMessageRecord(
                                gmail_message_id=str(msg.get("id") or msg_id),
                                thread_id=str(msg.get("threadId") or ""),
                                label_ids=labels,
                                reconciled=True,
                            )
        return None

    async def list_labels(self, *, access_token: str) -> list[GmailLabelRecord]:
        payload = await self._get_json(access_token=access_token, path="/users/me/labels")
        raw_labels = payload.get("labels")
        items: list[GmailLabelRecord] = []
        if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes)):
            for entry in raw_labels:
                if isinstance(entry, Mapping):
                    lid = str(entry.get("id") or "")
                    name = str(entry.get("name") or lid)
                    ltype = str(entry.get("type") or "user").lower()
                    if lid:
                        items.append(GmailLabelRecord(id=lid, name=name, label_type=ltype))
        return items

    async def create_label(self, *, access_token: str, name: str) -> GmailLabelRecord:
        payload = await self._request_json(
            method="POST",
            access_token=access_token,
            path="/users/me/labels",
            json_body={
                "name": name.strip(),
                "labelListVisibility": "labelShow",
                "messageListVisibility": "show",
            },
            allow_retry=False,
        )
        return GmailLabelRecord(
            id=str(payload.get("id") or name.strip()),
            name=str(payload.get("name") or name.strip()),
            label_type=str(payload.get("type") or "user").lower(),
        )

    async def modify_message_labels(
        self,
        *,
        access_token: str,
        gmail_message_id: str,
        add_label_ids: Sequence[str] = (),
        remove_label_ids: Sequence[str] = (),
    ) -> GmailMessageLabelsRecord:
        safe_msg_id = _safe_gmail_path_id(gmail_message_id, field_name="gmail_message_id")
        payload = await self._request_json(
            method="POST",
            access_token=access_token,
            path=f"/users/me/messages/{safe_msg_id}/modify",
            json_body={
                "addLabelIds": [str(item) for item in add_label_ids if str(item)],
                "removeLabelIds": [str(item) for item in remove_label_ids if str(item)],
            },
            allow_retry=False,
        )
        raw_labels = payload.get("labelIds")
        labels = (
            tuple(str(lbl) for lbl in raw_labels)
            if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes))
            else ()
        )
        raw_thread = payload.get("threadId")
        return GmailMessageLabelsRecord(
            gmail_message_id=str(payload.get("id") or gmail_message_id),
            thread_id=str(raw_thread) if isinstance(raw_thread, str) and raw_thread else None,
            label_ids=labels,
        )

    async def trash_message(
        self,
        *,
        access_token: str,
        gmail_message_id: str,
    ) -> GmailTrashedMessageRecord:
        """Move Gmail message to Trash (`messages.trash`). Permanent delete is forbidden."""
        safe_msg_id = _safe_gmail_path_id(gmail_message_id, field_name="gmail_message_id")
        payload = await self._request_json(
            method="POST",
            access_token=access_token,
            path=f"/users/me/messages/{safe_msg_id}/trash",
            allow_retry=False,
        )
        raw_labels = payload.get("labelIds")
        labels = (
            tuple(str(lbl) for lbl in raw_labels)
            if isinstance(raw_labels, Sequence) and not isinstance(raw_labels, (str, bytes))
            else ("TRASH",)
        )
        raw_thread = payload.get("threadId")
        return GmailTrashedMessageRecord(
            gmail_message_id=str(payload.get("id") or gmail_message_id),
            thread_id=str(raw_thread) if isinstance(raw_thread, str) and raw_thread else None,
            label_ids=labels,
        )
