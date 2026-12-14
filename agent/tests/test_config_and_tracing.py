"""TDD tests for AgentSettings defaults and LangSmith TRACE-03 payload redaction."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from pydantic import SecretStr

from agent.config import AgentSettings
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer, redact_trace_payload


def test_agent_settings_defaults_and_privacy_flags() -> None:
    settings = AgentSettings(_env_file=None)

    assert settings.llm_base_url == "https://api.groq.com/openai/v1"
    assert settings.llm_model == "llama-3.3-70b-versatile"
    assert settings.embedding_model == "gemini-embedding-001"
    assert settings.embedding_dimensions == 768
    assert settings.embedding_version == "gemini-embedding-001:768"
    assert settings.langsmith_tracing is False
    assert settings.langsmith_project == "omnibrief-agent"
    assert settings.allow_cloud_for_email is False
    assert settings.allow_cloud_for_cv is False
    assert settings.chunk_size == 512
    assert settings.chunk_overlap == 64


def test_redact_trace_payload_masks_secrets_email_and_cv_fields() -> None:
    payload: dict[str, Any] = {
        "api_key": "gsk_super_secret_value_123456",
        "authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "nested": {
            "raw_token": "lsv2_pt_secret_key_here",
            "tavily_key": "tvly-secret-999",
            "gemini": "AIzaSySecretKeyHere",
        },
        "domain": "email",
        "source_id": str(uuid4()),
        "from_email": "recruiter@anthropic.com",
        "from_name": "Jane Recruiter",
        "subject": "Confidential Interview Offer Salary 120M",
        "snippet": "Please confirm slot before Friday 17:00.",
        "body_clean": "Private interview details and compensation breakdown.",
        "excerpt": "Private email body excerpt that must never leave boundary.",
        "master_cv": "Nguyen Van A - Private CV Phone +84901234567",
        "tailored_cv": "Tailored CV Markdown content",
        "cv_content": "Sensitive CV text",
        "chunk_index": 2,
        "status": "ok",
        "rag_empty": False,
    }

    redacted = redact_trace_payload(payload)

    assert redacted["api_key"] == "[REDACTED_SECRET]"
    assert redacted["authorization"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["raw_token"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["tavily_key"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["gemini"] == "[REDACTED_SECRET]"

    assert redacted["from_email"] == "[REDACTED_PRIVATE]"
    assert redacted["from_name"] == "[REDACTED_PRIVATE]"
    assert redacted["subject"] == "[REDACTED_PRIVATE]"
    assert redacted["snippet"] == "[REDACTED_PRIVATE]"
    assert redacted["body_clean"] == "[REDACTED_PRIVATE]"
    assert redacted["excerpt"] == "[REDACTED_PRIVATE]"
    assert redacted["master_cv"] == "[REDACTED_PRIVATE]"
    assert redacted["tailored_cv"] == "[REDACTED_PRIVATE]"
    assert redacted["cv_content"] == "[REDACTED_PRIVATE]"

    # Safe structural metadata remains observable for debugging
    assert redacted["domain"] == "email"
    assert redacted["chunk_index"] == 2
    assert redacted["status"] == "ok"
    assert redacted["rag_empty"] is False


def test_redact_trace_payload_preserves_public_news_excerpt() -> None:
    payload = {
        "evidence": [
            {
                "domain": "news",
                "source_id": "art-1",
                "title": "Public AI Release",
                "excerpt": "Groq announces fast inference hardware.",
            },
            {
                "domain": "email",
                "source_id": "mail-1",
                "title": "Offer Letter",
                "excerpt": "Salary details in confidential offer.",
            },
        ]
    }

    redacted = redact_trace_payload(payload)
    assert redacted["evidence"][0]["excerpt"] == "Groq announces fast inference hardware."
    assert redacted["evidence"][1]["excerpt"] == "[REDACTED_PRIVATE]"
    assert redacted["evidence"][1]["title"] == "[REDACTED_PRIVATE]"


async def test_langsmith_tracer_emits_redacted_events_to_sink_and_client() -> None:
    captured_client_runs: list[dict[str, Any]] = []

    class FakeLangSmithClient:
        def create_run(self, **kwargs: Any) -> None:
            captured_client_runs.append({"op": "create", **kwargs})

        def update_run(self, run_id: Any, **kwargs: Any) -> None:
            captured_client_runs.append({"op": "update", "id": run_id, **kwargs})

    settings = AgentSettings(
        _env_file=None,
        langsmith_tracing=True,
        langsmith_api_key=SecretStr("lsv2_pt_test_token_value"),
        langsmith_project="omnibrief-test",
    )
    sink = InMemoryTraceSink()
    tracer = LangSmithTracer(settings=settings, sink=sink, client=FakeLangSmithClient())

    async with tracer.trace_span(
        name="rag.query",
        run_type="retriever",
        inputs={
            "query": "interview deadline",
            "api_key": "gsk_should_never_leak",
            "body_clean": "Secret email text",
        },
        domain_hint="email",
    ) as span:
        span.set_outputs(
            {
                "status": "ok",
                "evidence": [
                    {
                        "domain": "email",
                        "source_id": "email-123",
                        "excerpt": "Reply before Friday 17:00",
                    }
                ],
            }
        )

    assert len(sink.events) == 1
    event = sink.events[0]
    assert event.name == "rag.query"
    assert event.project == "omnibrief-test"
    assert event.inputs["api_key"] == "[REDACTED_SECRET]"
    assert event.inputs["body_clean"] == "[REDACTED_PRIVATE]"
    assert event.inputs["query"] == "[REDACTED_PRIVATE]"
    assert event.outputs["status"] == "ok"
    assert event.outputs["evidence"][0]["excerpt"] == "[REDACTED_PRIVATE]"

    assert len(captured_client_runs) == 2
    assert captured_client_runs[0]["op"] == "create"
    assert captured_client_runs[0]["inputs"]["api_key"] == "[REDACTED_SECRET]"
    assert captured_client_runs[1]["op"] == "update"
    assert captured_client_runs[1]["outputs"]["evidence"][0]["excerpt"] == "[REDACTED_PRIVATE]"


def test_redact_trace_payload_catches_mid_string_secrets_and_mixed_domains() -> None:
    payload = {
        "note": "Authorization header Bearer abcdef1234567890 leaked",
        "env_line": "key=gsk_1234567890abcdef",
        "domains": ["news", "email"],
        "query": "salary negotiation offer letter",
        "status": "ok",
    }

    redacted = redact_trace_payload(payload)
    assert redacted["note"] == "[REDACTED_SECRET]"
    assert redacted["env_line"] == "[REDACTED_SECRET]"
    assert redacted["query"] == "[REDACTED_PRIVATE]"
    assert redacted["domains"] == ["news", "email"]
    assert redacted["status"] == "ok"
