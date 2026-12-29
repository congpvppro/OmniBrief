"""TDD tests for Assistant Tool Selection & Evidence Sufficiency rules."""

from __future__ import annotations

import re
from uuid import uuid4

from agent.contracts.actor import AgentActor
from agent.prompts.assistant import build_assistant_system_prompt
from agent.rag.index import InMemoryChunkStore
from agent.rag.query_engine import OmniBriefQueryEngine
from agent.tests.test_rag_news_pipeline import FakeSemanticEmbeddingPort
from agent.tests.test_wave1_tools_and_crag import (
    _FakeEmailReadPort,
    _FakeJobsPort,
    _FakeNewsPort,
)
from agent.tools.email import build_email_read_tools
from agent.tools.jobs import build_jobs_tools
from agent.tools.news import build_news_tools
from agent.tools.rag.llamaindex_tool import build_rag_search_tool, to_openai_tool_schema


def test_system_prompt_defines_tool_layering_and_evidence_sufficiency_rules() -> None:
    prompt = build_assistant_system_prompt(allow_web=True, is_private=False)

    # No stray whitespace corruption inside inline code markers (e.g. `   empty`).
    assert re.search(r"`\s+empty`", prompt) is None

    # Tool layering: RAG vs SQL facade.
    assert "rag_search_knowledge" in prompt
    assert 'domains=["cv"]' in prompt
    assert 'domains=["news"]' in prompt
    for sql_tool in (
        "search_jobs",
        "search_emails",
        "search_ai_news",
        "list_trending_repos",
    ):
        assert sql_tool in prompt

    # Evidence sufficiency & auto-chaining.
    for detail_tool in ("get_job_detail", "get_article_detail", "get_email_thread"):
        assert detail_tool in prompt
    assert "never ask the Owner to invoke a tool" in prompt
    assert "Thiếu dữ liệu" in prompt
    assert "Missing evidence" in prompt
    assert "exhausted" in prompt

    # Hybrid public web fallback & single concise rewrite.
    assert "empty or insufficient" in prompt
    assert "tavily_web_search" in prompt
    assert "rewrite the query once" in prompt
    assert "never for Email/CV" in prompt

    # CV posting_id resolution & parallel multi-domain calls.
    assert "posting_id" in prompt
    assert "analyze_cv_match" in prompt
    assert "tailor_cv_for_job" in prompt
    assert "in parallel" in prompt


def test_system_prompt_privacy_modes_preserve_web_restrictions() -> None:
    private_prompt = build_assistant_system_prompt(allow_web=True, is_private=True)
    assert "Public web search is strictly forbidden." in private_prompt
    assert "is permitted ONLY" not in private_prompt

    no_web_prompt = build_assistant_system_prompt(allow_web=False, is_private=False)
    assert "Public web search is not enabled in this turn." in no_web_prompt
    assert "is permitted ONLY" not in no_web_prompt


def test_read_tool_openai_schemas_expose_distinct_roles_and_chaining() -> None:
    actor = AgentActor(
        user_id=uuid4(),
        email="owner@omnibrief.local",
        auth_mode="dev_auto_login",
    )
    engine = OmniBriefQueryEngine(
        chunk_store=InMemoryChunkStore(),
        embedding_port=FakeSemanticEmbeddingPort(),
    )
    tools = [
        build_rag_search_tool(query_engine=engine, actor=actor),
        *build_news_tools(news_port=_FakeNewsPort(uuid4()), actor=actor),
        *build_jobs_tools(jobs_port=_FakeJobsPort(uuid4()), actor=actor),
        *build_email_read_tools(email_port=_FakeEmailReadPort(uuid4()), actor=actor),
    ]
    schemas = {schema["function"]["name"]: schema for schema in map(to_openai_tool_schema, tools)}

    rag_schema = schemas["rag_search_knowledge"]["function"]
    rag_desc = rag_schema["description"]
    assert "Master CV" in rag_desc
    assert "`cv`" in rag_desc
    assert "domains=['news']" in rag_desc
    assert "deep content lookup" in rag_desc
    assert "before web fallback" in rag_desc
    domains_prop = rag_schema["parameters"]["properties"]["domains"]
    assert "cv" in domains_prop["items"]["enum"]

    news_desc = schemas["search_ai_news"]["function"]["description"]
    assert "List or browse recent" in news_desc
    assert "get_article_detail" in news_desc
    assert "rag_search_knowledge" in news_desc

    jobs_desc = schemas["search_jobs"]["function"]["description"]
    assert "`id`" in jobs_desc
    assert "posting_id" in jobs_desc
    assert "Work Mode" in jobs_desc
    assert "Role Category" in jobs_desc
    assert "get_job_detail" in jobs_desc
    assert "CV tools" in jobs_desc

    email_desc = schemas["search_emails"]["function"]["description"]
    assert "sender" in email_desc
    assert "subject" in email_desc
    assert "body" in email_desc
    assert "thread_id" in email_desc
    assert "gmail_message_id" in email_desc
    assert "get_email_thread" in email_desc
    assert "rag_search_knowledge" in email_desc
