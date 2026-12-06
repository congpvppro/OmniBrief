"""Opt-in live integration tests verifying configured LLM & Embedding API keys work."""

from __future__ import annotations

import os

import httpx
import pytest

from app.core.config import EmbeddingSettings, LlmSettings
from app.infrastructure.llm.client import OpenAICompatibleLlmClient
from app.modules.news.embeddings import OpenAICompatibleEmbeddingClient

_RUN_LIVE_TESTS = os.getenv("RUN_LIVE_PROVIDER_TESTS") == "1"

pytestmark = pytest.mark.skipif(
    not _RUN_LIVE_TESTS,
    reason="Set RUN_LIVE_PROVIDER_TESTS=1 to probe live LLM/Embedding API keys from .env",
)


@pytest.mark.asyncio
async def test_live_llm_api_key_works() -> None:
    settings = LlmSettings()
    assert settings.api_key is not None, "LLM_API_KEY must be set in .env"

    async with httpx.AsyncClient() as http_client:
        client = OpenAICompatibleLlmClient(settings=settings, http_client=http_client)
        result = await client.complete_json(
            messages=[
                {"role": "system", "content": 'Respond ONLY with valid JSON: {"ok": true}'},
                {"role": "user", "content": "ping"},
            ],
            temperature=0.0,
        )

    assert isinstance(result.payload, dict)
    assert result.latency_ms >= 0


@pytest.mark.asyncio
async def test_live_embedding_api_key_works() -> None:
    settings = EmbeddingSettings()
    if settings.api_key is None:
        pytest.skip("EMBEDDING_API_KEY is not set; Stage 1 fallback mode")

    async with httpx.AsyncClient() as http_client:
        client = OpenAICompatibleEmbeddingClient(settings=settings, http_client=http_client)
        vector = await client.embed_text("OmniBrief embedding connectivity check")

    assert vector is not None
    assert len(vector) == settings.dimensions
