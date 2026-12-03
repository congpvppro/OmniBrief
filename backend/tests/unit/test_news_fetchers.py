"""Unit tests for HF Daily Papers, Hacker News (gated), and GitHub Trending fetchers."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from app.modules.news.fetchers.github_trending import GithubTrendingSourceFetcher
from app.modules.news.fetchers.hacker_news import HackerNewsSourceFetcher
from app.modules.news.fetchers.hf_papers import HfPapersSourceFetcher
from app.modules.news.fetchers.rss import SourceFetchError
from app.modules.news.ports import SourceRecord


async def _public_dns(_hostname: str) -> list[str]:
    return ["93.184.216.34"]


def _make_source(name: str, source_type: str, url: str, category: str) -> SourceRecord:
    return SourceRecord(
        id=uuid4(),
        name=name,
        source_type=source_type,
        url=url,
        category=category,
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )


@pytest.mark.asyncio
async def test_hf_papers_fetcher_parses_applies_upvotes_gate_caps_and_retries() -> None:
    attempts = 0
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    payload = [
        {
            "paper": {
                "id": "2612.00101",
                "title": "  Verifiable Reasoning Kernels  ",
                "summary": "<p>We introduce verifiable kernels.</p><script>alert(1)</script>",
                "publishedAt": now_iso,
                "upvotes": 84,
                "authors": [{"name": "Alice"}, {"name": "Bob"}],
            },
            "numComments": 12,
        },
        {
            "paper": {
                "id": "2612.00102",
                "title": "Low Upvote Draft Paper",
                "summary": "Filtered out by upvotes threshold.",
                "publishedAt": now_iso,
                "upvotes": 3,
                "authors": [{"name": "Carol"}],
            },
            "numComments": 1,
        },
        {
            "paper": {
                "id": "2612.00103",
                "title": "Second High-Signal Paper",
                "summary": "Sparse KV compression across multi-node inference.",
                "publishedAt": now_iso,
                "upvotes": 42,
                "authors": [{"name": "Dave"}],
            },
            "numComments": 5,
        },
        {
            "paper": {
                "id": "2612.00104",
                "title": "Third Paper Exceeding Max Cap",
                "summary": "Should be excluded by max_candidates.",
                "publishedAt": now_iso,
                "upvotes": 30,
            },
            "numComments": 2,
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if str(request.url) == "https://huggingface.co/api/daily_papers":
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0.01"})
            return httpx.Response(200, json=payload)
        return httpx.Response(404)

    source = _make_source(
        "Hugging Face Daily Papers",
        "hf_papers",
        "https://huggingface.co/api/daily_papers",
        "AI Research",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = HfPapersSourceFetcher(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=2,
            min_upvotes=10,
            host_resolver=_public_dns,
        )
        candidates = await fetcher.fetch(source, max_candidates=2)

    assert attempts == 2
    assert len(candidates) == 2
    assert [c.title for c in candidates] == [
        "Verifiable Reasoning Kernels",
        "Second High-Signal Paper",
    ]

    first = candidates[0]
    assert first.source_type == "hf_papers"
    assert first.canonical_url == "https://huggingface.co/papers/2612.00101"
    assert "alert(1)" not in first.raw_content
    assert "<script" not in first.raw_content
    assert "We introduce verifiable kernels." in first.raw_content
    assert "https://arxiv.org/abs/2612.00101" in first.raw_content
    assert first.metadata_json["upvotes"] == 84
    assert first.metadata_json["comments"] == 12
    assert first.metadata_json["paper_id"] == "2612.00101"
    assert first.metadata_json["arxiv_url"] == "https://arxiv.org/abs/2612.00101"
    assert first.metadata_json["authors"] == ["Alice", "Bob"]


@pytest.mark.asyncio
async def test_hf_papers_fetcher_blocks_ssrf_redirects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://huggingface.co/api/daily_papers":
            return httpx.Response(
                302, headers={"Location": "http://169.254.169.254/latest/meta-data/"}
            )
        raise AssertionError("SSRF redirect must never be followed")

    source = _make_source(
        "Hugging Face Daily Papers",
        "hf_papers",
        "https://huggingface.co/api/daily_papers",
        "AI Research",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = HfPapersSourceFetcher(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=1,
            host_resolver=_public_dns,
        )
        with pytest.raises(SourceFetchError):
            await fetcher.fetch(source, max_candidates=5)


@pytest.mark.asyncio
async def test_hacker_news_fetcher_applies_engagement_gates_extracts_comments_and_blocks_ssrf() -> (
    None
):
    now_ts = int(datetime.now(UTC).timestamp())
    items: dict[int, dict[str, object]] = {
        101: {
            "id": 101,
            "type": "story",
            "title": "High-Point Open Weights Release",
            "url": "https://ai.example.com/open-weights?utm_source=hn",
            "score": 180,
            "descendants": 8,
            "by": "researcher",
            "time": now_ts,
            "kids": [1001],
        },
        102: {
            "id": 102,
            "type": "story",
            "title": "Low-Engagement Noise Post",
            "url": "https://noise.example.com/spam",
            "score": 12,
            "descendants": 3,
            "by": "spammer",
            "time": now_ts,
        },
        103: {
            "id": 103,
            "type": "story",
            "title": "Ask HN: Production Eval Patterns",
            "text": "<p>How do teams test agent regressions?</p><script>steal()</script>",
            "score": 30,
            "descendants": 24,
            "by": "builder",
            "time": now_ts,
            "kids": [1002],
        },
        104: {
            "id": 104,
            "type": "story",
            "title": "Redirecting Story Target",
            "url": "https://redirect.example.com/unsafe",
            "score": 120,
            "descendants": 20,
            "by": "tester",
            "time": now_ts,
            "kids": [],
        },
        1001: {
            "id": 1001,
            "type": "comment",
            "by": "commenter1",
            "text": "<p>Benchmarks look solid on coding tasks.</p><script>xss()</script>",
        },
        1002: {
            "id": 1002,
            "type": "comment",
            "by": "commenter2",
            "text": "<p>We use deterministic mock transports.</p>",
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://hacker-news.firebaseio.com/v0/topstories.json":
            return httpx.Response(200, json=[101, 102, 103, 104])
        if url.startswith("https://hacker-news.firebaseio.com/v0/item/") and url.endswith(".json"):
            item_id = int(url.rsplit("/", 1)[-1].split(".", 1)[0])
            return httpx.Response(200, json=items.get(item_id))
        if url == "https://ai.example.com/open-weights":
            return httpx.Response(
                200,
                text=(
                    "<html><body><article><p>Detailed technical analysis of open-weights "
                    "attention architecture and quantized deployment.</p></article></body></html>"
                ),
                headers={"Content-Type": "text/html"},
            )
        if url == "https://redirect.example.com/unsafe":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/secret"})
        if url.startswith("http://127.0.0.1"):
            raise AssertionError("SSRF redirect must never be followed")
        return httpx.Response(404)

    source = _make_source(
        "Hacker News",
        "hacker_news",
        "https://hacker-news.firebaseio.com/v0/topstories.json",
        "Community",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = HackerNewsSourceFetcher(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=1,
            min_points=50,
            min_comments=15,
            host_resolver=_public_dns,
        )
        candidates = await fetcher.fetch(source, max_candidates=10)

    titles = [c.title for c in candidates]
    assert "Low-Engagement Noise Post" not in titles
    assert "High-Point Open Weights Release" in titles
    assert "Ask HN: Production Eval Patterns" in titles
    assert "Redirecting Story Target" in titles

    first = next(c for c in candidates if c.title == "High-Point Open Weights Release")
    assert first.canonical_url == "https://ai.example.com/open-weights"
    assert "Detailed technical analysis of open-weights" in first.raw_content
    assert "Benchmarks look solid on coding tasks." in first.raw_content
    assert "xss()" not in first.raw_content
    assert first.metadata_json["points"] == 180
    assert first.metadata_json["comments"] == 8
    assert first.metadata_json["discussion_url"] == "https://news.ycombinator.com/item?id=101"

    ask_hn = next(c for c in candidates if c.title == "Ask HN: Production Eval Patterns")
    assert ask_hn.canonical_url == "https://news.ycombinator.com/item?id=103"
    assert "How do teams test agent regressions?" in ask_hn.raw_content
    assert "We use deterministic mock transports." in ask_hn.raw_content
    assert "steal()" not in ask_hn.raw_content
    assert ask_hn.metadata_json["points"] == 30
    assert ask_hn.metadata_json["comments"] == 24


@pytest.mark.asyncio
async def test_github_trending_fetcher_parses_html_extracts_readme_and_enforces_cap() -> None:
    trending_html = """
    <html><body>
      <article class="Box-row">
        <h2 class="h3 lh-condensed">
          <a href="/acme-ai/flash-infer">acme-ai / flash-infer</a>
        </h2>
        <p class="col-9 color-fg-muted my-1 pr-4">
          Fast speculative decoding engine for local GPUs.
        </p>
        <div class="f6 color-fg-muted mt-2">
          <span itemprop="programmingLanguage">Python</span>
          <a href="/acme-ai/flash-infer/stargazers">12,450</a>
          <a href="/acme-ai/flash-infer/forks">1,230</a>
          <span class="d-inline-block float-sm-right">420 stars today</span>
        </div>
      </article>
      <article class="Box-row">
        <h2 class="h3 lh-condensed">
          <a href="/small-org/tiny-tool">small-org / tiny-tool</a>
        </h2>
        <p class="col-9 color-fg-muted my-1 pr-4">Tiny utility repo.</p>
        <div class="f6 color-fg-muted mt-2">
          <span itemprop="programmingLanguage">Rust</span>
          <a href="/small-org/tiny-tool/stargazers">15</a>
          <a href="/small-org/tiny-tool/forks">2</a>
          <span class="d-inline-block float-sm-right">5 stars today</span>
        </div>
      </article>
      <article class="Box-row">
        <h2 class="h3 lh-condensed">
          <a href="/acme-ai/eval-harness">acme-ai / eval-harness</a>
        </h2>
        <p class="col-9 color-fg-muted my-1 pr-4">Agent eval harness.</p>
        <div class="f6 color-fg-muted mt-2">
          <span itemprop="programmingLanguage">TypeScript</span>
          <a href="/acme-ai/eval-harness/stargazers">3,100</a>
          <a href="/acme-ai/eval-harness/forks">210</a>
          <span class="d-inline-block float-sm-right">190 stars today</span>
        </div>
      </article>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://github.com/trending?since=daily":
            return httpx.Response(200, text=trending_html)
        if url == "https://raw.githubusercontent.com/acme-ai/flash-infer/HEAD/README.md":
            return httpx.Response(
                200,
                text=(
                    "# Flash Infer\n\n"
                    "<script>alert('xss')</script>"
                    "High-throughput speculative decoding kernels with 2.4x speedup."
                ),
            )
        if url == "https://raw.githubusercontent.com/acme-ai/eval-harness/HEAD/README.md":
            return httpx.Response(404)
        if url == "https://raw.githubusercontent.com/acme-ai/eval-harness/main/README.md":
            return httpx.Response(200, text="# Eval Harness\nDeterministic eval suites.")
        return httpx.Response(404)

    source = _make_source(
        "GitHub Trending",
        "github_trending",
        "https://github.com/trending?since=daily",
        "Open Source",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = GithubTrendingSourceFetcher(
            http_client=client,
            timeout_seconds=5.0,
            max_retries=1,
            min_stars=100,
            host_resolver=_public_dns,
        )
        candidates = await fetcher.fetch(source, max_candidates=2)

    assert len(candidates) == 2
    first, second = candidates
    assert first.source_type == "github_trending"
    assert first.title == "acme-ai/flash-infer"
    assert first.canonical_url == "https://github.com/acme-ai/flash-infer"
    assert "High-throughput speculative decoding kernels" in first.raw_content
    assert "alert('xss')" not in first.raw_content
    assert "<script" not in first.raw_content
    assert first.metadata_json["repo_full_name"] == "acme-ai/flash-infer"
    assert first.metadata_json["language"] == "Python"
    assert first.metadata_json["stars"] == 12450
    assert first.metadata_json["forks"] == 1230
    assert first.metadata_json["stars_today"] == 420

    assert second.title == "acme-ai/eval-harness"
    assert "Deterministic eval suites." in second.raw_content
    assert second.metadata_json["language"] == "TypeScript"
    assert second.metadata_json["stars"] == 3100
