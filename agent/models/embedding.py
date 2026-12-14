"""OpenAI-compatible embedding adapter reusing `EMBEDDING_*` settings."""

from __future__ import annotations

from typing import Any

import httpx

from agent.config import AgentSettings
from agent.models.backoff import post_json_with_retries


class AgentEmbeddingError(RuntimeError):
    """Raised when the configured embedding provider fails or returns invalid dimensions."""


class OpenAICompatibleEmbeddingAdapter:
    """Async OpenAI-compatible embeddings client reusing `EMBEDDING_*` settings."""

    def __init__(
        self,
        *,
        settings: AgentSettings,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._settings = settings
        self._external_client = http_client

    @property
    def is_configured(self) -> bool:
        return self._settings.embedding_api_key is not None

    @property
    def version(self) -> str:
        return self._settings.embedding_version

    async def embed_text(self, text: str) -> list[float] | None:
        cleaned = text.strip()
        if not cleaned or self._settings.embedding_api_key is None:
            return None
        vectors = await self.embed_batch([cleaned])
        return vectors[0] if vectors else None

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        if self._settings.embedding_api_key is None:
            raise AgentEmbeddingError("EMBEDDING_API_KEY is not configured.")
        cleaned_texts = [item.strip() for item in texts if item.strip()]
        if not cleaned_texts:
            return []

        endpoint = f"{self._settings.embedding_base_url.rstrip('/')}/embeddings"
        headers = {
            "Authorization": f"Bearer {self._settings.embedding_api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        payload: dict[str, Any] = {
            "model": self._settings.embedding_model,
            "input": cleaned_texts,
            "dimensions": self._settings.embedding_dimensions,
        }

        data = await post_json_with_retries(
            external_client=self._external_client,
            endpoint=endpoint,
            headers=headers,
            payload=payload,
            timeout_seconds=self._settings.embedding_timeout_seconds,
            max_retries=self._settings.embedding_max_retries,
            error_cls=AgentEmbeddingError,
            provider_label="Embedding",
        )
        raw_items = data.get("data")
        if not isinstance(raw_items, list) or len(raw_items) != len(cleaned_texts):
            raise AgentEmbeddingError("Embedding provider returned unexpected item count.")

        ordered = sorted(
            (item for item in raw_items if isinstance(item, dict)),
            key=lambda item: int(item.get("index", 0)),
        )
        vectors: list[list[float]] = []
        for item in ordered:
            raw_vec = item.get("embedding")
            if not isinstance(raw_vec, list) or not raw_vec:
                raise AgentEmbeddingError("Embedding provider returned an invalid vector.")
            vec = [float(v) for v in raw_vec]
            if len(vec) != self._settings.embedding_dimensions:
                raise AgentEmbeddingError(
                    f"Expected {self._settings.embedding_dimensions} dims, got {len(vec)}."
                )
            vectors.append(vec)
        return vectors
