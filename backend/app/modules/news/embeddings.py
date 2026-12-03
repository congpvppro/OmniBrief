"""OpenAI-compatible embedding client and ArticleEmbedder workflow for Stage 2 dedup."""

from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from typing import Any, Protocol

import httpx

from app.core.config import EmbeddingSettings
from app.core.errors import EmbeddingUpstreamError
from app.core.logging import log_event
from app.infrastructure.http_safety import RETRYABLE_STATUS_CODES, sleep_backoff

logger = logging.getLogger("omnibrief.news.embeddings")


class EmbeddingClient(Protocol):
    """Minimal port for requesting dense text embeddings from an OpenAI-compatible endpoint."""

    @property
    def is_configured(self) -> bool: ...

    async def embed_text(self, text: str) -> list[float] | None: ...


def build_article_embedding_text(*, summary: str, tags: Sequence[str]) -> str:
    """Format curated summary + tags for semantic similarity embedding."""
    clean_summary = summary.strip()
    clean_tags = ", ".join(tag.strip() for tag in tags if tag.strip())
    if clean_tags:
        return f"{clean_summary}\nTags: {clean_tags}"
    return clean_summary


class OpenAICompatibleEmbeddingClient:
    """Async OpenAI-compatible embeddings client (defaults to Google AI Studio free tier)."""

    def __init__(self, *, settings: EmbeddingSettings, http_client: httpx.AsyncClient) -> None:
        self._settings = settings
        self._client = http_client

    @property
    def is_configured(self) -> bool:
        return self._settings.api_key is not None

    async def embed_text(self, text: str) -> list[float] | None:
        if self._settings.api_key is None:
            return None

        cleaned = text.strip()
        if not cleaned:
            return None

        endpoint = f"{self._settings.base_url.rstrip('/')}/embeddings"
        headers = {
            "Authorization": f"Bearer {self._settings.api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        request_body: dict[str, Any] = {
            "model": self._settings.model,
            "input": cleaned,
            "dimensions": self._settings.dimensions,
        }

        started = time.perf_counter()
        response_data = await self._post_with_retries(endpoint, headers, request_body)
        latency_ms = int((time.perf_counter() - started) * 1000)

        data_items = response_data.get("data")
        if not isinstance(data_items, list) or not data_items:
            raise EmbeddingUpstreamError("Embedding provider returned no vector items.")
        first_item = data_items[0]
        raw_vector = first_item.get("embedding") if isinstance(first_item, dict) else None
        if not isinstance(raw_vector, list) or not raw_vector:
            raise EmbeddingUpstreamError("Embedding provider returned an invalid vector payload.")

        try:
            vector = [float(val) for val in raw_vector]
        except (TypeError, ValueError) as exc:
            raise EmbeddingUpstreamError("Embedding vector contained non-numeric values.") from exc

        if len(vector) != self._settings.dimensions:
            raise EmbeddingUpstreamError(
                f"Embedding vector dimension mismatch: expected {self._settings.dimensions}, "
                f"got {len(vector)}."
            )

        log_event(
            logger,
            logging.INFO,
            "news_embedding_completed",
            model_id=self._settings.model,
            dimensions=len(vector),
            latency_ms=latency_ms,
        )
        return vector

    async def _post_with_retries(
        self,
        endpoint: str,
        headers: dict[str, str],
        body: dict[str, Any],
    ) -> dict[str, Any]:
        max_attempts = self._settings.max_retries + 1
        for attempt in range(max_attempts):
            try:
                response = await self._client.post(
                    endpoint,
                    headers=headers,
                    json=body,
                    timeout=self._settings.timeout_seconds,
                )
            except httpx.HTTPError as exc:
                if attempt < self._settings.max_retries:
                    await sleep_backoff(attempt, None)
                    continue
                log_event(
                    logger,
                    logging.ERROR,
                    "embedding_transport_failed",
                    error_type=type(exc).__name__,
                )
                raise EmbeddingUpstreamError(
                    "Failed to reach configured embedding provider."
                ) from exc

            if (
                response.status_code in RETRYABLE_STATUS_CODES
                and attempt < self._settings.max_retries
            ):
                await sleep_backoff(attempt, response.headers.get("Retry-After"))
                continue

            if response.status_code >= 400:
                log_event(
                    logger,
                    logging.WARNING,
                    "embedding_upstream_http_error",
                    status_code=response.status_code,
                    model=self._settings.model,
                )
                raise EmbeddingUpstreamError(
                    f"Embedding provider rejected request with HTTP {response.status_code}."
                )

            try:
                decoded = response.json()
            except ValueError as exc:
                raise EmbeddingUpstreamError(
                    "Embedding provider returned non-JSON HTTP payload."
                ) from exc
            if not isinstance(decoded, dict):
                raise EmbeddingUpstreamError("Embedding provider JSON envelope must be an object.")
            return decoded

        raise EmbeddingUpstreamError("Exhausted retries contacting configured embedding provider.")


class NewsArticleEmbedder:
    """Application adapter implementing `ArticleEmbedder` over an `EmbeddingClient`."""

    def __init__(self, *, client: EmbeddingClient) -> None:
        self._client = client

    @property
    def is_enabled(self) -> bool:
        return self._client.is_configured

    async def embed_article(self, *, summary: str, tags: Sequence[str]) -> list[float] | None:
        if not self._client.is_configured:
            return None
        payload_text = build_article_embedding_text(summary=summary, tags=tags)
        return await self._client.embed_text(payload_text)
