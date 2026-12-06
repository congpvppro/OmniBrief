"""Unit tests for pure News domain invariants and RSS source fetching."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest

from app.infrastructure.http_safety import UnsafeOutboundUrlError, validate_outbound_url
from app.modules.news.domain import (
    DEFAULT_AI_RSS_SOURCES,
    canonicalize_url,
    compute_simhash,
    compute_url_hash,
    extract_readable_text,
    hamming_distance,
    is_within_freshness_window,
    sanitize_article_body,
    sanitize_html_to_text,
)
from app.modules.news.fetchers.rss import RssSourceFetcher
from app.modules.news.ports import SourceRecord


def test_canonicalize_url_normalizes_tracking_params_ports_and_trailing_slash() -> None:
    raw_a = "HTTPS://Example.COM:443/blog/post-1/?utm_source=hn&b=2&fbclid=xyz&a=1#section"
    raw_b = "https://example.com/blog/post-1?a=1&b=2"

    assert canonicalize_url(raw_a) == "https://example.com/blog/post-1?a=1&b=2"
    assert canonicalize_url(raw_a) == canonicalize_url(raw_b)
    assert len(compute_url_hash(canonicalize_url(raw_a))) == 64


def test_simhash_fits_signed_bigint_and_detects_near_duplicates() -> None:
    base_text = (
        "OpenAI released an updated reasoning model with improved tool calling accuracy, "
        "lower latency across coding benchmarks, structured outputs, and long-context "
        "verification across software engineering repositories."
    )
    minor_edit = (
        "OpenAI released an updated reasoning model with improved tool-calling accuracy, "
        "lower latency across coding benchmarks, structured outputs and long context "
        "verification across software engineering repositories!"
    )
    unrelated = (
        "PostgreSQL query planner enhancements in version sixteen improve parallel hash joins "
        "and vacuum freeze throughput on high-volume transactional financial ledgers."
    )

    hash_a = compute_simhash(base_text)
    hash_b = compute_simhash(minor_edit)
    hash_c = compute_simhash(unrelated)

    assert -(2**63) <= hash_a < 2**63
    assert -(2**63) <= hash_c < 2**63
    assert hamming_distance(hash_a, hash_b) <= 3
    assert hamming_distance(hash_a, hash_c) > 3


def test_html_sanitization_strips_scripts_and_extracts_article_body() -> None:
    dirty_html = """
    <html>
      <head><script>alert('xss')</script><style>body{color:red}</style></head>
      <body>
        <nav>Home | About | Login</nav>
        <main>
          <article>
            <h1>Introducing Sparse Attention</h1>
            <p onclick="steal()">We benchmarked &amp; verified <strong>2x</strong> speedup.</p>
            <iframe src="https://evil.example/frame"></iframe>
            <script>fetch('https://evil.example/steal')</script>
          </article>
        </main>
        <footer>Copyright 2026</footer>
      </body>
    </html>
    """
    cleaned = extract_readable_text(dirty_html, max_chars=5000)

    assert "alert" not in cleaned
    assert "evil.example" not in cleaned
    assert "Home | About" not in cleaned
    assert "<script" not in cleaned
    assert "Introducing Sparse Attention" in cleaned
    assert "We benchmarked & verified 2x speedup." in cleaned

    inline = sanitize_html_to_text("<p>Hello <b>world</b><script>bad()</script></p>")
    assert inline == "Hello world"


def test_sanitize_article_body_strips_xss_while_preserving_paragraphs() -> None:
    dirty = (
        "<script>alert('xss')</script>"
        "<p>First paragraph with <strong>2x</strong> speedup.</p>"
        "<iframe src='https://evil.example/frame'></iframe>"
        "<p onclick='steal()'>Second paragraph comparing 2 < 3 and 5 > 1.</p>"
    )
    cleaned = sanitize_article_body(dirty, max_chars=5000)

    assert "alert" not in cleaned
    assert "<script" not in cleaned
    assert "evil.example" not in cleaned
    assert "First paragraph with 2x speedup." in cleaned
    assert "Second paragraph comparing 2 < 3 and 5 > 1." in cleaned
    assert "\n\n" in cleaned

    plain = "Line one.\n\nLine two."
    assert sanitize_article_body(plain) == plain


def test_freshness_window_check() -> None:
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    assert is_within_freshness_window(now - timedelta(hours=71), now=now, freshness_hours=72)
    assert not is_within_freshness_window(now - timedelta(hours=73), now=now, freshness_hours=72)


def test_default_curated_rss_sources_cover_15_to_18_unique_feeds() -> None:
    assert 15 <= len(DEFAULT_AI_RSS_SOURCES) <= 18
    urls = [canonicalize_url(seed.url) for seed in DEFAULT_AI_RSS_SOURCES]
    assert len(set(urls)) == len(DEFAULT_AI_RSS_SOURCES)
    assert all(seed.source_type == "rss" for seed in DEFAULT_AI_RSS_SOURCES)


@pytest.mark.asyncio
async def test_rss_fetcher_parses_rss_and_atom_enforces_cap_and_handles_xxe() -> None:
    now = datetime.now(UTC)
    pub_date = now.strftime("%a, %d %b %Y %H:%M:%S GMT")
    updated_iso = now.isoformat().replace("+00:00", "Z")

    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>AI Lab</title>
        <item>
          <title>  Scaling Inference Time Compute  </title>
          <link>https://ai.example.com/posts/1?utm_source=rss</link>
          <pubDate>{pub_date}</pubDate>
          <description>
            &lt;p&gt;Short excerpt.&lt;/p&gt;&lt;script&gt;xss()&lt;/script&gt;
          </description>
        </item>
        <item>
          <title>Second Post Should Be Capped</title>
          <link>https://ai.example.com/posts/2</link>
          <pubDate>{pub_date}</pubDate>
          <description>Longer body here.</description>
        </item>
      </channel>
    </rss>"""

    atom_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Research Log</title>
      <entry>
        <title>Atom Paper Release</title>
        <link rel="alternate" href="https://research.example.com/atom-1" />
        <updated>{updated_iso}</updated>
        <content type="html">
          &lt;p&gt;Full Atom technical analysis of transformer kernels and benchmarks
          spanning many tokens across multiple layers.&lt;/p&gt;
        </content>
      </entry>
    </feed>"""

    article_html = (
        "<html><body><article><p>Expanded full technical article content with detailed "
        "benchmarks across token budgets and latency curves.</p>"
        "<script>bad()</script></article></body></html>"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://ai.example.com/feed.xml":
            return httpx.Response(
                200, text=rss_xml, headers={"Content-Type": "application/rss+xml"}
            )
        if url == "https://ai.example.com/posts/1":
            return httpx.Response(200, text=article_html, headers={"Content-Type": "text/html"})
        if url == "https://research.example.com/atom.xml":
            return httpx.Response(
                200, text=atom_xml, headers={"Content-Type": "application/atom+xml"}
            )
        if url == "https://evil.example.com/xxe.xml":
            return httpx.Response(
                200,
                text='<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&xxe;</title></item></channel></rss>',
            )
        return httpx.Response(404)

    rss_source = SourceRecord(
        id=uuid4(),
        name="AI Lab",
        source_type="rss",
        url="https://ai.example.com/feed.xml",
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    atom_source = SourceRecord(
        id=uuid4(),
        name="Research Log",
        source_type="rss",
        url="https://research.example.com/atom.xml",
        category="AI Research",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )
    xxe_source = SourceRecord(
        id=uuid4(),
        name="Untrusted Feed",
        source_type="rss",
        url="https://evil.example.com/xxe.xml",
        category="Other",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )

    async def public_dns(_hostname: str) -> list[str]:
        return ["93.184.216.34"]

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        fetcher = RssSourceFetcher(
            http_client=client,
            timeout_seconds=5.0,
            host_resolver=public_dns,
        )
        rss_items = await fetcher.fetch(rss_source, max_candidates=1)
        atom_items = await fetcher.fetch(atom_source, max_candidates=5)
        xxe_items = await fetcher.fetch(xxe_source, max_candidates=5)

    assert len(rss_items) == 1
    assert rss_items[0].title == "Scaling Inference Time Compute"
    assert rss_items[0].canonical_url == "https://ai.example.com/posts/1"
    assert "Expanded full technical article content" in rss_items[0].raw_content
    assert "bad()" not in rss_items[0].raw_content
    assert "xss()" not in rss_items[0].raw_content

    assert len(atom_items) == 1
    assert atom_items[0].title == "Atom Paper Release"
    assert "Atom technical analysis" in atom_items[0].raw_content

    assert xxe_items == []


@pytest.mark.asyncio
async def test_ssrf_protection_blocks_private_hosts_metadata_ips_and_unsafe_redirects() -> None:
    async def public_dns(_hostname: str) -> list[str]:
        return ["93.184.216.34"]

    with pytest.raises(UnsafeOutboundUrlError):
        await validate_outbound_url("http://127.0.0.1:8000/secret")
    with pytest.raises(UnsafeOutboundUrlError):
        await validate_outbound_url("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(UnsafeOutboundUrlError):
        await validate_outbound_url("http://localhost:5173/feed.xml")

    def redirect_to_loopback(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://public.example.com/feed.xml":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8000/internal"})
        raise AssertionError("Fetcher must never follow redirect to private/loopback target")

    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><item>
      <title>Redirecting Item</title>
      <link>https://public.example.com/feed.xml</link>
      <description>Short.</description>
    </item></channel></rss>"""

    def article_redirect_handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://public.example.com/good-feed.xml":
            return httpx.Response(200, text=rss_xml)
        return redirect_to_loopback(request)

    source = SourceRecord(
        id=uuid4(),
        name="Redirect Test",
        source_type="rss",
        url="https://public.example.com/good-feed.xml",
        category="AI Labs",
        is_enabled=True,
        config_json={},
        last_fetched_at=None,
    )

    async with httpx.AsyncClient(transport=httpx.MockTransport(article_redirect_handler)) as client:
        fetcher = RssSourceFetcher(
            http_client=client,
            timeout_seconds=5.0,
            host_resolver=public_dns,
        )
        items = await fetcher.fetch(source, max_candidates=5)

    assert len(items) == 1
    assert items[0].raw_content == "Short."
