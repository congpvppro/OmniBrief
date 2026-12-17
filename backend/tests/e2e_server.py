"""Deterministic self-contained FastAPI backend for Playwright E2E regression tests."""

from __future__ import annotations

import asyncio
import base64
import json
import math
import re
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import uvicorn
from fastapi import APIRouter, FastAPI, HTTPException, Query
from fastapi.responses import RedirectResponse
from pydantic import SecretStr

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from agent.config import AgentSettings  # noqa: E402
from agent.contracts.rag import ChatModelResponse, ToolCallRequest  # noqa: E402
from agent.contracts.tools import WebSearchHit  # noqa: E402
from agent.observability.tracing import InMemoryTraceSink, LangSmithTracer  # noqa: E402
from agent.rag.index import InMemoryChunkStore  # noqa: E402
from agent.rag.query_engine import OmniBriefQueryEngine  # noqa: E402
from agent.rag.retriever import HybridRagRetriever  # noqa: E402
from agent.workflows.graph import AssistantRuntime  # noqa: E402

from app.core.actor import ActorContext  # noqa: E402
from app.core.crypto import SecretBox  # noqa: E402
from app.infrastructure.browser.playwright_runner import BrowserFetchResult  # noqa: E402
from app.infrastructure.http_safety import validate_outbound_url  # noqa: E402
from app.main import create_app  # noqa: E402
from app.modules.chat.adapters import (  # noqa: E402
    FacadeCvPort,
    FacadeEmailReadPort,
    FacadeEmailWritePort,
    FacadeJobsPort,
    FacadeNewsPort,
    InProcessChatAgentRunner,
    RepositoryApprovalPort,
)
from app.modules.chat.domain import ChatStreamEvent  # noqa: E402
from app.modules.chat.repository import InMemoryFallbackChatRepository  # noqa: E402
from app.modules.cv.repository import InMemoryCvRepository  # noqa: E402
from app.modules.email.domain import (  # noqa: E402
    GMAIL_READONLY_SCOPE,
    GMAIL_WRITE_SCOPES,
    TopicName,
    TrayName,
)
from app.modules.email.errors import ClassifierRateLimitError  # noqa: E402
from app.modules.email.ports import (  # noqa: E402
    EmailConnectionRecord,
    EmailSummaryRecord,
    EmailTriageInput,
    EmailTriageStateRecord,
    GmailProfile,
    TriageResult,
    UpsertEmailData,
)
from app.modules.jobs.ports import BoardFetchResult, JobWatchRecord, RawJobCandidate  # noqa: E402
from app.modules.news.domain import (  # noqa: E402
    DEFAULT_AI_RSS_SOURCES,
    DEFAULT_MULTI_SOURCE_SEEDS,
    DEFAULT_NEWS_SOURCES,
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
)
from app.modules.news.fetchers.github_trending import GithubTrendingSourceFetcher  # noqa: E402
from app.modules.news.fetchers.hacker_news import HackerNewsSourceFetcher  # noqa: E402
from app.modules.news.fetchers.hf_papers import HfPapersSourceFetcher  # noqa: E402
from app.modules.news.fetchers.reddit import RedditSourceFetcher  # noqa: E402
from app.modules.news.fetchers.x_kol import XKolSourceFetcher  # noqa: E402
from app.modules.news.fetchers.youtube import TranscriptResult, YoutubeSourceFetcher  # noqa: E402
from app.modules.news.ports import (  # noqa: E402
    ArticleRecord,
    CurationInput,
    CurationResult,
    FetchedCandidate,
    IngestionRunRecord,
    SourceRecord,
)
from app.modules.news.service import (  # noqa: E402
    OutboundSourceUrlValidator,
    OwnerScraperCredentialStore,
)
from tests.conftest import (  # noqa: E402
    DEFAULT_TEST_OWNER_ID,
    FakeDatabaseHealthChecker,
    FakeGmailClient,
    FakeGmailOAuthClient,
    InMemoryEmailRepository,
    InMemoryJobRepository,
    InMemoryNewsRepository,
    make_test_embedding_settings,
    make_test_gmail_oauth_settings,
    make_test_llm_settings,
    make_test_settings,
)


def _e2e_unit_vec(angle_deg: float, dims: int = 768) -> list[float]:
    rad = math.radians(angle_deg)
    vec = [0.0] * dims
    vec[0] = math.cos(rad)
    vec[1] = math.sin(rad)
    return vec


class _DeterministicE2EFetcher:
    """Produces deterministic RSS candidates (Stage 1 + optional Stage 2 Signal Heat) for E2E."""

    def __init__(self, state: dict[str, str]) -> None:
        self._state = state

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        now = datetime.now(UTC)
        raw_items: list[tuple[str, str, str, datetime]] = []

        if "custom-ai.example.com" in source.url:
            raw_items = [
                (
                    "Custom RSS Signal Breakthrough",
                    "https://custom-ai.example.com/articles/custom-rss-signal",
                    "Custom RSS source article verifying dynamic source management in OmniBrief.",
                    now - timedelta(minutes=5),
                )
            ]
        elif source.url == "https://openai.com/news/rss.xml":
            primary_body = (
                "OpenAI introduced an efficient adaptive compute transformer improving coding "
                "accuracy, long-context retrieval, and latency across production deployments."
            )
            near_dup_body = (
                "OpenAI introduced an efficient adaptive compute transformer improving coding "
                "accuracy, long-context retrieval and latency across production deployments!"
            )
            raw_items = [
                (
                    "Adaptive Compute Reasoning Release",
                    "https://openai.com/news/adaptive-reasoning?utm_source=rss",
                    primary_body,
                    now - timedelta(minutes=15),
                ),
                (
                    "Adaptive Compute Reasoning Release (Duplicate URL)",
                    "https://openai.com/news/adaptive-reasoning/",
                    "Duplicate canonical URL variant.",
                    now - timedelta(minutes=14),
                ),
                (
                    "Adaptive Compute Reasoning Release",
                    "https://mirror.example.com/adaptive-reasoning-copy",
                    near_dup_body,
                    now - timedelta(minutes=12),
                ),
                (
                    "Deterministic Agent Evals Guide",
                    "https://openai.com/news/deterministic-evals",
                    "Practical patterns for running deterministic behavioral agent evaluations.",
                    now - timedelta(hours=1),
                ),
            ]
        elif (
            self._state.get("scenario") == "signal_heat"
            and source.url == "https://www.anthropic.com/news/rss.xml"
        ):
            raw_items = [
                (
                    "Anthropic Joins Adaptive Reasoning Benchmark",
                    "https://www.anthropic.com/news/adaptive-reasoning-benchmark",
                    (
                        "Anthropic published independent verification benchmarks evaluating "
                        "adaptive reasoning throughput across multi-step enterprise workflows."
                    ),
                    now - timedelta(minutes=5),
                )
            ]

        candidates: list[FetchedCandidate] = []
        for title, url, body, published_at in raw_items[:max_candidates]:
            canonical = canonicalize_url(url)
            candidates.append(
                FetchedCandidate(
                    source_id=source.id,
                    source_type=source.source_type,
                    source_name=source.name,
                    canonical_url=canonical,
                    url_hash=compute_url_hash(canonical),
                    title=title,
                    raw_content=body,
                    simhash=compute_simhash(f"{title}\n{body}"),
                    published_at=published_at,
                    fetched_at=now,
                )
            )
        return candidates


class _DeterministicE2ECurator:
    """Returns predictable Vietnamese curation summaries without calling live LLM APIs."""

    async def curate(self, candidate: CurationInput) -> CurationResult:
        if "Sparse Routing Transformers" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("transformers", "paper"),
                summary=(
                    "Bài báo trên HF Papers đề xuất cơ chế định tuyến thưa giảm chi phí suy luận."
                ),
                long_summary=(
                    "- Giảm 40% FLOPs trên chuỗi dài.\n- Đã kiểm chứng trên benchmark chuẩn."
                ),
            )
        if "Zero-Copy KV Cache Engine" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("kv-cache", "inference"),
                summary="Cộng đồng Hacker News thảo luận engine KV cache zero-copy cho LLM.",
                long_summary="- Tối ưu bộ nhớ GPU khi phục vụ đồng thời nhiều phiên.",
            )
        if candidate.title == "acme-ai/kv-engine":
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("open-source", "python"),
                summary="Repo Python trending triển khai KV cache hiệu năng cao cho mô hình lớn.",
                long_summary="- Hỗ trợ CUDA và tích hợp trực tiếp với vLLM.",
            )
        if "Tokenization Deep Dive" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("youtube", "tokenizer"),
                summary="Video phân tích cơ chế tokenization và thuật toán BPE cho LLM.",
                long_summary="- Trình bày trực quan qua transcript tự động.",
            )
        if "FlashAttention-4" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("reddit", "kernels"),
                summary="Cộng đồng Reddit thảo luận tối ưu warp cho FlashAttention-4.",
                long_summary="- So sánh băng thông bộ nhớ trên GPU thế hệ mới.",
            )
        if "Minimalist LLM training recipes" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("x-builders", "training"),
                summary="@karpathy chia sẻ công thức huấn luyện LLM tinh gọn và hiệu quả.",
                long_summary="- Tối ưu quy trình tiền huấn luyện với ít tham số hơn.",
            )
        if "Custom RSS" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("custom-rss", "inference"),
                summary="Nguồn RSS tùy chỉnh vừa ghi nhận đột phá tối ưu suy luận.",
                long_summary=None,
            )
        if "Adaptive Compute" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=9,
                tags=("reasoning", "llm"),
                summary="OpenAI công bố cơ chế adaptive compute giúp tăng độ chính xác suy luận.",
                long_summary=(
                    "- Cải thiện độ chính xác trên benchmark kỹ thuật.\n"
                    "- Giảm độ trễ phản hồi trong môi trường thực tế."
                ),
            )
        if "Adaptive Reasoning Benchmark" in candidate.title:
            return CurationResult(
                is_ai_related=True,
                importance_score=8,
                tags=("reasoning", "benchmark"),
                summary="Anthropic tham gia chuẩn đánh giá cơ chế suy luận thích ứng.",
                long_summary="- Đánh giá độc lập cơ chế suy luận mới.",
            )
        return CurationResult(
            is_ai_related=True,
            importance_score=6,
            tags=("evals", "agents"),
            summary="Hướng dẫn xây dựng bộ kiểm thử ổn định cho AI agent theo từng seam.",
            long_summary=None,
        )


class _DeterministicE2EEmbedder:
    """Deterministic embeddings active only when scenario == 'signal_heat'."""

    def __init__(self, state: dict[str, str]) -> None:
        self._state = state

    @property
    def is_enabled(self) -> bool:
        return self._state.get("scenario") == "signal_heat"

    async def embed_article(self, *, summary: str, tags: Sequence[str]) -> list[float] | None:
        _ = tags
        if not self.is_enabled:
            return None
        if summary.startswith("OpenAI công bố cơ chế adaptive compute"):
            return _e2e_unit_vec(0.0)
        if summary.startswith("Anthropic tham gia chuẩn đánh giá"):
            return _e2e_unit_vec(15.0)
        return _e2e_unit_vec(90.0)


def _e2e_mock_transport(request: httpx.Request) -> httpx.Response:
    if str(request.url) == "https://redirect-ssrf.example.com/feed.xml":
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
    return httpx.Response(200, text="<rss/>")


async def _e2e_dns_resolver(hostname: str) -> list[str]:
    if hostname.startswith("internal-dns."):
        return ["10.0.0.5"]
    return ["93.184.216.34"]


def _e2e_multi_source_transport(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    now = datetime.now(UTC)
    now_iso = now.isoformat().replace("+00:00", "Z")
    now_ts = int(now.timestamp())

    if url == "https://huggingface.co/api/daily_papers":
        return httpx.Response(
            200,
            json=[
                {
                    "paper": {
                        "id": "2612.04242",
                        "title": "Sparse Routing Transformers",
                        "summary": (
                            "Efficient sparse routing reduces inference latency across "
                            "long sequences."
                        ),
                        "publishedAt": now_iso,
                        "upvotes": 94,
                        "authors": [{"name": "Alice"}, {"name": "Bob"}],
                    },
                    "numComments": 14,
                },
                {
                    "paper": {
                        "id": "2612.00002",
                        "title": "Low Upvote Paper Filtered Out",
                        "summary": "Below minimum upvotes threshold.",
                        "publishedAt": now_iso,
                        "upvotes": 1,
                    },
                    "numComments": 0,
                },
            ],
        )

    if url == "https://hacker-news.firebaseio.com/v0/topstories.json":
        return httpx.Response(200, json=[99001, 99002])
    if url == "https://hacker-news.firebaseio.com/v0/item/99001.json":
        return httpx.Response(
            200,
            json={
                "id": 99001,
                "type": "story",
                "title": "Show HN: Zero-Copy KV Cache Engine",
                "url": "https://example.com/zero-copy-kv",
                "score": 215,
                "descendants": 64,
                "by": "builder",
                "time": now_ts,
                "kids": [99101],
            },
        )
    if url == "https://hacker-news.firebaseio.com/v0/item/99002.json":
        return httpx.Response(
            200,
            json={
                "id": 99002,
                "type": "story",
                "title": "Low-Signal HN Post Filtered Out",
                "url": "https://example.com/low-signal-hn",
                "score": 12,
                "descendants": 2,
                "by": "noise",
                "time": now_ts,
            },
        )
    if url == "https://hacker-news.firebaseio.com/v0/item/99101.json":
        return httpx.Response(
            200,
            json={
                "id": 99101,
                "type": "comment",
                "by": "syseng",
                "text": "<p>Solid latency reduction under concurrent load.</p>",
            },
        )
    if url == "https://example.com/zero-copy-kv":
        return httpx.Response(
            200,
            text=(
                "<html><body><article><p>Technical walkthrough of zero-copy KV cache "
                "paging.</p></article></body></html>"
            ),
            headers={"Content-Type": "text/html"},
        )

    if url == "https://github.com/trending?since=daily":
        return httpx.Response(
            200,
            text="""
            <html><body>
              <article class="Box-row">
                <h2><a href="/acme-ai/kv-engine">acme-ai / kv-engine</a></h2>
                <p>High-throughput zero-copy KV cache engine for LLM serving.</p>
                <span itemprop="programmingLanguage">Python</span>
                <a href="/acme-ai/kv-engine/stargazers">8,420</a>
                <a href="/acme-ai/kv-engine/forks">610</a>
                <span class="d-inline-block float-sm-right">510 stars today</span>
              </article>
            </body></html>
            """,
        )
    if url == "https://raw.githubusercontent.com/acme-ai/kv-engine/HEAD/README.md":
        return httpx.Response(
            200,
            text="# KV Engine\n\nZero-copy CUDA KV cache library for vLLM and custom runtimes.",
        )

    return httpx.Response(404)


class _ScenarioMultiSourceFetcher:
    """Delegate to a real multi-source fetcher only when `scenario == 'multi_source'`."""

    def __init__(self, state: dict[str, str], inner: object) -> None:
        self._state = state
        self._inner = inner

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        if self._state.get("scenario") != "multi_source":
            return []
        return await self._inner.fetch(source, max_candidates=max_candidates)  # type: ignore[attr-defined, no-any-return]


class _ScenarioPhase15Fetcher:
    """Delegate to Phase 1.5 fetchers only when `scenario == 'phase15'`."""

    def __init__(self, state: dict[str, str], inner: object) -> None:
        self._state = state
        self._inner = inner

    async def fetch(self, source: SourceRecord, *, max_candidates: int) -> list[FetchedCandidate]:
        if self._state.get("scenario") != "phase15":
            return []
        return await self._inner.fetch(source, max_candidates=max_candidates)  # type: ignore[attr-defined, no-any-return]


class _E2EPhase15TranscriptLoader:
    async def fetch_transcript(self, video_id: str) -> TranscriptResult | None:
        if video_id == "yt_e2e_1":
            return TranscriptResult(
                text="Full transcript explaining byte pair encoding and UTF-8 token merges.",
                language="en",
            )
        return None


class _E2EPhase15BrowserFetcher:
    async def fetch_page(
        self,
        url: str,
        *,
        cookies: Sequence[dict[str, object]] | Sequence[object] = (),
        wait_selector: str | None = None,
        scroll_steps: int = 0,
    ) -> BrowserFetchResult:
        _ = (wait_selector, scroll_steps)
        now = datetime.now(UTC)
        now_iso = now.isoformat().replace("+00:00", "Z")
        now_ts = int(now.timestamp())
        if "old.reddit.com/r/MachineLearning" in url:
            old_html = f"""
            <html><body>
              <div class="thing" data-permalink="/r/MachineLearning/comments/e2e/fa4/"
                   data-url="https://example.com/flashattention-4"
                   data-score="412" data-comments-count="55" data-timestamp="{now_ts * 1000}">
                <a class="title">FlashAttention-4 Warp Specialization</a>
                <a class="comments">55 comments</a>
              </div>
            </body></html>
            """
            return BrowserFetchResult(
                url=url,
                final_url=url,
                status_code=200,
                html=old_html,
                text="FlashAttention-4 Warp Specialization",
            )
        if "x.com/karpathy" in url:
            cookie_map = {
                str(c.get("name")): str(c.get("value")) for c in cookies if isinstance(c, dict)
            }
            has_valid_auth = (
                cookie_map.get("auth_token") == "valid-auth"
                and cookie_map.get("ct0") == "valid-ct0"
            )
            if has_valid_auth:
                tweet_html = f"""
                <html><body>
                  <article data-testid="tweet">
                    <a href="/karpathy/status/1900001"><time datetime="{now_iso}"></time></a>
                    <div data-testid="tweetText">Minimalist LLM training recipes published.</div>
                    <button data-testid="retweet">610</button>
                    <button data-testid="like">4.2K</button>
                  </article>
                </body></html>
                """
                return BrowserFetchResult(
                    url=url,
                    final_url=url,
                    status_code=200,
                    html=tweet_html,
                    text="Minimalist LLM training recipes published.",
                )
            return BrowserFetchResult(
                url=url,
                final_url="https://x.com/i/flow/login",
                status_code=200,
                html="<html><body>Sign in to X</body></html>",
                text="Sign in to X",
            )
        return BrowserFetchResult(url=url, final_url=url, status_code=404, html="", text="")

    async def aclose(self) -> None:
        return None


def _e2e_phase15_transport(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    if "youtube.com/feeds/videos.xml" in url and "UCXUPKJO5MZQN11PqgIvyuvQ" in url:
        atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:yt="http://www.youtube.com/xml/schemas/2015"
              xmlns:media="http://search.yahoo.com/mrss/">
          <title>Andrej Karpathy</title>
          <entry>
            <yt:videoId>yt_e2e_1</yt:videoId>
            <title>Tokenization Deep Dive</title>
            <link rel="alternate" href="https://www.youtube.com/watch?v=yt_e2e_1"/>
            <published>{now_iso}</published>
            <media:group>
              <media:description>Walkthrough video.</media:description>
              <media:community><media:statistics views="125400"/></media:community>
            </media:group>
          </entry>
        </feed>"""
        return httpx.Response(200, text=atom_xml)
    if "reddit.com/r/MachineLearning/hot.json" in url:
        return httpx.Response(403, text="Forbidden")
    if "reddit.com/r/LocalLLaMA/hot.json" in url:
        return httpx.Response(200, json={"data": {"children": []}})
    if "youtube.com/feeds/videos.xml" in url:
        return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"></feed>')
    return httpx.Response(404)


class _E2EInteractiveXLogin:
    async def capture(self, *, timeout_seconds: float = 180.0) -> list[dict[str, object]]:
        _ = timeout_seconds
        return [
            {"name": "auth_token", "value": "valid-auth", "domain": ".x.com", "path": "/"},
            {"name": "ct0", "value": "valid-ct0", "domain": ".x.com", "path": "/"},
        ]


def _e2e_b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


class _DeterministicE2EClassifier:
    """Deterministic EmailClassifier fake for Playwright E2E triage and 429 tests."""

    def __init__(self) -> None:
        self.fail_429_remaining = 0

    @property
    def is_configured(self) -> bool:
        return True

    async def classify(self, email: EmailTriageInput) -> TriageResult:
        if self.fail_429_remaining > 0:
            self.fail_429_remaining -= 1
            raise ClassifierRateLimitError(
                "TypeSafe Jev classifier rate-limited request (HTTP 429).",
                retry_after_seconds=120.0,
            )

        subj = email.subject.lower()
        if "interview" in subj:
            return TriageResult(
                tray="needs_reply",
                tray_probs={
                    "needs_reply": 0.82,
                    "updates": 0.12,
                    "promotional": 0.03,
                    "sales": 0.02,
                    "spam": 0.01,
                },
                topic="career",
                urgency=5,
                is_personal=0.92,
                low_confidence=False,
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=320,
            )
        if "checkpoint" in subj or "deadline" in subj:
            return TriageResult(
                tray="needs_reply",
                tray_probs={
                    "needs_reply": 0.52,
                    "updates": 0.42,
                    "promotional": 0.03,
                    "sales": 0.02,
                    "spam": 0.01,
                },
                topic="school",
                urgency=4,
                is_personal=0.88,
                low_confidence=True,
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=250,
            )
        if "digest" in subj or email.has_unsubscribe:
            return TriageResult(
                tray="promotional",
                tray_probs={
                    "needs_reply": 0.04,
                    "updates": 0.14,
                    "promotional": 0.78,
                    "sales": 0.03,
                    "spam": 0.01,
                },
                topic="general",
                urgency=1,
                is_personal=0.05,
                low_confidence=False,
                is_calibrated=True,
                model="typesafe-ai/jev",
                provider="jev",
                input_tokens=280,
            )
        return TriageResult(
            tray="updates",
            tray_probs={
                "needs_reply": 0.05,
                "updates": 0.89,
                "promotional": 0.03,
                "sales": 0.02,
                "spam": 0.01,
            },
            topic="finance"
            if "statement" in subj or "bank" in email.from_email.lower()
            else "general",
            urgency=2,
            is_personal=0.04,
            low_confidence=False,
            is_calibrated=True,
            model="typesafe-ai/jev",
            provider="jev",
            input_tokens=210,
        )


def _seed_fake_gmail_client(client: FakeGmailClient) -> None:
    now = datetime.now(UTC)
    client.profile = GmailProfile(email_address="owner.inbox@gmail.com", history_id="2000")
    client.expire_history_404 = False
    client.sent_thread_ids = {"e2e-thread-init-1"}
    client.inbox_message_ids = ["e2e-init-1", "e2e-init-2"]
    client.new_history_message_ids = ["e2e-new-3"]
    client.new_history_id = "2010"
    client.older_message_ids = ["e2e-old-4"]
    client.messages = {
        "e2e-init-1": {
            "id": "e2e-init-1",
            "threadId": "e2e-thread-init-1",
            "labelIds": ["INBOX", "UNREAD"],
            "internalDate": str(int((now - timedelta(minutes=15)).timestamp() * 1000)),
            "payload": {
                "mimeType": "text/plain",
                "headers": [
                    {"name": "From", "value": "Hiring Team <talent@acme.ai>"},
                    {"name": "Subject", "value": "Staff Engineer Interview Loop"},
                ],
                "body": {
                    "data": _e2e_b64url(
                        "Hi Owner,\n\nAre you available Thursday at 2pm UTC for the final loop?"
                    )
                },
            },
        },
        "e2e-init-2": {
            "id": "e2e-init-2",
            "threadId": "e2e-thread-init-2",
            "labelIds": ["INBOX"],
            "internalDate": str(int((now - timedelta(hours=1)).timestamp() * 1000)),
            "payload": {
                "mimeType": "text/html",
                "headers": [
                    {"name": "From", "value": "Digest Bot <digest@newsletter.example>"},
                    {"name": "Subject", "value": "Weekly AI Engineering Digest"},
                    {"name": "List-Unsubscribe", "value": "<mailto:unsub@newsletter.example>"},
                ],
                "body": {
                    "data": _e2e_b64url(
                        "<html><head><script>window.__emailXss = true;</script></head>"
                        "<body><p>Sanitized HTML-only digest body.</p>"
                        "<img src='https://tracker.invalid/pixel.gif' alt='px'/>"
                        "<p>Read <a href='https://evil.invalid/track'>the release notes</a>.</p>"
                        "</body></html>"
                    )
                },
            },
        },
        "e2e-new-3": {
            "id": "e2e-new-3",
            "threadId": "e2e-thread-new-3",
            "labelIds": ["INBOX", "UNREAD"],
            "internalDate": str(int((now - timedelta(minutes=2)).timestamp() * 1000)),
            "payload": {
                "mimeType": "text/plain",
                "headers": [
                    {"name": "From", "value": "Advisor <advisor@university.edu>"},
                    {"name": "Subject", "value": "Thesis Checkpoint Reminder"},
                ],
                "body": {"data": _e2e_b64url("Please upload your slides before 5pm.")},
            },
        },
        "e2e-old-4": {
            "id": "e2e-old-4",
            "threadId": "e2e-thread-old-4",
            "labelIds": ["INBOX"],
            "internalDate": str(int((now - timedelta(days=3)).timestamp() * 1000)),
            "payload": {
                "mimeType": "text/plain",
                "headers": [
                    {"name": "From", "value": "Bank Alerts <alerts@bank.example>"},
                    {"name": "Subject", "value": "Monthly Statement Ready"},
                ],
                "body": {"data": _e2e_b64url("Your November statement is ready for review.")},
            },
        },
    }


class _ScenarioJobBoardAdapter:
    """Deterministic multi-track Job Scout board adapter for E2E scenarios."""

    def __init__(self, board_name: str, state: dict[str, str]) -> None:
        self._board_name = board_name
        self._state = state

    @property
    def board_name(self) -> str:
        return self._board_name

    async def fetch(self, *, watch: JobWatchRecord, results_limit: int) -> BoardFetchResult:
        _ = results_limit
        now = datetime.now(UTC)
        scenario = self._state.get("jobs_scenario", "baseline")

        if self._board_name == "linkedin":
            candidates = [
                RawJobCandidate(
                    board="linkedin",
                    external_id="e2e-li-ai-1",
                    apply_url="https://vn.linkedin.com/jobs/view/e2e-ai-1",
                    title="Senior AI Engineer",
                    company="Acme AI Vietnam",
                    location_raw="TP.HCM",
                    country="Vietnam",
                    city="Ho Chi Minh City",
                    description_raw=(
                        "<script>window.__jobsXss = true;</script>"
                        '<img src=x onerror="window.__jobsXss=true">'
                        "<p>Build production RAG agents and LLM systems.</p>"
                        "<p>Lương 40 - 60 triệu.</p>"
                    ),
                    posted_at=now - timedelta(hours=2),
                    expires_at=now + timedelta(days=7),
                    source_tags=("Python", "PyTorch", "RAG"),
                ),
            ]
            if scenario == "baseline":
                candidates.append(
                    RawJobCandidate(
                        board="linkedin",
                        external_id="e2e-li-qa-2",
                        apply_url="https://vn.linkedin.com/jobs/view/e2e-qa-2",
                        title="Junior QA Tester",
                        company="Legacy Outsourcing",
                        location_raw="Hanoi",
                        country="Vietnam",
                        city="Hanoi",
                        description_raw="<p>Manual QA testing role closing soon.</p>",
                        posted_at=now - timedelta(days=2),
                        expires_at=now + timedelta(days=1),
                        source_tags=("QA", "Selenium"),
                    )
                )
            return BoardFetchResult(board="linkedin", candidates=tuple(candidates))

        if self._board_name == "indeed":
            return BoardFetchResult(
                board="indeed",
                candidates=(
                    RawJobCandidate(
                        board="indeed",
                        external_id="e2e-in-1",
                        apply_url="https://vn.indeed.com/viewjob?jk=e2e-in-1",
                        title="Remote Backend Engineer",
                        company="Global Systems",
                        location_raw="Remote",
                        country="USA",
                        description_raw="<p>FastAPI &amp; PostgreSQL distributed services.</p>",
                        posted_at=now - timedelta(hours=3),
                        salary_min_amount=3000,
                        salary_max_amount=4500,
                        salary_currency="USD",
                        salary_interval="monthly",
                        is_remote=True,
                        source_tags=("Python", "FastAPI", "PostgreSQL"),
                    ),
                ),
            )

        if self._board_name == "ats":
            anthropic_url = "https://boards.greenhouse.io/anthropic"
            if anthropic_url not in watch.ats_urls:
                return BoardFetchResult(board="ats", candidates=())
            ats_candidates: list[RawJobCandidate] = [
                RawJobCandidate(
                    board="ats",
                    external_id="e2e-gh-rs-2",
                    apply_url="https://boards.greenhouse.io/anthropic/jobs/e2e-rs-2",
                    title="Research Scientist (ATS)",
                    company="Anthropic",
                    location_raw="San Francisco, CA",
                    country="USA",
                    description_raw="<p>Alignment research and frontier evals.</p>",
                    posted_at=now - timedelta(hours=5),
                    salary_min_amount=220_000,
                    salary_max_amount=300_000,
                    salary_currency="USD",
                    salary_interval="yearly",
                    is_remote=False,
                    ats_board_url=anthropic_url,
                    source_tags=("Research", "PyTorch"),
                ),
            ]
            if scenario == "baseline":
                ats_candidates.insert(
                    0,
                    RawJobCandidate(
                        board="ats",
                        external_id="e2e-gh-ai-1",
                        apply_url="https://boards.greenhouse.io/anthropic/jobs/e2e-ai-1",
                        title="Senior AI Engineer",
                        company="Acme AI Vietnam",
                        location_raw="Ho Chi Minh City",
                        country="Vietnam",
                        city="Ho Chi Minh City",
                        description_raw="<p>Direct ATS Senior AI Engineer listing.</p>",
                        posted_at=now - timedelta(hours=2),
                        ats_board_url=anthropic_url,
                        source_tags=("greenhouse", "LLM"),
                    ),
                )
            return BoardFetchResult(
                board="ats",
                candidates=tuple(ats_candidates),
                board_scan_complete=True,
                completed_ats_urls=(anthropic_url,),
            )

        if self._board_name == "topdev":
            return BoardFetchResult(
                board="topdev",
                candidates=(
                    RawJobCandidate(
                        board="topdev",
                        external_id="e2e-td-ai-1",
                        apply_url="https://topdev.vn/detail-jobs/senior-ai-engineer-acme-1",
                        title="Senior AI Engineer",
                        company="Công ty TNHH Acme AI Vietnam",
                        location_raw="Ho Chi Minh",
                        country="Vietnam",
                        city="Ho Chi Minh City",
                        description_raw=(
                            "<script>window.__jobsXss = true;</script>"
                            '<img src=x onerror="window.__jobsXss=true">'
                            "<p>Build production RAG agents and LLM pipelines with LangGraph. "
                            "Lương 40 - 60 triệu.</p>"
                        ),
                        posted_at=now - timedelta(hours=2),
                        salary_min_amount=40_000_000,
                        salary_max_amount=60_000_000,
                        salary_currency="VND",
                        salary_interval="monthly",
                        salary_raw="40 - 60 triệu",
                        source_tags=("LangGraph", "AI"),
                    ),
                ),
            )

        if self._board_name == "vietnamworks":
            return BoardFetchResult(
                board="vietnamworks",
                candidates=(
                    RawJobCandidate(
                        board="vietnamworks",
                        external_id="e2e-vnw-1",
                        apply_url="https://www.vietnamworks.com/ky-su-du-lieu-e2e-1-jv",
                        title="Kỹ sư Dữ liệu (Data Engineer)",
                        company="VNPay Digital",
                        location_raw="TP. Hồ Chí Minh",
                        country="Vietnam",
                        city="Ho Chi Minh City",
                        description_raw=(
                            "<p>Xây dựng hệ thống ETL và kho dữ liệu Spark, Airflow. "
                            "Lương 30 - 50 triệu.</p>"
                        ),
                        posted_at=now - timedelta(hours=4),
                        native_role_category="data",
                        native_work_mode="hybrid",
                        source_tags=("Spark", "Airflow", "SQL"),
                    ),
                ),
            )

        if self._board_name == "itviec":
            return BoardFetchResult(
                board="itviec",
                candidates=(
                    RawJobCandidate(
                        board="itviec",
                        external_id="e2e-itv-1",
                        apply_url="https://itviec.com/it-jobs/devops-cloud-engineer-saigon-e2e",
                        title="DevOps / Cloud Engineer",
                        company="Saigon Cloud Tech",
                        location_raw="Da Nang",
                        country="Vietnam",
                        city="Da Nang",
                        description_raw=(
                            "<p>Kubernetes, Terraform, AWS infrastructure in Da Nang.</p>"
                        ),
                        posted_at=now - timedelta(hours=6),
                        salary_min_amount=2500,
                        salary_max_amount=3500,
                        salary_currency="USD",
                        salary_interval="monthly",
                        native_work_mode="onsite",
                        source_tags=("Kubernetes", "Terraform", "AWS"),
                    ),
                ),
            )

        return BoardFetchResult(board=self._board_name, candidates=())


def _extract_untrusted_json(content: str) -> dict[str, Any]:
    lines = content.splitlines()
    if len(lines) >= 3 and lines[0].startswith("<untrusted_source_data"):
        raw = "\n".join(lines[1:-1])
    else:
        raw = content
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


class _E2ESemanticEmbeddingPort:
    """Deterministic 768-dim embedding stub for E2E in-memory RAG retrieval."""

    @property
    def is_configured(self) -> bool:
        return True

    @property
    def version(self) -> str:
        return "e2e-768"

    async def embed_text(self, text: str) -> list[float] | None:
        angle = float(sum(ord(ch) for ch in text) % 360)
        return _e2e_unit_vec(angle)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for item in texts:
            vec = await self.embed_text(item)
            assert vec is not None
            vectors.append(vec)
        return vectors


class _E2EWebSearchPort:
    """Deterministic Tavily web search stub for public CRAG fallback in E2E."""

    @property
    def is_configured(self) -> bool:
        return True

    async def search(self, *, query: str, max_results: int = 5) -> list[WebSearchHit]:
        del max_results
        return [
            WebSearchHit(
                title="Anthropic Model Context Protocol (MCP) Overview",
                url="https://modelcontextprotocol.io/introduction",
                content=(
                    f"Public web documentation for `{query}`: Model Context Protocol "
                    "standardizes how AI assistants connect to tools and data sources."
                ),
                score=0.92,
                published_date="2026-12-10",
            )
        ]


class _E2EAssistantChatModel:
    """Deterministic tool-calling LLM driving real Wave 1 tools inside `AssistantRuntime`."""

    @property
    def is_configured(self) -> bool:
        return True

    async def complete(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] | None = None,
        temperature: float = 0.1,
    ) -> ChatModelResponse:
        del tools, temperature
        user_idx = -1
        for idx, msg in enumerate(messages):
            content_str = str(msg.get("content", ""))
            if (
                msg.get("role") == "user"
                and not content_str.startswith("<untrusted_source_data")
                and not content_str.startswith("Query rewrite ")
            ):
                user_idx = idx
        turn_msgs = list(messages[user_idx:]) if user_idx >= 0 else list(messages)
        user_text = str(turn_msgs[0].get("content", "")) if turn_msgs else ""
        lower = user_text.lower()

        tool_outputs: dict[str, dict[str, Any]] = {}
        has_tavily_fallback = False
        for msg in turn_msgs[1:]:
            if msg.get("role") == "tool":
                tname = str(msg.get("name", ""))
                tool_outputs[tname] = _extract_untrusted_json(str(msg.get("content", "")))
            elif msg.get("role") in {"user", "system"} and 'tool="tavily_web_search"' in str(
                msg.get("content", "")
            ):
                has_tavily_fallback = True
                tool_outputs["tavily_fallback"] = _extract_untrusted_json(
                    str(msg.get("content", ""))
                )

        if any(k in lower for k in ("tailor", "chỉnh sửa cv", "sửa cv", "tailored cv")):
            if "search_jobs" not in tool_outputs:
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-search-jobs-tailor",
                            name="search_jobs",
                            arguments={"query": "AI", "limit": 5},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            if "tailor_cv_for_job" not in tool_outputs:
                jobs = tool_outputs["search_jobs"].get("jobs", [])
                if not isinstance(jobs, list) or not jobs:
                    return ChatModelResponse(
                        content="Thiếu dữ liệu: chưa tìm thấy job để tạo Tailored CV.",
                        model="e2e-groq-sim",
                    )
                first_id = str(jobs[0].get("id", ""))
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-tailor-cv",
                            name="tailor_cv_for_job",
                            arguments={"posting_id": first_id},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            tcv = tool_outputs["tailor_cv_for_job"].get("tailored_cv", {})
            job_title = tcv.get("job_title", "Target Role") if isinstance(tcv, dict) else "Role"
            diffs = tcv.get("diffs", []) if isinstance(tcv, dict) else []
            return ChatModelResponse(
                content=(
                    f"Đã tạo Tailored CV cho **{job_title}** gồm {len(diffs)} điểm chỉnh sửa "
                    "bám sát Master CV (Master CV giữ nguyên chỉ đọc) [1]."
                ),
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("cv match", "analyze_cv_match", "so khớp cv")) or (
            "cv" in lower and "match" in lower
        ):
            if "search_jobs" not in tool_outputs:
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-search-jobs-match",
                            name="search_jobs",
                            arguments={"query": "AI", "limit": 5},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            if "analyze_cv_match" not in tool_outputs:
                jobs = tool_outputs["search_jobs"].get("jobs", [])
                if not isinstance(jobs, list) or not jobs:
                    return ChatModelResponse(
                        content="Thiếu dữ liệu: chưa tìm thấy job để đối chiếu CV Match.",
                        model="e2e-groq-sim",
                    )
                first_id = str(jobs[0].get("id", ""))
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-cv-match",
                            name="analyze_cv_match",
                            arguments={"posting_id": first_id},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            match_data = tool_outputs["analyze_cv_match"].get("match", {})
            score = match_data.get("overall_score", 0) if isinstance(match_data, dict) else 0
            matched = (
                match_data.get("matched_requirements", []) if isinstance(match_data, dict) else []
            )
            gaps = match_data.get("gaps", []) if isinstance(match_data, dict) else []
            return ChatModelResponse(
                content=(
                    f"Kết quả CV Match đạt **{score}%** với {len(matched)} yêu cầu khớp bằng chứng "
                    f"và {len(gaps)} khoảng trống cần lưu ý (Master CV chỉ đọc) [1]."
                ),
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("bookmark", "lưu job", "lưu việc")):
            if "search_jobs" not in tool_outputs:
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-search-jobs",
                            name="search_jobs",
                            arguments={"query": "AI", "limit": 5},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            if "bookmark_job" not in tool_outputs:
                jobs = tool_outputs["search_jobs"].get("jobs", [])
                if not isinstance(jobs, list) or not jobs:
                    return ChatModelResponse(
                        content="Thiếu dữ liệu: chưa tìm thấy job để bookmark.",
                        model="e2e-groq-sim",
                    )
                first_id = str(jobs[0].get("id", ""))
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-bookmark-job",
                            name="bookmark_job",
                            arguments={"posting_id": first_id},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            job_data = tool_outputs["bookmark_job"].get("job", {})
            title = (
                job_data.get("title", "Selected Job")
                if isinstance(job_data, dict)
                else "Selected Job"
            )
            company = (
                job_data.get("company", "Company") if isinstance(job_data, dict) else "Company"
            )
            return ChatModelResponse(
                content=(
                    f"Đã bookmark job **{title}** tại **{company}** sang trạng thái Saved [1]."
                ),
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("job", "việc", "tuyển")):
            if "search_jobs" not in tool_outputs:
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-jobs",
                            name="search_jobs",
                            arguments={"query": "AI", "limit": 5},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            jobs = tool_outputs["search_jobs"].get("jobs", [])
            if not isinstance(jobs, list) or not jobs:
                return ChatModelResponse(
                    content="Thiếu dữ liệu: chưa có job phù hợp trong hệ thống.",
                    model="e2e-groq-sim",
                )
            first = jobs[0]
            first_title = first.get("title", "AI Role")
            first_company = first.get("company", "Tech")
            return ChatModelResponse(
                content=(
                    f"Tìm thấy {len(jobs)} cơ hội việc làm, nổi bật là "
                    f"**{first_title}** tại **{first_company}** [1]."
                ),
                model="e2e-groq-sim",
            )

        if any(
            k in lower for k in ("cập nhật draft", "update draft", "preview draft", "chỉnh draft")
        ):
            if "create_or_update_email_draft" not in tool_outputs:
                draft_match = re.search(r"(fake-draft-\d+|draft[-_a-zA-Z0-9]+)", user_text)
                draft_id = draft_match.group(1) if draft_match else "draft-1"
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-preview-draft",
                            name="create_or_update_email_draft",
                            arguments={
                                "draft_id": draft_id,
                                "to_emails": ["talent@acme.ai"],
                                "subject": "Re: Staff Engineer Interview Loop (Confirmed)",
                                "body_text": (
                                    "Hello Talent Team,\n\n"
                                    "Thursday at 2pm UTC works great. "
                                    "Looking forward to the final loop.\n\n"
                                    "Best,\nOwner"
                                ),
                                "apply_immediately": False,
                            },
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            res = tool_outputs["create_or_update_email_draft"]
            if res.get("status") == "insufficient_scope":
                return ChatModelResponse(
                    content=str(res.get("message") or "Cần nâng cấp quyền OAuth Gmail."),
                    model="e2e-groq-sim",
                )
            prev = res.get("draft_preview", {})
            did = prev.get("draft_id", "draft-1") if isinstance(prev, dict) else "draft-1"
            return ChatModelResponse(
                content=(
                    f"Đã tạo bản xem trước cập nhật Draft `{did}`. "
                    "Nhấn nút **Áp dụng** bên dưới để ghi thay đổi lên Gmail Draft [1]."
                ),
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("tạo draft", "create draft", "soạn nháp", "viết nháp")):
            if "create_or_update_email_draft" not in tool_outputs:
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-create-draft",
                            name="create_or_update_email_draft",
                            arguments={
                                "to_emails": ["talent@acme.ai"],
                                "subject": "Re: Staff Engineer Interview Loop",
                                "body_text": "Hi Talent Team, thank you for reaching out!",
                                "thread_id": "e2e-w2-th-1",
                            },
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            res = tool_outputs["create_or_update_email_draft"]
            if res.get("status") == "insufficient_scope":
                return ChatModelResponse(
                    content=str(
                        res.get("message")
                        or "Kết nối Gmail hiện tại chỉ có quyền đọc (`gmail.readonly`). "
                        "Vui lòng nhấn Upgrade Gmail OAuth."
                    ),
                    model="e2e-groq-sim",
                )
            draft_obj = res.get("draft", {})
            did = draft_obj.get("draft_id", "draft") if isinstance(draft_obj, dict) else "draft"
            ver = draft_obj.get("version_token", "") if isinstance(draft_obj, dict) else ""
            return ChatModelResponse(
                content=f"Đã tạo Gmail Draft `{did}` (version `{ver[:12]}`) [1].",
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("send_email", "gửi email", "gửi mail", "send draft")):
            if "send_email" not in tool_outputs:
                draft_match = re.search(r"(fake-draft-\d+|draft[-_a-zA-Z0-9]+)", user_text)
                send_args: dict[str, Any] = {
                    "to_emails": ["talent@acme.ai"],
                    "subject": "Re: Staff Engineer Interview Loop (Confirmed)",
                    "body_text": "Thursday at 2pm UTC is confirmed. See you then!",
                    "thread_id": "e2e-w2-th-1",
                }
                if draft_match:
                    send_args["draft_id"] = draft_match.group(1)
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-send-email",
                            name="send_email",
                            arguments=send_args,
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            res = tool_outputs["send_email"]
            if res.get("status") == "ok":
                return ChatModelResponse(
                    content=(
                        f"Đã gửi Email thành công qua Gmail "
                        f"(message `{res.get('gmail_message_id', '')}`) [1]."
                    ),
                    model="e2e-groq-sim",
                )
            if res.get("status") == "rejected":
                return ChatModelResponse(
                    content="Yêu cầu gửi Email đã bị Owner từ chối; chưa có thư nào được gửi.",
                    model="e2e-groq-sim",
                )
            return ChatModelResponse(
                content=str(
                    res.get("error_message") or res.get("message") or "Không thể gửi Email."
                ),
                model="e2e-groq-sim",
            )

        if any(
            k in lower for k in ("label_or_archive", "gắn nhãn", "lưu trữ email", "archive email")
        ):
            if "label_or_archive_email" not in tool_outputs:
                msg_match = re.search(r"(e2e-[a-zA-Z0-9-]+)", user_text)
                target_id = msg_match.group(1) if msg_match else "e2e-w2-msg-1"
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-label-archive",
                            name="label_or_archive_email",
                            arguments={
                                "email_id_or_gmail_id": target_id,
                                "add_labels": ["OmniBrief/Reviewed"],
                                "archive": True,
                            },
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            res = tool_outputs["label_or_archive_email"]
            if res.get("status") == "ok":
                return ChatModelResponse(
                    content=(
                        f"Đã gắn nhãn Gmail và Archive `{res.get('gmail_message_id')}` "
                        f"(audit `{res.get('audit_id')}`; Tray cục bộ giữ nguyên) [1]."
                    ),
                    model="e2e-groq-sim",
                )
            return ChatModelResponse(
                content=str(
                    res.get("message") or res.get("error_message") or "Không thể gắn nhãn."
                ),
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("delete_email", "xóa email", "thùng rác", "trash email")):
            if "delete_email" not in tool_outputs:
                msg_match = re.search(r"(e2e-[a-zA-Z0-9-]+)", user_text)
                target_id = msg_match.group(1) if msg_match else "e2e-w2-msg-2"
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-delete-email",
                            name="delete_email",
                            arguments={
                                "email_id_or_gmail_id": target_id,
                                "reason": "Chuyển email quảng cáo vào Gmail Trash",
                            },
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            res = tool_outputs["delete_email"]
            if res.get("status") == "ok":
                return ChatModelResponse(
                    content=(
                        f"Đã chuyển Email `{res.get('gmail_message_id')}` vào **Gmail Trash** "
                        "(có thể khôi phục trong 30 ngày; không xóa vĩnh viễn) [1]."
                    ),
                    model="e2e-groq-sim",
                )
            return ChatModelResponse(
                content="Yêu cầu chuyển vào Thùng rác đã bị từ chối hoặc chưa thể thực hiện.",
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("email", "mail", "thư", "interview", "hóa đơn", "invoice")):
            if "search_emails" not in tool_outputs:
                if "interview" in lower:
                    q = "interview"
                elif any(x in lower for x in ("hóa đơn", "invoice")):
                    q = "invoice_not_found_xyz"
                else:
                    q = ""
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-emails",
                            name="search_emails",
                            arguments={"query": q, "limit": 5},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            emails = tool_outputs["search_emails"].get("emails", [])
            if not isinstance(emails, list) or not emails:
                return ChatModelResponse(
                    content=(
                        "Thiếu dữ liệu: không tìm thấy email phù hợp trong hộp thư Gmail "
                        "(tìm kiếm web công khai bị chặn cho dữ liệu riêng tư)."
                    ),
                    model="e2e-groq-sim",
                )
            first = emails[0]
            return ChatModelResponse(
                content=(
                    f"Trong hộp thư có email **{first.get('subject', 'Inbox item')}** "
                    f"từ `{first.get('from_email', 'sender')}` [1]."
                ),
                model="e2e-groq-sim",
            )

        if any(k in lower for k in ("anthropic", "mcp", "langgraph")):
            if "rag_search_knowledge" not in tool_outputs and not has_tavily_fallback:
                return ChatModelResponse(
                    content="",
                    tool_calls=(
                        ToolCallRequest(
                            id="e2e-call-rag-public",
                            name="rag_search_knowledge",
                            arguments={"query": user_text, "domains": ["news"]},
                        ),
                    ),
                    model="e2e-groq-sim",
                )
            hits = (
                tool_outputs.get("tavily_fallback", {}).get("evidence", [])
                if has_tavily_fallback
                else []
            )
            if isinstance(hits, list) and hits:
                top_title = str(hits[0].get("title", "Web Result"))
                return ChatModelResponse(
                    content=(
                        f"Theo tìm kiếm web công khai (Tavily fallback), **{top_title}** "
                        "chuẩn hóa cách AI Assistant kết nối với công cụ và nguồn dữ liệu [1]."
                    ),
                    model="e2e-groq-sim",
                )
            return ChatModelResponse(
                content="Thiếu dữ liệu: không tìm thấy thông tin trong RAG hay web.",
                model="e2e-groq-sim",
            )

        if "search_ai_news" not in tool_outputs:
            return ChatModelResponse(
                content="",
                tool_calls=(
                    ToolCallRequest(
                        id="e2e-call-news",
                        name="search_ai_news",
                        arguments={"query": "OpenAI", "limit": 5},
                    ),
                ),
                model="e2e-groq-sim",
            )
        articles = tool_outputs["search_ai_news"].get("articles", [])
        if not isinstance(articles, list) or not articles:
            return ChatModelResponse(
                content="Thiếu dữ liệu: chưa có bài viết AI News nào được đồng bộ.",
                model="e2e-groq-sim",
            )
        top_art = articles[0]
        return ChatModelResponse(
            content=(
                f"Tổng hợp tin AI mới nhất gồm **{top_art.get('title', 'AI Update')}** "
                f"({top_art.get('source_name', 'Source')}) [1]."
            ),
            model="e2e-groq-sim",
        )


class _E2EAssistantRunner:
    """Runs the real LangGraph `AssistantRuntime` wired to E2E facades."""

    def __init__(
        self,
        *,
        owner_email: str,
        chat_repo: InMemoryFallbackChatRepository,
    ) -> None:
        self._owner_email = owner_email
        self._chat_repo = chat_repo
        self._app: FastAPI | None = None
        self._runtime: AssistantRuntime | None = None

    def bind_app(self, app: FastAPI) -> None:
        self._app = app

    def reset(self) -> None:
        self._runtime = None

    def _get_runtime(self) -> AssistantRuntime:
        if self._runtime is not None:
            return self._runtime
        assert self._app is not None
        container = self._app.state.container
        agent_settings = AgentSettings(
            llm_base_url="http://localhost:11434/v1",
            tavily_api_key=None,
            langsmith_tracing=False,
            langsmith_api_key=None,
        )
        tracer = LangSmithTracer(sink=InMemoryTraceSink())
        query_engine = OmniBriefQueryEngine(
            retriever=HybridRagRetriever(
                chunk_store=InMemoryChunkStore(),
                embedding_port=_E2ESemanticEmbeddingPort(),
            ),
            tracer=tracer,
            max_top_k=agent_settings.max_rag_top_k,
        )
        self._runtime = AssistantRuntime(
            settings=agent_settings,
            chat_model=_E2EAssistantChatModel(),
            query_engine=query_engine,
            news_port=FacadeNewsPort(container.news_facade, owner_email=self._owner_email),
            email_port=FacadeEmailReadPort(container.email_facade, owner_email=self._owner_email),
            email_write_port=FacadeEmailWritePort(
                container.email_facade, owner_email=self._owner_email
            ),
            approval_port=RepositoryApprovalPort(self._chat_repo),
            jobs_port=FacadeJobsPort(container.jobs_facade, owner_email=self._owner_email),
            web_search_port=_E2EWebSearchPort(),
            cv_port=FacadeCvPort(container.cv_facade, owner_email=self._owner_email),
            tracer=tracer,
            enable_llm_subnodes=False,
        )
        return self._runtime

    async def stream_turn(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        user_message: str,
    ) -> AsyncIterator[ChatStreamEvent]:
        delegate = InProcessChatAgentRunner(runtime=self._get_runtime())
        async for ev in delegate.stream_turn(
            actor=actor,
            session_id=session_id,
            user_message=user_message,
        ):
            yield ev

    async def resume_approval(
        self,
        *,
        actor: ActorContext,
        session_id: UUID,
        approval_id: UUID,
        decision: Literal["approve", "reject"],
        reason: str = "",
    ) -> dict[str, object]:
        delegate = InProcessChatAgentRunner(runtime=self._get_runtime())
        return await delegate.resume_approval(
            actor=actor,
            session_id=session_id,
            approval_id=approval_id,
            decision=decision,
            reason=reason,
        )


def build_e2e_app() -> object:
    """Construct the E2E app with an isolated in-memory repository and test reset route."""
    repo = InMemoryNewsRepository()
    email_repo = InMemoryEmailRepository()
    job_repo = InMemoryJobRepository()
    chat_repo = InMemoryFallbackChatRepository()
    cv_repo = InMemoryCvRepository()
    email_oauth_client = FakeGmailOAuthClient()
    email_gmail_client = FakeGmailClient()
    e2e_classifier = _DeterministicE2EClassifier()
    _seed_fake_gmail_client(email_gmail_client)
    state = {"scenario": "baseline", "jobs_scenario": "baseline"}
    asyncio.run(repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES))
    probe_client = httpx.AsyncClient(transport=httpx.MockTransport(_e2e_mock_transport))
    multi_source_client = httpx.AsyncClient(
        transport=httpx.MockTransport(_e2e_multi_source_transport)
    )
    phase15_client = httpx.AsyncClient(transport=httpx.MockTransport(_e2e_phase15_transport))
    url_validator = OutboundSourceUrlValidator(
        http_client=probe_client,
        host_resolver=_e2e_dns_resolver,
    )
    settings = make_test_settings(
        env="development",
        dev_auto_login=False,
        news_playwright_enabled=False,
    )
    gmail_oauth_settings = make_test_gmail_oauth_settings(
        client_id="e2e-gmail-client",
        client_secret=SecretStr("e2e-gmail-secret"),
        auth_url="http://127.0.0.1:5174/api/v1/test/email/mock-google-consent",
        redirect_uri="http://127.0.0.1:5174/api/v1/email/oauth/callback",
        frontend_redirect_url="http://127.0.0.1:5174/?tab=emails",
    )
    phase15_secret_box = SecretBox(settings.effective_credential_secret)
    phase15_cred_store = OwnerScraperCredentialStore(
        repository=repo,
        secret_box=phase15_secret_box,
        owner_id=settings.owner_id,
    )
    phase15_browser = _E2EPhase15BrowserFetcher()
    e2e_chat_runner = _E2EAssistantRunner(owner_email=settings.owner_email, chat_repo=chat_repo)

    app = create_app(
        settings=settings,
        llm_settings=make_test_llm_settings(),
        embedding_settings=make_test_embedding_settings(api_key=None),
        gmail_oauth_settings=gmail_oauth_settings,
        db_health=FakeDatabaseHealthChecker(ok=True, pgvector_enabled=True),
        news_repository=repo,
        email_repository=email_repo,
        job_repository=job_repo,
        chat_repository=chat_repo,
        chat_agent_runner=e2e_chat_runner,
        cv_repository=cv_repo,
        job_adapters={
            "linkedin": _ScenarioJobBoardAdapter("linkedin", state),
            "indeed": _ScenarioJobBoardAdapter("indeed", state),
            "ats": _ScenarioJobBoardAdapter("ats", state),
            "topdev": _ScenarioJobBoardAdapter("topdev", state),
            "vietnamworks": _ScenarioJobBoardAdapter("vietnamworks", state),
            "itviec": _ScenarioJobBoardAdapter("itviec", state),
        },
        job_url_validator=lambda url: validate_outbound_url(url, host_resolver=_e2e_dns_resolver),
        gmail_oauth_client=email_oauth_client,
        gmail_client=email_gmail_client,
        email_classifier=e2e_classifier,
        news_fetchers={
            "rss": _DeterministicE2EFetcher(state),
            "hf_papers": _ScenarioMultiSourceFetcher(
                state,
                HfPapersSourceFetcher(
                    http_client=multi_source_client,
                    min_upvotes=settings.news_hf_min_upvotes,
                    host_resolver=_e2e_dns_resolver,
                ),
            ),
            "hacker_news": _ScenarioMultiSourceFetcher(
                state,
                HackerNewsSourceFetcher(
                    http_client=multi_source_client,
                    min_points=settings.news_hn_min_points,
                    min_comments=settings.news_hn_min_comments,
                    host_resolver=_e2e_dns_resolver,
                ),
            ),
            "github_trending": _ScenarioMultiSourceFetcher(
                state,
                GithubTrendingSourceFetcher(
                    http_client=multi_source_client,
                    min_stars=settings.news_github_min_stars,
                    host_resolver=_e2e_dns_resolver,
                ),
            ),
            "youtube": _ScenarioPhase15Fetcher(
                state,
                YoutubeSourceFetcher(
                    http_client=phase15_client,
                    transcript_loader=_E2EPhase15TranscriptLoader(),
                    host_resolver=_e2e_dns_resolver,
                ),
            ),
            "reddit": _ScenarioPhase15Fetcher(
                state,
                RedditSourceFetcher(
                    http_client=phase15_client,
                    min_score=settings.news_reddit_min_score,
                    min_comments=settings.news_reddit_min_comments,
                    host_resolver=_e2e_dns_resolver,
                    browser_fetcher=phase15_browser,
                    credential_store=phase15_cred_store,
                ),
            ),
            "x_kol": _ScenarioPhase15Fetcher(
                state,
                XKolSourceFetcher(
                    browser_fetcher=phase15_browser,
                    credential_store=phase15_cred_store,
                    min_likes=settings.news_x_min_likes,
                    min_reposts=settings.news_x_min_reposts,
                ),
            ),
        },
        news_curator=_DeterministicE2ECurator(),
        news_embedder=_DeterministicE2EEmbedder(state),
        source_url_validator=url_validator,
        interactive_x_login=_E2EInteractiveXLogin(),
    )
    e2e_chat_runner.bind_app(app)

    test_router = APIRouter(prefix="/api/v1/test")

    @test_router.post("/reset")
    async def reset_e2e_state(scenario: str = Query(default="baseline")) -> dict[str, str]:
        state["scenario"] = scenario
        state["jobs_scenario"] = "baseline"
        if app.state.container.email_drainer is not None:
            await app.state.container.email_drainer.shutdown()
        repo.articles.clear()
        repo.embeddings.clear()
        repo.runs.clear()
        repo.sources.clear()
        repo.scraper_credentials.clear()
        email_repo.connections.clear()
        email_repo.emails.clear()
        email_repo.classifications.clear()
        email_repo.corrected_trays.clear()
        email_repo.feedback_events.clear()
        email_repo.triage_states.clear()
        email_repo.sync_runs.clear()
        email_repo.sync_run_ids.clear()
        email_repo.action_audits.clear()
        job_repo.watches.clear()
        job_repo.postings.clear()
        job_repo.sync_runs.clear()
        chat_repo.sessions.clear()
        chat_repo.messages.clear()
        chat_repo.approvals.clear()
        chat_repo._approvals_by_idem.clear()
        cv_repo.master_cvs.clear()
        cv_repo.tailored_cvs.clear()
        e2e_chat_runner.reset()
        e2e_classifier.fail_429_remaining = 0
        _seed_fake_gmail_client(email_gmail_client)
        email_oauth_client.granted_scope = GMAIL_READONLY_SCOPE
        email_oauth_client.exchanged_codes.clear()
        email_oauth_client.refreshed_tokens.clear()
        email_oauth_client.revoked_tokens.clear()
        email_oauth_client.exchange_counter = 0
        email_oauth_client.fail_refresh_invalid_grant = False
        if scenario == "phase15":
            seeds = DEFAULT_NEWS_SOURCES
        elif scenario == "multi_source":
            seeds = (*DEFAULT_AI_RSS_SOURCES, *DEFAULT_MULTI_SOURCE_SEEDS)
        else:
            seeds = DEFAULT_AI_RSS_SOURCES
        await repo.seed_default_sources(seeds)
        return {"status": "reset", "scenario": scenario}

    @test_router.get("/email/mock-google-consent")
    async def mock_google_consent(
        redirect_uri: str = Query(),
        state: str = Query(),
        scope: str = Query(),
        access_type: str = Query(default=""),
        prompt: str = Query(default=""),
        code_challenge_method: str = Query(default=""),
    ) -> RedirectResponse:
        requested_scopes = set(scope.split())
        valid_readonly = requested_scopes == {GMAIL_READONLY_SCOPE}
        valid_write = set(GMAIL_WRITE_SCOPES).issubset(requested_scopes)
        if (
            (not valid_readonly and not valid_write)
            or access_type != "offline"
            or prompt != "consent"
            or code_challenge_method != "S256"
        ):
            raise HTTPException(status_code=400, detail="Invalid OAuth consent parameters.")
        return RedirectResponse(
            url=f"{redirect_uri}?code=e2e-gmail-auth-code&state={state}",
            status_code=302,
        )

    @test_router.post("/email/seed-wave2")
    async def seed_wave2_state() -> dict[str, object]:
        now = datetime.now(UTC)
        email_repo.emails.clear()
        email_repo.classifications.clear()
        email_repo.corrected_trays.clear()
        email_repo.feedback_events.clear()
        email_repo.action_audits.clear()
        email_gmail_client.drafts.clear()
        email_gmail_client.sent_messages.clear()
        email_gmail_client.trashed_message_ids.clear()
        email_gmail_client.message_labels.clear()
        email_gmail_client._draft_counter = 0
        email_gmail_client._sent_counter = 0

        email_oauth_client.granted_scope = GMAIL_READONLY_SCOPE
        email_repo.connections[DEFAULT_TEST_OWNER_ID] = EmailConnectionRecord(
            id=uuid4(),
            owner_id=DEFAULT_TEST_OWNER_ID,
            gmail_address="owner.inbox@gmail.com",
            status="connected",
            encrypted_tokens="e2e-encrypted-readonly",
            scopes=GMAIL_READONLY_SCOPE,
            last_history_id="3000",
            last_synced_at=now,
            last_error=None,
            created_at=now,
            updated_at=now,
        )

        msg1_id = uuid4()
        msg2_id = uuid4()
        email_repo.emails[msg1_id] = EmailSummaryRecord(
            id=msg1_id,
            owner_id=DEFAULT_TEST_OWNER_ID,
            gmail_message_id="e2e-w2-msg-1",
            thread_id="e2e-w2-th-1",
            from_name="Talent Team",
            from_email="talent@acme.ai",
            from_domain="acme.ai",
            subject="Staff Engineer Interview Loop",
            snippet="Are you free Thursday at 2pm UTC for the final loop?",
            body_clean="Are you free Thursday at 2pm UTC for the final loop?",
            received_at=now - timedelta(minutes=15),
            is_read=False,
            tray="needs_reply",
            topic="career",
            urgency=5,
            is_handled=False,
            has_unsubscribe=False,
            is_reply_to_me=True,
            gmail_is_unread=True,
            synced_at=now,
        )
        email_repo.emails[msg2_id] = EmailSummaryRecord(
            id=msg2_id,
            owner_id=DEFAULT_TEST_OWNER_ID,
            gmail_message_id="e2e-w2-msg-2",
            thread_id="e2e-w2-th-2",
            from_name="Deals Shop",
            from_email="deals@shop.example",
            from_domain="shop.example",
            subject="Flash Sale 70% Off",
            snippet="Limited weekend sale coupon inside.",
            body_clean="Limited weekend sale coupon inside.",
            received_at=now - timedelta(minutes=30),
            is_read=False,
            tray="promotional",
            topic="general",
            urgency=1,
            is_handled=False,
            has_unsubscribe=True,
            is_reply_to_me=False,
            gmail_is_unread=True,
            synced_at=now,
        )
        email_gmail_client.messages["e2e-w2-msg-1"] = {
            "id": "e2e-w2-msg-1",
            "threadId": "e2e-w2-th-1",
            "labelIds": ["INBOX", "UNREAD"],
        }
        email_gmail_client.messages["e2e-w2-msg-2"] = {
            "id": "e2e-w2-msg-2",
            "threadId": "e2e-w2-th-2",
            "labelIds": ["INBOX", "CATEGORY_PROMOTIONS"],
        }
        email_gmail_client.message_labels["e2e-w2-msg-1"] = {"INBOX", "UNREAD"}
        email_gmail_client.message_labels["e2e-w2-msg-2"] = {"INBOX", "CATEGORY_PROMOTIONS"}
        return {
            "msg1_id": str(msg1_id),
            "msg2_id": str(msg2_id),
            "gmail_msg1_id": "e2e-w2-msg-1",
            "gmail_msg2_id": "e2e-w2-msg-2",
        }

    @test_router.get("/email/wave2-state")
    async def get_wave2_state() -> dict[str, object]:
        msg1 = next(
            (
                item
                for item in email_repo.emails.values()
                if item.gmail_message_id == "e2e-w2-msg-1"
            ),
            None,
        )
        return {
            "drafts": {
                k: {
                    "draft_id": v.draft_id,
                    "subject": v.subject,
                    "body_text": v.body_text,
                    "version_token": v.version_token,
                }
                for k, v in email_gmail_client.drafts.items()
            },
            "sent_count": len(email_gmail_client.sent_messages),
            "sent_ids": [m.gmail_message_id for m in email_gmail_client.sent_messages],
            "trashed_ids": list(email_gmail_client.trashed_message_ids),
            "msg1_labels": sorted(email_gmail_client.message_labels.get("e2e-w2-msg-1", set())),
            "msg1_local_tray": msg1.tray if msg1 else None,
            "msg2_labels": sorted(email_gmail_client.message_labels.get("e2e-w2-msg-2", set())),
            "audit_actions": [item.action_type for item in email_repo.action_audits],
        }

    @test_router.post("/email/set-needs-reauth")
    async def set_email_needs_reauth() -> dict[str, object]:
        email_id = uuid4()
        email_repo.emails[email_id] = EmailSummaryRecord(
            id=email_id,
            owner_id=DEFAULT_TEST_OWNER_ID,
            gmail_message_id="e2e-msg-1",
            thread_id="e2e-thread-1",
            from_name="Recruiter",
            from_email="recruiter@example.com",
            from_domain="example.com",
            subject="Interview invitation for Staff Engineer",
            snippet="Can we meet Thursday?",
            body_clean="Can we meet Thursday?",
            received_at=datetime.now(UTC),
            is_read=False,
            tray="needs_reply",
            topic="career",
            urgency=5,
            is_handled=False,
        )
        await email_repo.update_connection_status(
            owner_id=DEFAULT_TEST_OWNER_ID,
            status="needs_reauth",
            last_error=(
                "Gmail authorization expired or was revoked. "
                "Reconnect Gmail to resume background sync."
            ),
        )
        return {"status": "needs_reauth", "email_count": len(email_repo.emails)}

    @test_router.get("/email/state")
    async def get_email_test_state() -> dict[str, object]:
        conn = email_repo.connections.get(DEFAULT_TEST_OWNER_ID)
        return {
            "status": conn.status if conn is not None else "disconnected",
            "email_count": len(email_repo.emails),
            "revoked_count": len(email_oauth_client.revoked_tokens),
        }

    @test_router.post("/email/seed-pending-triage")
    async def seed_pending_triage() -> dict[str, object]:
        if app.state.container.email_drainer is not None:
            await app.state.container.email_drainer.shutdown()
        now = datetime.now(UTC)
        email_repo.emails.clear()
        email_repo.classifications.clear()
        email_repo.corrected_trays.clear()
        email_repo.feedback_events.clear()
        email_repo.triage_states.clear()
        e2e_classifier.fail_429_remaining = 0
        email_repo.connections[DEFAULT_TEST_OWNER_ID] = EmailConnectionRecord(
            id=uuid4(),
            owner_id=DEFAULT_TEST_OWNER_ID,
            gmail_address="owner.inbox@gmail.com",
            status="connected",
            encrypted_tokens="e2e-encrypted",
            scopes=GMAIL_READONLY_SCOPE,
            last_history_id="2000",
            last_synced_at=now,
            last_error=None,
            created_at=now,
            updated_at=now,
        )
        pending_items = [
            (
                "e2e-pending-1",
                "e2e-p-th-1",
                "Talent Team",
                "talent@acme.ai",
                "acme.ai",
                "Staff Engineer Interview Loop",
                "Please pick a slot on Calendly.",
                False,
                True,
                now - timedelta(minutes=5),
            ),
            (
                "e2e-pending-2",
                "e2e-p-th-2",
                "Advisor",
                "advisor@university.edu",
                "university.edu",
                "Thesis Checkpoint Reminder",
                "Upload your checkpoint slides by 5pm.",
                False,
                False,
                now - timedelta(minutes=15),
            ),
            (
                "e2e-pending-3",
                "e2e-p-th-3",
                "Bank Alerts",
                "alerts@bank.example",
                "bank.example",
                "Monthly Statement Ready",
                "Your November statement is ready.",
                False,
                False,
                now - timedelta(minutes=30),
            ),
        ]
        for msg_id, th_id, fn, fe, fd, subj, body, unsub, reply_me, ts in pending_items:
            eid = uuid4()
            email_repo.emails[eid] = EmailSummaryRecord(
                id=eid,
                owner_id=DEFAULT_TEST_OWNER_ID,
                gmail_message_id=msg_id,
                thread_id=th_id,
                from_name=fn,
                from_email=fe,
                from_domain=fd,
                subject=subj,
                snippet=body,
                body_clean=body,
                received_at=ts,
                is_read=False,
                tray=None,
                topic=None,
                urgency=None,
                is_handled=False,
                has_unsubscribe=unsub,
                is_reply_to_me=reply_me,
                gmail_is_unread=True,
                synced_at=now,
            )
        return {"pending": len(email_repo.emails)}

    @test_router.post("/email/set-triage-rate-limit")
    async def set_email_triage_rate_limit(remaining: int = Query(default=1)) -> dict[str, object]:
        e2e_classifier.fail_429_remaining = max(0, remaining)
        return {"fail_429_remaining": e2e_classifier.fail_429_remaining}

    @test_router.post("/email/set-triage-active")
    async def set_email_triage_active() -> dict[str, object]:
        now = datetime.now(UTC)
        email_repo.triage_states[DEFAULT_TEST_OWNER_ID] = EmailTriageStateRecord(
            owner_id=DEFAULT_TEST_OWNER_ID,
            active=True,
            rate_limited=False,
            next_retry_at=None,
            last_tick_at=now,
            run_started_at=now,
            run_finished_at=None,
            run_classified=1,
            run_failed=0,
            run_total=3,
            run_input_tokens=320,
            last_error=None,
            updated_at=now,
        )
        return {"active": True, "run_classified": 1, "run_total": 3}

    @test_router.post("/email/seed-tray-board")
    async def seed_tray_board() -> dict[str, object]:
        if app.state.container.email_drainer is not None:
            await app.state.container.email_drainer.shutdown()
        now = datetime.now(UTC)
        email_repo.emails.clear()
        email_repo.classifications.clear()
        email_repo.corrected_trays.clear()
        email_repo.feedback_events.clear()
        email_repo.triage_states.clear()
        email_repo.connections[DEFAULT_TEST_OWNER_ID] = EmailConnectionRecord(
            id=uuid4(),
            owner_id=DEFAULT_TEST_OWNER_ID,
            gmail_address="owner.inbox@gmail.com",
            status="connected",
            encrypted_tokens="e2e-encrypted",
            scopes=GMAIL_READONLY_SCOPE,
            last_history_id="2000",
            last_synced_at=now,
            last_error=None,
            created_at=now,
            updated_at=now,
        )

        board_specs: list[
            tuple[
                str,
                str,
                str,
                str,
                str,
                str,
                str,
                datetime,
                bool,
                bool,
                bool,
                TrayName,
                TopicName,
                int,
                float,
                bool,
                dict[str, float],
            ]
        ] = [
            (
                "e2e-tb-1",
                "e2e-tb-th-1",
                "Talent Team",
                "talent@acme.ai",
                "acme.ai",
                "Staff Engineer Interview Loop",
                "Are you free Thursday at 2pm UTC for the final loop?",
                now - timedelta(minutes=40),
                False,
                True,
                False,
                "needs_reply",
                "career",
                5,
                0.92,
                False,
                {
                    "needs_reply": 0.84,
                    "updates": 0.11,
                    "promotional": 0.03,
                    "sales": 0.01,
                    "spam": 0.01,
                },
            ),
            (
                "e2e-tb-2",
                "e2e-tb-th-2",
                "Advisor",
                "advisor@university.edu",
                "university.edu",
                "Thesis Checkpoint Deadline",
                "Please upload your checkpoint slides before 5pm UTC.",
                now - timedelta(minutes=25),
                False,
                False,
                False,
                "needs_reply",
                "school",
                4,
                0.88,
                True,
                {
                    "needs_reply": 0.52,
                    "updates": 0.42,
                    "promotional": 0.03,
                    "sales": 0.02,
                    "spam": 0.01,
                },
            ),
            (
                "e2e-tb-3",
                "e2e-tb-th-3",
                "Alex Rivera",
                "alex@example.com",
                "example.com",
                "Quick Coffee Sync Follow-up",
                "Let me know when works next week.",
                now - timedelta(minutes=5),
                False,
                True,
                False,
                "needs_reply",
                "general",
                2,
                0.78,
                False,
                {
                    "needs_reply": 0.74,
                    "updates": 0.20,
                    "promotional": 0.03,
                    "sales": 0.02,
                    "spam": 0.01,
                },
            ),
            (
                "e2e-tb-4",
                "e2e-tb-th-4",
                "Bank Alerts",
                "alerts@bank.example",
                "bank.example",
                "Monthly Bank Statement",
                "Your November statement is ready for review.",
                now - timedelta(minutes=10),
                False,
                False,
                True,
                "updates",
                "finance",
                2,
                0.08,
                False,
                {
                    "needs_reply": 0.06,
                    "updates": 0.88,
                    "promotional": 0.03,
                    "sales": 0.02,
                    "spam": 0.01,
                },
            ),
            (
                "e2e-tb-5",
                "e2e-tb-th-5",
                "Digest Bot",
                "digest@newsletter.example",
                "newsletter.example",
                "Weekly AI Digest",
                "Top open-source model releases this week.",
                now - timedelta(minutes=15),
                True,
                False,
                True,
                "promotional",
                "general",
                1,
                0.05,
                False,
                {
                    "needs_reply": 0.03,
                    "updates": 0.12,
                    "promotional": 0.81,
                    "sales": 0.03,
                    "spam": 0.01,
                },
            ),
            (
                "e2e-tb-6",
                "e2e-tb-th-6",
                "Agency Outreach",
                "sales@agency.invalid",
                "agency.invalid",
                "Cold Recruiter Agency Pitch",
                "Can we schedule 15 minutes to discuss staffing?",
                now - timedelta(minutes=20),
                False,
                False,
                True,
                "sales",
                "career",
                1,
                0.12,
                False,
                {
                    "needs_reply": 0.08,
                    "updates": 0.07,
                    "promotional": 0.10,
                    "sales": 0.72,
                    "spam": 0.03,
                },
            ),
        ]

        await email_repo.upsert_emails(
            owner_id=DEFAULT_TEST_OWNER_ID,
            emails=[
                UpsertEmailData(
                    gmail_message_id=msg_id,
                    thread_id=th_id,
                    from_name=fn,
                    from_email=fe,
                    from_domain=fd,
                    subject=subj,
                    snippet=body,
                    body_clean=body,
                    received_at=ts,
                    has_unsubscribe=unsub,
                    is_reply_to_me=reply_me,
                    gmail_is_unread=not is_read,
                    synced_at=now,
                )
                for (
                    msg_id,
                    th_id,
                    fn,
                    fe,
                    fd,
                    subj,
                    body,
                    ts,
                    unsub,
                    reply_me,
                    is_read,
                    _,
                    _,
                    _,
                    _,
                    _,
                    _,
                ) in board_specs
            ],
        )
        by_msg = {rec.gmail_message_id: rec.id for rec in email_repo.emails.values()}
        for (
            msg_id,
            _,
            _,
            _,
            _,
            _,
            _,
            _,
            _,
            _,
            is_read,
            tray,
            topic,
            urgency,
            is_personal,
            low_conf,
            probs,
        ) in board_specs:
            eid = by_msg[msg_id]
            if is_read:
                await email_repo.set_email_read(
                    owner_id=DEFAULT_TEST_OWNER_ID,
                    email_id=eid,
                    is_read=True,
                )
            await email_repo.save_email_classification(
                owner_id=DEFAULT_TEST_OWNER_ID,
                email_id=eid,
                result=TriageResult(
                    tray=tray,
                    tray_probs=probs,
                    topic=topic,
                    urgency=urgency,
                    is_personal=is_personal,
                    low_confidence=low_conf,
                    is_calibrated=True,
                    model="typesafe-ai/jev",
                    provider="jev",
                    input_tokens=250,
                ),
                classified_at=now,
            )

        return {"seeded": len(board_specs)}

    @test_router.post("/start-background-sync")
    async def start_background_sync() -> dict[str, str]:
        run = IngestionRunRecord(
            id=uuid4(),
            trigger_type="scheduled",
            status="running",
            fetched_count=0,
            deduplicated_count=0,
            curated_count=0,
            dropped_count=0,
            failed_count=0,
            error_summary=None,
            started_at=datetime.now(UTC),
            finished_at=None,
        )
        repo.runs.append(run)
        return {"run_id": str(run.id)}

    @test_router.post("/complete-active-sync")
    async def complete_active_sync() -> dict[str, str]:
        now = datetime.now(UTC)
        openai_src = next(
            (src for src in repo.sources.values() if src.name == "OpenAI News"),
            next(iter(repo.sources.values())),
        )
        scheduled_url = "https://openai.com/news/scheduled-background-sync"
        article = ArticleRecord(
            id=uuid4(),
            source_id=openai_src.id,
            source_type=openai_src.source_type,
            source_name=openai_src.name,
            canonical_url=scheduled_url,
            url_hash=compute_url_hash(scheduled_url),
            simhash=compute_simhash("Scheduled Background Sync Article"),
            title="Scheduled Background Sync Article",
            raw_content="Automated 3-hour scheduler collected and curated this article.",
            summary="Lịch đồng bộ tự động 3 giờ vừa cập nhật bài viết mới.",
            long_summary="- Đồng bộ định kỳ không trùng lặp.",
            tags=("scheduler", "automation"),
            importance_score=9,
            signal_heat_count=1,
            related_sources_json=(),
            metadata_json={},
            published_at=now,
            fetched_at=now,
        )
        repo.articles[article.id] = article

        active_run = next((r for r in reversed(repo.runs) if r.status == "running"), None)
        if active_run is not None:
            completed = await repo.complete_ingestion_run(
                active_run.id,
                fetched_count=1,
                deduplicated_count=0,
                curated_count=1,
                dropped_count=0,
                failed_count=0,
            )
            return {"run_id": str(completed.id), "article_id": str(article.id)}
        return {"run_id": "", "article_id": str(article.id)}

    @test_router.post("/seed-retention")
    async def seed_retention_articles() -> dict[str, str]:
        now = datetime.now(UTC)
        openai_src = next(
            (src for src in repo.sources.values() if src.name == "OpenAI News"),
            next(iter(repo.sources.values())),
        )
        kept_ts = now - timedelta(days=179)
        expired_ts = now - timedelta(days=181)
        kept_url = "https://openai.com/news/retention-179d"
        expired_url = "https://openai.com/news/retention-181d"

        kept = ArticleRecord(
            id=uuid4(),
            source_id=openai_src.id,
            source_type=openai_src.source_type,
            source_name=openai_src.name,
            canonical_url=kept_url,
            url_hash=compute_url_hash(kept_url),
            simhash=compute_simhash("Retained 179-Day History Article"),
            title="Retained 179-Day History Article",
            raw_content="Historical content retained within the 180-day window.",
            summary="Bài viết 179 ngày vẫn được lưu giữ.",
            long_summary=None,
            tags=("retention",),
            importance_score=7,
            signal_heat_count=1,
            related_sources_json=(),
            metadata_json={},
            published_at=kept_ts,
            fetched_at=kept_ts,
        )
        expired = ArticleRecord(
            id=uuid4(),
            source_id=openai_src.id,
            source_type=openai_src.source_type,
            source_name=openai_src.name,
            canonical_url=expired_url,
            url_hash=compute_url_hash(expired_url),
            simhash=compute_simhash("Expired 181-Day History Article"),
            title="Expired 181-Day History Article",
            raw_content="Expired content older than 180 days.",
            summary="Bài viết 181 ngày cần được dọn dẹp.",
            long_summary=None,
            tags=("retention",),
            importance_score=7,
            signal_heat_count=1,
            related_sources_json=(),
            metadata_json={},
            published_at=expired_ts,
            fetched_at=expired_ts,
        )
        repo.articles[kept.id] = kept
        repo.articles[expired.id] = expired
        return {"kept_id": str(kept.id), "expired_id": str(expired.id)}

    @test_router.post("/seed-ticket-03")
    async def seed_ticket_03_state() -> dict[str, object]:
        state["scenario"] = "baseline"
        repo.articles.clear()
        repo.embeddings.clear()
        repo.runs.clear()
        repo.sources.clear()
        await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)

        by_name = {src.name: src for src in repo.sources.values()}
        openai_src = by_name["OpenAI News"]
        simon_src = by_name["Simon Willison's Weblog"]
        bair_src = by_name["BAIR Blog"]

        owner_tz = ZoneInfo("Asia/Ho_Chi_Minh")
        now_utc = datetime.now(UTC)
        today_local = now_utc.astimezone(owner_tz).date()
        yesterday_local = today_local - timedelta(days=1)
        today_start_utc = datetime.combine(today_local, time.min, tzinfo=owner_tz).astimezone(UTC)
        today_noon_utc = datetime.combine(today_local, time(12, 0), tzinfo=owner_tz).astimezone(UTC)
        if now_utc >= today_noon_utc:
            art1_published_at = today_noon_utc
            art2_published_at = today_noon_utc - timedelta(hours=2)
        else:
            art1_published_at = max(
                today_start_utc + timedelta(seconds=10),
                now_utc - timedelta(seconds=30),
            )
            art2_published_at = today_start_utc + timedelta(seconds=5)
        yesterday_noon_utc = datetime.combine(
            yesterday_local, time(12, 0), tzinfo=owner_tz
        ).astimezone(UTC)

        seeded = [
            ArticleRecord(
                id=uuid4(),
                source_id=openai_src.id,
                source_type=openai_src.source_type,
                source_name=openai_src.name,
                canonical_url="https://openai.com/news/adaptive-compute-e2e",
                url_hash=compute_url_hash("https://openai.com/news/adaptive-compute-e2e"),
                simhash=compute_simhash("Adaptive Compute Reasoning Release"),
                title="Adaptive Compute Reasoning Release",
                raw_content=(
                    "<script>window.__xssTriggered = true;</script>"
                    "<p>Full extracted technical analysis of adaptive compute kernels across "
                    "long-context coding benchmarks.</p>"
                    "<p>Second verified paragraph with 2 &lt; 3 math notation.</p>"
                ),
                summary="OpenAI công bố cơ chế adaptive compute giúp tăng độ chính xác suy luận.",
                long_summary=(
                    "- Cải thiện độ chính xác trên benchmark kỹ thuật.\n"
                    "- Giảm độ trễ phản hồi trong môi trường thực tế."
                ),
                tags=("reasoning", "llm"),
                importance_score=9,
                signal_heat_count=2,
                related_sources_json=(
                    {
                        "source_name": "Ars Technica AI",
                        "canonical_url": "https://arstechnica.com/ai/adaptive-reasoning",
                    },
                ),
                metadata_json={},
                published_at=art1_published_at,
                fetched_at=art1_published_at,
            ),
            ArticleRecord(
                id=uuid4(),
                source_id=simon_src.id,
                source_type=simon_src.source_type,
                source_name=simon_src.name,
                canonical_url="https://simonwillison.net/e2e/deterministic-evals",
                url_hash=compute_url_hash("https://simonwillison.net/e2e/deterministic-evals"),
                simhash=compute_simhash("Deterministic Agent Evals Guide"),
                title="Deterministic Agent Evals Guide",
                raw_content=(
                    "Detailed engineering walkthrough on deterministic agent evaluation suites."
                ),
                summary="Hướng dẫn xây dựng bộ kiểm thử ổn định cho AI agent theo từng seam.",
                long_summary=(
                    "- Tách external boundary bằng deterministic fake.\n"
                    "- Đo hành vi đầu cuối thay vì mock chi tiết nội bộ."
                ),
                tags=("evals", "agents"),
                importance_score=7,
                signal_heat_count=1,
                related_sources_json=(),
                metadata_json={},
                published_at=art2_published_at,
                fetched_at=art1_published_at,
            ),
            ArticleRecord(
                id=uuid4(),
                source_id=bair_src.id,
                source_type=bair_src.source_type,
                source_name=bair_src.name,
                canonical_url="https://bair.berkeley.edu/blog/sparse-attention-e2e",
                url_hash=compute_url_hash("https://bair.berkeley.edu/blog/sparse-attention-e2e"),
                simhash=compute_simhash("Sparse Attention Kernel Benchmarks"),
                title="Sparse Attention Kernel Benchmarks",
                raw_content=(
                    "Full benchmark notes from BAIR comparing sparse attention latency across GPUs."
                ),
                summary="Nhóm BAIR công bố benchmark kernel attention thưa giúp giảm bộ nhớ GPU.",
                long_summary=(
                    "- Giảm 45% mức dùng VRAM trên chuỗi dài.\n"
                    "- Tương thích trực tiếp với PyTorch compiler."
                ),
                tags=("kernels", "attention"),
                importance_score=8,
                signal_heat_count=1,
                related_sources_json=(),
                metadata_json={},
                published_at=yesterday_noon_utc,
                fetched_at=yesterday_noon_utc,
            ),
        ]
        for art in seeded:
            repo.articles[art.id] = art

        return {
            "status": "seeded",
            "today": today_local.isoformat(),
            "yesterday": yesterday_local.isoformat(),
        }

    @test_router.post("/seed-layout-overflow")
    async def seed_layout_overflow() -> dict[str, int]:
        if app.state.container.email_drainer is not None:
            await app.state.container.email_drainer.shutdown()
        repo.articles.clear()
        repo.embeddings.clear()
        repo.runs.clear()
        repo.sources.clear()
        await repo.seed_default_sources(DEFAULT_AI_RSS_SOURCES)

        by_name = {src.name: src for src in repo.sources.values()}
        openai_src = by_name["OpenAI News"]
        now = datetime.now(UTC)

        article_count = 25
        for idx in range(article_count):
            url = f"https://openai.com/news/layout-overflow-{idx + 1}"
            ts = now - timedelta(minutes=idx + 1)
            article = ArticleRecord(
                id=uuid4(),
                source_id=openai_src.id,
                source_type=openai_src.source_type,
                source_name=openai_src.name,
                canonical_url=url,
                url_hash=compute_url_hash(url),
                simhash=compute_simhash(f"Overflow Brief Article {idx + 1}"),
                title=f"Overflow Brief Article {idx + 1}: Long-Horizon Systems Benchmark",
                raw_content=f"Detailed benchmark notes for overflow article {idx + 1}.",
                summary=f"Tóm tắt bài viết số {idx + 1} về tối ưu hệ thống AI.",
                long_summary=f"- Điểm nhấn 1 cho bài {idx + 1}.\n- Điểm nhấn 2 cho bài {idx + 1}.",
                tags=("systems", "benchmark"),
                importance_score=8,
                signal_heat_count=1,
                related_sources_json=(),
                metadata_json={},
                published_at=ts,
                fetched_at=ts,
            )
            repo.articles[article.id] = article

        email_repo.emails.clear()
        email_repo.classifications.clear()
        email_repo.corrected_trays.clear()
        email_repo.feedback_events.clear()
        email_repo.triage_states.clear()
        email_repo.connections[DEFAULT_TEST_OWNER_ID] = EmailConnectionRecord(
            id=uuid4(),
            owner_id=DEFAULT_TEST_OWNER_ID,
            gmail_address="owner.inbox@gmail.com",
            status="connected",
            encrypted_tokens="e2e-encrypted",
            scopes=GMAIL_READONLY_SCOPE,
            last_history_id="3000",
            last_synced_at=now,
            last_error=None,
            created_at=now,
            updated_at=now,
        )

        email_count = 25
        upsert_rows: list[UpsertEmailData] = []
        for idx in range(email_count):
            ts = now - timedelta(minutes=idx + 1)
            upsert_rows.append(
                UpsertEmailData(
                    gmail_message_id=f"e2e-ovf-{idx + 1}",
                    thread_id=f"e2e-ovf-th-{idx + 1}",
                    from_name=f"Sender {idx + 1}",
                    from_email=f"sender{idx + 1}@example.com",
                    from_domain="example.com",
                    subject=f"Overflow Email Subject {idx + 1}",
                    snippet=f"Preview snippet for overflow email number {idx + 1}.",
                    body_clean=f"Sanitized plain-text body for overflow email number {idx + 1}.",
                    received_at=ts,
                    has_unsubscribe=idx % 3 == 0,
                    is_reply_to_me=idx % 4 == 0,
                    gmail_is_unread=idx < 10,
                    synced_at=now,
                )
            )
        await email_repo.upsert_emails(owner_id=DEFAULT_TEST_OWNER_ID, emails=upsert_rows)
        for idx, rec in enumerate(email_repo.emails.values()):
            tray: TrayName = "needs_reply" if idx % 2 == 0 else "updates"
            topic: TopicName = "career" if idx % 2 == 0 else "finance"
            await email_repo.save_email_classification(
                owner_id=DEFAULT_TEST_OWNER_ID,
                email_id=rec.id,
                result=TriageResult(
                    tray=tray,
                    tray_probs={tray: 0.85, "promotional": 0.1, "updates": 0.05},
                    topic=topic,
                    urgency=4 if idx < 3 else 2,
                    is_personal=0.8,
                    low_confidence=False,
                    is_calibrated=True,
                    model="typesafe-ai/jev",
                    provider="jev",
                    input_tokens=200,
                ),
                classified_at=now,
            )

        return {"articles": article_count, "emails": email_count}

    @test_router.post("/jobs/prepare-followup-prune")
    async def prepare_jobs_followup_prune() -> dict[str, object]:
        state["jobs_scenario"] = "followup"
        past_ts = datetime.now(UTC) - timedelta(hours=2)
        expired_titles: list[str] = []
        for posting_id, posting in list(job_repo.postings.items()):
            if posting.title == "Junior QA Tester":
                job_repo.postings[posting_id] = replace(posting, expires_at=past_ts)
                expired_titles.append(posting.title)
        return {"jobs_scenario": "followup", "expired_titles": expired_titles}

    app.include_router(test_router)
    return app


def main() -> None:
    app = build_e2e_app()
    uvicorn.run(
        app,  # type: ignore[arg-type]
        host="127.0.0.1",
        port=8123,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
