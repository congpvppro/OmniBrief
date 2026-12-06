"""Unit tests for Phase 1.5 encryption, URL normalization, fetchers, and Playwright runner."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from app.core.crypto import CredentialDecryptionError, SecretBox
from app.infrastructure.browser.playwright_runner import BrowserFetchResult, PlaywrightBrowserRunner
from app.infrastructure.http_safety import UnsafeOutboundUrlError
from app.modules.news.domain import (
    normalize_reddit_source_url,
    normalize_x_kol_source_url,
    normalize_youtube_source_url,
)
from app.modules.news.fetchers.common import ScraperReauthRequiredError, SourceFetchError
from app.modules.news.fetchers.reddit import RedditSourceFetcher
from app.modules.news.fetchers.x_kol import XKolSourceFetcher
from app.modules.news.fetchers.youtube import TranscriptResult, YoutubeSourceFetcher
from app.modules.news.ports import ScraperProvider, SourceRecord


async def _public_dns(_hostname: str) -> list[str]:
    return ["93.184.216.34"]


class _FakeTranscriptLoader:
    def __init__(self, mapping: dict[str, TranscriptResult | None]) -> None:
        self._mapping = mapping

    async def fetch_transcript(self, video_id: str) -> TranscriptResult | None:
        return self._mapping.get(video_id)


class _FakeBrowserFetcher:
    def __init__(self, results: dict[str, BrowserFetchResult]) -> None:
        self._results = results
        self.calls: list[tuple[str, Sequence[Mapping[str, object]]]] = []

    async def fetch_page(
        self,
        url: str,
        *,
        cookies: Sequence[Mapping[str, object]] = (),
        wait_selector: str | None = None,
        scroll_steps: int = 0,
    ) -> BrowserFetchResult:
        _ = (wait_selector, scroll_steps)
        self.calls.append((url, list(cookies)))
        return self._results[url]

    async def aclose(self) -> None:
        return None


class _FakeCredentialStore:
    def __init__(self, cookies_by_provider: dict[ScraperProvider, list[dict[str, object]]]) -> None:
        self._cookies = cookies_by_provider
        self.reauth_calls: list[tuple[ScraperProvider, str]] = []
        self.verified_calls: list[ScraperProvider] = []

    async def load_cookies(self, provider: ScraperProvider) -> list[dict[str, object]]:
        return list(self._cookies.get(provider, []))

    async def mark_reauth_required(self, provider: ScraperProvider, *, reason: str) -> None:
        self.reauth_calls.append((provider, reason))

    async def mark_verified(self, provider: ScraperProvider) -> None:
        self.verified_calls.append(provider)


def _source(*, source_type: str, url: str, name: str = "Source") -> SourceRecord:
    return SourceRecord(
        id=uuid4(),
        name=name,
        source_type=source_type,
        url=url,
        category=source_type,
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )


def test_secret_box_roundtrip_and_tamper_rejection() -> None:
    box = SecretBox("super-secret-master-key-for-testing-32bytes")
    payload: dict[str, object] = {
        "cookies": [{"name": "auth_token", "value": "secret-token-value"}]
    }

    ciphertext = box.encrypt_json(payload)
    assert ciphertext.startswith("v1:")
    assert "secret-token-value" not in ciphertext
    assert box.decrypt_json(ciphertext) == payload

    wrong_key_box = SecretBox("different-master-key-for-testing-32bytes")
    with pytest.raises(CredentialDecryptionError):
        wrong_key_box.decrypt_json(ciphertext)

    with pytest.raises(CredentialDecryptionError):
        box.decrypt_json("invalid-prefix:abc")

    with pytest.raises(ValueError):
        SecretBox("")


def test_phase15_source_url_normalizers() -> None:
    assert (
        normalize_youtube_source_url("https://www.youtube.com/channel/UCXUPKJO5MZQN11PqgIvyuvQ")
        == "https://www.youtube.com/feeds/videos.xml?channel_id=UCXUPKJO5MZQN11PqgIvyuvQ"
    )
    assert (
        normalize_youtube_source_url(
            "https://youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg"
        )
        == "https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg"
    )
    with pytest.raises(ValueError):
        normalize_youtube_source_url("https://evil.example.com/feeds/videos.xml?channel_id=UC123")

    assert (
        normalize_reddit_source_url("r/LocalLLaMA")
        == "https://www.reddit.com/r/LocalLLaMA/hot.json"
    )
    assert (
        normalize_reddit_source_url("https://old.reddit.com/r/MachineLearning/top")
        == "https://www.reddit.com/r/MachineLearning/top.json"
    )
    with pytest.raises(ValueError):
        normalize_reddit_source_url("https://reddit.com/user/test")

    assert normalize_x_kol_source_url("@karpathy") == "https://x.com/karpathy"
    assert (
        normalize_x_kol_source_url("https://twitter.com/AnthropicAI/")
        == "https://x.com/AnthropicAI"
    )
    with pytest.raises(ValueError):
        normalize_x_kol_source_url("https://x.com/karpathy/status/12345")


@pytest.mark.asyncio
async def test_youtube_fetcher_parses_atom_loads_transcripts_and_falls_back_safely() -> None:
    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom"
          xmlns:yt="http://www.youtube.com/xml/schemas/2015"
          xmlns:media="http://search.yahoo.com/mrss/">
      <title>Andrej Karpathy</title>
      <entry>
        <yt:videoId>vid_with_transcript</yt:videoId>
        <title>Deep Dive into Tokenization &lt;script&gt;xss()&lt;/script&gt;</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=vid_with_transcript"/>
        <published>{now_iso}</published>
        <media:group>
          <media:description>Walkthrough description.</media:description>
          <media:community><media:statistics views="125400"/></media:community>
        </media:group>
      </entry>
      <entry>
        <yt:videoId>vid_no_transcript</yt:videoId>
        <title>Short Demo Without Captions</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=vid_no_transcript"/>
        <published>{now_iso}</published>
        <media:group>
          <media:description>&lt;p&gt;Fallback technical notes.&lt;/p&gt;</media:description>
          <media:community><media:statistics views="4200"/></media:community>
        </media:group>
      </entry>
      <entry>
        <yt:videoId>vid_capped</yt:videoId>
        <title>Should Be Capped Out</title>
        <link rel="alternate" href="https://www.youtube.com/watch?v=vid_capped"/>
        <published>{now_iso}</published>
      </entry>
    </feed>"""

    def handler(request: httpx.Request) -> httpx.Response:
        if "feeds/videos.xml" in str(request.url):
            return httpx.Response(200, text=atom_xml)
        return httpx.Response(404)

    loader = _FakeTranscriptLoader(
        {
            "vid_with_transcript": TranscriptResult(
                text="Byte pair encoding merges frequent token pairs cleanly.",
                language="en",
            ),
            "vid_no_transcript": None,
        }
    )
    src = _source(
        source_type="youtube",
        url="https://www.youtube.com/feeds/videos.xml?channel_id=UCXUPKJO5MZQN11PqgIvyuvQ",
        name="Andrej Karpathy",
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = YoutubeSourceFetcher(
            http_client=client,
            transcript_loader=loader,
            host_resolver=_public_dns,
        )
        items = await fetcher.fetch(src, max_candidates=2)

    assert len(items) == 2
    assert "<script" not in items[0].title
    assert items[0].metadata_json["has_transcript"] is True
    assert items[0].metadata_json["transcript_language"] == "en"
    assert items[0].metadata_json["views"] == 125400
    assert "Byte pair encoding" in items[0].raw_content

    assert items[1].metadata_json["has_transcript"] is False
    assert "Fallback technical notes." in items[1].raw_content


@pytest.mark.asyncio
async def test_reddit_fetcher_filters_http_json_and_falls_back_to_playwright_on_403() -> None:
    now_ts = int(datetime.now(UTC).timestamp())
    json_payload = {
        "data": {
            "children": [
                {
                    "data": {
                        "stickied": True,
                        "title": "Weekly Megathread (Pinned)",
                        "permalink": "/r/LocalLLaMA/comments/pin1/megathread/",
                        "is_self": True,
                        "score": 900,
                        "num_comments": 200,
                        "created_utc": now_ts,
                    }
                },
                {
                    "data": {
                        "stickied": False,
                        "title": "Quantized Speculative Decoding Benchmarks",
                        "permalink": "/r/LocalLLaMA/comments/abc1/spec_decode/",
                        "url": "https://example.com/spec-decode-paper",
                        "is_self": False,
                        "selftext": "",
                        "score": 320,
                        "num_comments": 48,
                        "author": "ml_builder",
                        "created_utc": now_ts,
                    }
                },
                {
                    "data": {
                        "stickied": False,
                        "title": "Low Signal Question",
                        "permalink": "/r/LocalLLaMA/comments/low1/question/",
                        "is_self": True,
                        "score": 5,
                        "num_comments": 2,
                        "created_utc": now_ts,
                    }
                },
            ]
        }
    }

    def ok_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "reddit.com/r/LocalLLaMA/hot.json" in url:
            return httpx.Response(200, json=json_payload)
        if url == "https://example.com/spec-decode-paper":
            return httpx.Response(
                200,
                text=(
                    "<html><body><article><p>2.4x decoding throughput speedup.</p>"
                    "</article></body></html>"
                ),
                headers={"Content-Type": "text/html"},
            )
        return httpx.Response(404)

    src_local = _source(
        source_type="reddit",
        url="https://www.reddit.com/r/LocalLLaMA/hot.json",
        name="r/LocalLLaMA",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)) as client:
        fetcher = RedditSourceFetcher(
            http_client=client,
            min_score=50,
            min_comments=10,
            host_resolver=_public_dns,
        )
        items = await fetcher.fetch(src_local, max_candidates=5)

    assert len(items) == 1
    assert items[0].title == "Quantized Speculative Decoding Benchmarks"
    assert "2.4x decoding throughput speedup." in items[0].raw_content
    assert items[0].metadata_json["subreddit"] == "LocalLLaMA"
    assert items[0].metadata_json["score"] == 320
    assert items[0].metadata_json["fetch_mode"] == "http_json"

    # Tier 2 Playwright fallback when HTTP JSON returns 403
    old_html = f"""
    <html><body>
      <div class="thing" data-permalink="/r/MachineLearning/comments/xyz/ring_attention/"
           data-url="https://arxiv.org/abs/2612.99999" data-author="researcher"
           data-score="210" data-comments-count="34" data-timestamp="{now_ts * 1000}">
        <a class="title">Ring Attention Scaling Analysis</a>
        <a class="comments">34 comments</a>
      </div>
      <div class="thing stickied" data-permalink="/r/MachineLearning/comments/pin/sticky/"
           data-score="999" data-comments-count="50">
        <a class="title">Pinned Thread</a>
      </div>
    </body></html>
    """
    fake_browser = _FakeBrowserFetcher(
        {
            "https://old.reddit.com/r/MachineLearning/hot/": BrowserFetchResult(
                url="https://old.reddit.com/r/MachineLearning/hot/",
                final_url="https://old.reddit.com/r/MachineLearning/hot/",
                status_code=200,
                html=old_html,
                text="Ring Attention Scaling Analysis",
            )
        }
    )
    src_ml = _source(
        source_type="reddit",
        url="https://www.reddit.com/r/MachineLearning/hot.json",
        name="r/MachineLearning",
    )

    def blocked_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden")

    async with httpx.AsyncClient(transport=httpx.MockTransport(blocked_handler)) as blocked_client:
        fallback_fetcher = RedditSourceFetcher(
            http_client=blocked_client,
            min_score=50,
            min_comments=10,
            host_resolver=_public_dns,
            browser_fetcher=fake_browser,
        )
        fallback_items = await fallback_fetcher.fetch(src_ml, max_candidates=5)

    assert len(fallback_items) == 1
    assert fallback_items[0].title == "Ring Attention Scaling Analysis"
    assert fallback_items[0].metadata_json["fetch_mode"] == "playwright"
    assert fallback_items[0].metadata_json["score"] == 210


@pytest.mark.asyncio
async def test_x_kol_fetcher_handles_missing_cookies_valid_tweets_and_login_wall() -> None:
    src = _source(source_type="x_kol", url="https://x.com/karpathy", name="Andrej Karpathy (X)")

    empty_store = _FakeCredentialStore({})
    unused_browser = _FakeBrowserFetcher({})
    x_no_cookies = XKolSourceFetcher(browser_fetcher=unused_browser, credential_store=empty_store)
    with pytest.raises(ScraperReauthRequiredError) as exc_info:
        await x_no_cookies.fetch(src, max_candidates=5)
    assert exc_info.value.provider == "x"
    assert unused_browser.calls == []

    now_iso = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    tweet_html = f"""
    <html><body>
      <article data-testid="tweet">
        <a href="/karpathy/status/189999000111"><time datetime="{now_iso}"></time></a>
        <div data-testid="tweetText">
          Released llm.c mixed-precision kernel benchmarks.<script>bad()</script>
        </div>
        <button data-testid="reply" aria-label="145 replies">145</button>
        <button data-testid="retweet" aria-label="1.2K reposts">1.2K</button>
        <button data-testid="like" aria-label="8.5K likes">8.5K</button>
      </article>
      <article data-testid="tweet">
        <a href="/karpathy/status/189999000222"><time datetime="{now_iso}"></time></a>
        <div data-testid="tweetText">Small test post below engagement gate.</div>
        <button data-testid="retweet">1</button>
        <button data-testid="like">3</button>
      </article>
    </body></html>
    """
    good_store = _FakeCredentialStore(
        {"x": [{"name": "auth_token", "value": "tok"}, {"name": "ct0", "value": "csrf"}]}
    )
    good_browser = _FakeBrowserFetcher(
        {
            "https://x.com/karpathy": BrowserFetchResult(
                url="https://x.com/karpathy",
                final_url="https://x.com/karpathy",
                status_code=200,
                html=tweet_html,
                text="Released llm.c mixed-precision kernel benchmarks.",
            )
        }
    )
    x_fetcher = XKolSourceFetcher(
        browser_fetcher=good_browser,
        credential_store=good_store,
        min_likes=25,
        min_reposts=5,
    )
    items = await x_fetcher.fetch(src, max_candidates=5)

    assert len(items) == 1
    assert good_store.verified_calls == ["x"]
    assert items[0].canonical_url == "https://x.com/karpathy/status/189999000111"
    assert items[0].metadata_json["handle"] == "karpathy"
    assert items[0].metadata_json["likes"] == 8500
    assert items[0].metadata_json["reposts"] == 1200
    assert items[0].metadata_json["replies"] == 145
    assert "bad()" not in items[0].raw_content

    # Expired cookie -> login wall -> mark_reauth_required + ScraperReauthRequiredError
    login_wall_browser = _FakeBrowserFetcher(
        {
            "https://x.com/karpathy": BrowserFetchResult(
                url="https://x.com/karpathy",
                final_url="https://x.com/i/flow/login",
                status_code=200,
                html="<html><body>Sign in to X</body></html>",
                text="Sign in to X",
            )
        }
    )
    expired_store = _FakeCredentialStore(
        {"x": [{"name": "auth_token", "value": "expired"}, {"name": "ct0", "value": "expired"}]}
    )
    x_expired = XKolSourceFetcher(
        browser_fetcher=login_wall_browser,
        credential_store=expired_store,
    )
    with pytest.raises(ScraperReauthRequiredError):
        await x_expired.fetch(src, max_candidates=5)
    assert len(expired_store.reauth_calls) == 1
    assert expired_store.reauth_calls[0][0] == "x"


@pytest.mark.asyncio
async def test_playwright_browser_runner_enforces_ssrf_checks_and_domain_guards() -> None:
    runner = PlaywrightBrowserRunner(timeout_seconds=5.0, min_delay_seconds=0.0)
    with pytest.raises(UnsafeOutboundUrlError):
        await runner.fetch_page("http://127.0.0.1:8080/internal")
    with pytest.raises(UnsafeOutboundUrlError):
        await runner.fetch_page("http://169.254.169.254/latest/meta-data/")
    await runner.aclose()


@pytest.mark.asyncio
async def test_reddit_403_without_browser_raises_source_fetch_error() -> None:
    def blocked(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Forbidden")

    src = _source(source_type="reddit", url="https://www.reddit.com/r/MachineLearning/hot.json")
    async with httpx.AsyncClient(transport=httpx.MockTransport(blocked)) as client:
        fetcher = RedditSourceFetcher(
            http_client=client,
            host_resolver=_public_dns,
            browser_fetcher=None,
        )
        with pytest.raises(SourceFetchError):
            await fetcher.fetch(src, max_candidates=5)
