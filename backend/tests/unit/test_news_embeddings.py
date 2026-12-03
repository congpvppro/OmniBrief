"""Unit tests for EmbeddingSettings, OpenAI-compatible embeddings, and Stage 2 cosine math."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from pydantic import SecretStr

from app.core.config import EmbeddingSettings
from app.core.errors import EmbeddingUpstreamError
from app.modules.news.domain import (
    SEMANTIC_DEDUP_OVERALL_THRESHOLD,
    SEMANTIC_DEDUP_RECENT_HOURS,
    SEMANTIC_DEDUP_RECENT_THRESHOLD,
    cosine_similarity,
    is_semantic_duplicate,
)
from app.modules.news.embeddings import (
    NewsArticleEmbedder,
    OpenAICompatibleEmbeddingClient,
    build_article_embedding_text,
)


def _make_embedding_settings(**overrides: object) -> EmbeddingSettings:
    defaults: dict[str, object] = {
        "_env_file": None,
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "api_key": SecretStr("AIza_test_key"),
        "model": "gemini-embedding-001",
        "dimensions": 768,
        "timeout_seconds": 10.0,
        "max_retries": 1,
        "max_concurrency": 4,
    }
    defaults.update(overrides)
    return EmbeddingSettings(**defaults)  # type: ignore[arg-type]


def test_embedding_settings_defaults_and_empty_key_normalization() -> None:
    settings = EmbeddingSettings(_env_file=None, api_key="")
    assert settings.model == "gemini-embedding-001"
    assert settings.dimensions == 768
    assert settings.api_key is None


def test_cosine_similarity_and_semantic_dedup_thresholds() -> None:
    assert SEMANTIC_DEDUP_OVERALL_THRESHOLD == 0.85
    assert SEMANTIC_DEDUP_RECENT_THRESHOLD == 0.80
    assert SEMANTIC_DEDUP_RECENT_HOURS == 24

    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    assert cosine_similarity([1.0, 0.0, 0.0], [1.0, 0.0, 0.0]) == pytest.approx(1.0)
    assert cosine_similarity([1.0, 0.0, 0.0], [0.0, 1.0, 0.0]) == pytest.approx(0.0)
    assert cosine_similarity([0.0, 0.0], [1.0, 0.0]) == pytest.approx(0.0)

    # >= 0.85 overall merges even when existing article is older than 24h
    assert is_semantic_duplicate(
        0.85,
        candidate_fetched_at=now,
        existing_published_at=now - timedelta(hours=48),
    )
    # 0.82 merges within 24h, but does NOT merge beyond 24h
    assert is_semantic_duplicate(
        0.82,
        candidate_fetched_at=now,
        existing_published_at=now - timedelta(hours=23),
    )
    assert not is_semantic_duplicate(
        0.82,
        candidate_fetched_at=now,
        existing_published_at=now - timedelta(hours=25),
    )
    # 0.79 never merges even within 24h
    assert not is_semantic_duplicate(
        0.79,
        candidate_fetched_at=now,
        existing_published_at=now - timedelta(hours=1),
    )


@pytest.mark.asyncio
async def test_embedding_client_skips_when_api_key_missing_and_retries_transient_errors() -> None:
    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Must not call upstream embedding API when key is missing: {request}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called)) as http_client:
        unconfigured = OpenAICompatibleEmbeddingClient(
            settings=_make_embedding_settings(api_key=None),
            http_client=http_client,
        )
        assert unconfigured.is_configured is False
        assert await unconfigured.embed_text("Any summary") is None

    attempts = 0
    expected_vec = [0.01] * 768

    def flaky_handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert str(request.url).endswith("/embeddings")
        assert request.headers["Authorization"] == "Bearer AIza_test_key"
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "gemini-embedding-001"
        assert body["dimensions"] == 768
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"error": "rate"})
        return httpx.Response(
            200,
            json={
                "model": "gemini-embedding-001",
                "data": [{"embedding": expected_vec, "index": 0}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(flaky_handler)) as http_client:
        client = OpenAICompatibleEmbeddingClient(
            settings=_make_embedding_settings(max_retries=2),
            http_client=http_client,
        )
        assert client.is_configured is True
        embedder = NewsArticleEmbedder(client=client)
        assert embedder.is_enabled is True
        vec = await embedder.embed_article(
            summary="OpenAI công bố mô hình suy luận mới.",
            tags=("llm", "reasoning"),
        )

    assert attempts == 2
    assert vec is not None
    assert len(vec) == 768


@pytest.mark.asyncio
async def test_embedding_client_rejects_dimension_mismatch_and_upstream_errors() -> None:
    def wrong_dim_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2, 0.3]}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(wrong_dim_handler)) as http_client:
        client = OpenAICompatibleEmbeddingClient(
            settings=_make_embedding_settings(dimensions=768, max_retries=0),
            http_client=http_client,
        )
        with pytest.raises(EmbeddingUpstreamError):
            await client.embed_text("summary")

    text = build_article_embedding_text(summary="Tóm tắt ngắn.", tags=("ai", "agents"))
    assert "Tóm tắt ngắn." in text
    assert "ai, agents" in text
