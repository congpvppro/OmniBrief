"""Deterministic unit tests for LLM and Embedding provider API key handling."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import SecretStr

from app.core.errors import EmbeddingUpstreamError, LlmNotConfiguredError, LlmUpstreamError
from app.infrastructure.llm.client import OpenAICompatibleLlmClient
from app.modules.news.embeddings import OpenAICompatibleEmbeddingClient
from tests.conftest import make_test_embedding_settings, make_test_llm_settings


@pytest.mark.asyncio
async def test_llm_missing_api_key_raises_not_configured_without_http_call() -> None:
    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unexpected upstream LLM HTTP call: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called)) as http_client:
        client = OpenAICompatibleLlmClient(
            settings=make_test_llm_settings(api_key=None, max_retries=0),
            http_client=http_client,
        )
        with pytest.raises(LlmNotConfiguredError):
            await client.complete_json(messages=[{"role": "user", "content": "ping"}])


@pytest.mark.asyncio
async def test_llm_invalid_api_key_401_raises_upstream_error() -> None:
    def unauthorized_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer bad_llm_key"
        return httpx.Response(401, json={"error": {"message": "Invalid API Key"}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(unauthorized_handler)
    ) as http_client:
        client = OpenAICompatibleLlmClient(
            settings=make_test_llm_settings(api_key=SecretStr("bad_llm_key"), max_retries=0),
            http_client=http_client,
        )
        with pytest.raises(LlmUpstreamError):
            await client.complete_json(messages=[{"role": "user", "content": "ping"}])


@pytest.mark.asyncio
async def test_llm_valid_api_key_sends_bearer_token_and_parses_json() -> None:
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/chat/completions")
        assert request.headers["Authorization"] == "Bearer valid_llm_key"
        body = json.loads(request.content.decode("utf-8"))
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "model": "llama-3.3-70b-versatile",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 4},
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as http_client:
        client = OpenAICompatibleLlmClient(
            settings=make_test_llm_settings(api_key=SecretStr("valid_llm_key"), max_retries=0),
            http_client=http_client,
        )
        completion = await client.complete_json(
            messages=[{"role": "user", "content": "ping"}],
            temperature=0.0,
        )

    assert completion.payload == {"ok": True}
    assert completion.model == "llama-3.3-70b-versatile"


@pytest.mark.asyncio
async def test_embedding_missing_api_key_falls_back_cleanly() -> None:
    def fail_if_called(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"Unexpected upstream embedding HTTP call: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail_if_called)) as http_client:
        client = OpenAICompatibleEmbeddingClient(
            settings=make_test_embedding_settings(api_key=None, max_retries=0),
            http_client=http_client,
        )
        assert client.is_configured is False
        assert await client.embed_text("Connectivity check") is None


@pytest.mark.asyncio
async def test_embedding_invalid_api_key_401_raises_upstream_error() -> None:
    def unauthorized_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer bad_embed_key"
        return httpx.Response(401, json={"error": {"message": "API key not valid"}})

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(unauthorized_handler)
    ) as http_client:
        client = OpenAICompatibleEmbeddingClient(
            settings=make_test_embedding_settings(api_key="bad_embed_key", max_retries=0),
            http_client=http_client,
        )
        with pytest.raises(EmbeddingUpstreamError):
            await client.embed_text("Connectivity check")


@pytest.mark.asyncio
async def test_embedding_valid_api_key_sends_bearer_token_and_returns_vector() -> None:
    expected_vector = [0.25] * 768

    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url).endswith("/embeddings")
        assert request.headers["Authorization"] == "Bearer valid_embed_key"
        return httpx.Response(
            200,
            json={
                "model": "gemini-embedding-001",
                "data": [{"embedding": expected_vector, "index": 0}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as http_client:
        client = OpenAICompatibleEmbeddingClient(
            settings=make_test_embedding_settings(api_key="valid_embed_key", max_retries=0),
            http_client=http_client,
        )
        vector = await client.embed_text("Connectivity check")

    assert vector is not None
    assert len(vector) == 768
