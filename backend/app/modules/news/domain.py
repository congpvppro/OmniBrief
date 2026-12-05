"""Framework-free News domain invariants: URL normalization, SimHash, sanitization, seeds."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

SEMANTIC_DEDUP_OVERALL_THRESHOLD = 0.85
SEMANTIC_DEDUP_RECENT_THRESHOLD = 0.80
SEMANTIC_DEDUP_RECENT_HOURS = 24
ARTICLE_EMBEDDING_DIMENSIONS = 768

_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAM_NAMES = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "source",
        "igshid",
        "si",
    }
)
_WORD_RE = re.compile(r"[a-z0-9]+", re.ASCII)
_WHITESPACE_RE = re.compile(r"\s+")
_HORIZONTAL_WS_RE = re.compile(r"[ \t\r\f\v]+")
_LINE_TRIM_RE = re.compile(r" *\n *")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_IGNORED_HTML_TAGS = frozenset(
    {"script", "style", "iframe", "noscript", "svg", "object", "embed", "form", "template"}
)
_CHROME_HTML_TAGS = frozenset({"nav", "header", "footer", "aside"})
_BLOCK_BREAK_TAGS = frozenset(
    {"p", "div", "section", "article", "main", "li", "h1", "h2", "h3", "h4", "h5", "h6", "br"}
)


@dataclass(frozen=True)
class DefaultSourceSeed:
    """Immutable definition for a pre-seeded AI News Source."""

    name: str
    url: str
    category: str
    source_type: str = "rss"
    is_enabled: bool = True


DEFAULT_AI_RSS_SOURCES: tuple[DefaultSourceSeed, ...] = (
    DefaultSourceSeed("OpenAI News", "https://openai.com/news/rss.xml", "AI Labs"),
    DefaultSourceSeed("Anthropic News", "https://www.anthropic.com/news/rss.xml", "AI Labs"),
    DefaultSourceSeed("Google DeepMind Blog", "https://deepmind.google/blog/rss.xml", "AI Labs"),
    DefaultSourceSeed("Google Research Blog", "https://research.google/blog/rss/", "AI Research"),
    DefaultSourceSeed("Hugging Face Blog", "https://huggingface.co/blog/feed.xml", "AI Labs"),
    DefaultSourceSeed(
        "Meta Engineering AI",
        "https://engineering.fb.com/category/ml-applications/feed/",
        "AI Labs",
    ),
    DefaultSourceSeed(
        "NVIDIA Technical Blog AI",
        "https://developer.nvidia.com/blog/category/generative-ai/feed/",
        "AI Labs",
    ),
    DefaultSourceSeed(
        "Microsoft Research Blog", "https://www.microsoft.com/en-us/research/feed/", "AI Research"
    ),
    DefaultSourceSeed("BAIR Blog", "https://bair.berkeley.edu/blog/feed.xml", "AI Research"),
    DefaultSourceSeed("Lil'Log", "https://lilianweng.github.io/index.xml", "Engineering Blogs"),
    DefaultSourceSeed(
        "Simon Willison's Weblog", "https://simonwillison.net/atom/everything/", "Engineering Blogs"
    ),
    DefaultSourceSeed(
        "Ahead of AI", "https://magazine.sebastianraschka.com/feed", "Engineering Blogs"
    ),
    DefaultSourceSeed("Latent Space", "https://www.latent.space/feed", "Engineering Blogs"),
    DefaultSourceSeed("Import AI", "https://importai.substack.com/feed", "Newsletters"),
    DefaultSourceSeed(
        "MIT Technology Review AI",
        "https://www.technologyreview.com/topic/artificial-intelligence/feed",
        "AI Media",
    ),
    DefaultSourceSeed(
        "Ars Technica AI",
        "https://arstechnica.com/tag/artificial-intelligence/feed/",
        "AI Media",
    ),
)

DEFAULT_MULTI_SOURCE_SEEDS: tuple[DefaultSourceSeed, ...] = (
    DefaultSourceSeed(
        "Hugging Face Daily Papers",
        "https://huggingface.co/api/daily_papers",
        "AI Research",
        source_type="hf_papers",
    ),
    DefaultSourceSeed(
        "Hacker News",
        "https://hacker-news.firebaseio.com/v0/topstories.json",
        "Community",
        source_type="hacker_news",
    ),
    DefaultSourceSeed(
        "GitHub Trending",
        "https://github.com/trending?since=daily",
        "Open Source",
        source_type="github_trending",
    ),
)

DEFAULT_PHASE15_SOURCES: tuple[DefaultSourceSeed, ...] = (
    DefaultSourceSeed(
        "Andrej Karpathy",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCXUPKJO5MZQN11PqgIvyuvQ",
        "AI Video",
        source_type="youtube",
        is_enabled=True,
    ),
    DefaultSourceSeed(
        "Two Minute Papers",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg",
        "AI Video",
        source_type="youtube",
        is_enabled=True,
    ),
    DefaultSourceSeed(
        "Yannic Kilcher",
        "https://www.youtube.com/feeds/videos.xml?channel_id=UCZHmQk67mSJgfCCTn7xBfew",
        "AI Video",
        source_type="youtube",
        is_enabled=True,
    ),
    DefaultSourceSeed(
        "r/MachineLearning",
        "https://www.reddit.com/r/MachineLearning/hot.json",
        "Reddit Discussions",
        source_type="reddit",
        is_enabled=True,
    ),
    DefaultSourceSeed(
        "r/LocalLLaMA",
        "https://www.reddit.com/r/LocalLLaMA/hot.json",
        "Reddit Discussions",
        source_type="reddit",
        is_enabled=True,
    ),
    DefaultSourceSeed(
        "Andrej Karpathy (X)",
        "https://x.com/karpathy",
        "X KOL",
        source_type="x_kol",
        is_enabled=False,
    ),
    DefaultSourceSeed(
        "OpenAI (X)",
        "https://x.com/OpenAI",
        "X KOL",
        source_type="x_kol",
        is_enabled=False,
    ),
    DefaultSourceSeed(
        "Anthropic (X)",
        "https://x.com/AnthropicAI",
        "X KOL",
        source_type="x_kol",
        is_enabled=False,
    ),
)

DEFAULT_NEWS_SOURCES: tuple[DefaultSourceSeed, ...] = (
    *DEFAULT_AI_RSS_SOURCES,
    *DEFAULT_MULTI_SOURCE_SEEDS,
    *DEFAULT_PHASE15_SOURCES,
)


_YOUTUBE_CHANNEL_PATH_RE = re.compile(r"^/channel/(UC[A-Za-z0-9_-]{10,})/?$")
_YOUTUBE_CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{10,}$")
_REDDIT_SHORTHAND_RE = re.compile(r"^/?r/([A-Za-z0-9_]{2,32})/?$")
_REDDIT_PATH_RE = re.compile(r"^/r/([A-Za-z0-9_]{2,32})(?:/(hot|new|top|rising)(?:\.json)?)?/?$")
_X_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
_X_RESERVED_PATHS = frozenset(
    {
        "home",
        "explore",
        "notifications",
        "messages",
        "search",
        "settings",
        "i",
        "login",
        "signup",
        "intent",
    }
)


def normalize_youtube_source_url(raw_url: str) -> str:
    """Normalize YouTube channel URLs or Atom feeds into canonical channel feed URLs."""
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or host not in {
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
    }:
        raise ValueError(
            "YouTube Source URL must target youtube.com/channel/UC... "
            "or /feeds/videos.xml?channel_id=UC..."
        )
    if parsed.path == "/feeds/videos.xml":
        params = dict(parse_qsl(parsed.query, keep_blank_values=False))
        channel_id = params.get("channel_id", "").strip()
        if not _YOUTUBE_CHANNEL_ID_RE.match(channel_id):
            raise ValueError("YouTube feed URL must include a valid UC... channel_id.")
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    match = _YOUTUBE_CHANNEL_PATH_RE.match(parsed.path)
    if match:
        return f"https://www.youtube.com/feeds/videos.xml?channel_id={match.group(1)}"
    raise ValueError(
        "YouTube Source URL must use /channel/UC... or /feeds/videos.xml?channel_id=UC..."
    )


def normalize_reddit_source_url(raw_url: str) -> str:
    """Normalize `r/sub` shorthands or Reddit URLs into canonical JSON listing URLs."""
    trimmed = raw_url.strip()
    shorthand = _REDDIT_SHORTHAND_RE.match(trimmed)
    if shorthand:
        return f"https://www.reddit.com/r/{shorthand.group(1)}/hot.json"

    parsed = urlparse(trimmed)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or host not in {
        "reddit.com",
        "www.reddit.com",
        "old.reddit.com",
    }:
        raise ValueError("Reddit Source URL must be `r/<subreddit>` or a reddit.com/r/... URL.")

    match = _REDDIT_PATH_RE.match(parsed.path)
    if not match:
        raise ValueError(
            "Reddit Source URL must target a valid subreddit listing (/r/<subreddit>)."
        )
    subreddit = match.group(1)
    listing = match.group(2) or "hot"
    return f"https://www.reddit.com/r/{subreddit}/{listing}.json"


def normalize_x_kol_source_url(raw_url: str) -> str:
    """Normalize `@handle` or x.com/twitter.com profile URLs into canonical https://x.com/<handle>."""
    trimmed = raw_url.strip()
    if trimmed.startswith("@"):
        handle = trimmed[1:]
        if not _X_HANDLE_RE.match(handle) or handle.lower() in _X_RESERVED_PATHS:
            raise ValueError("X handle must be 1-15 letters, digits, or underscores.")
        return f"https://x.com/{handle}"

    parsed = urlparse(trimmed)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if scheme not in {"http", "https"} or host not in {
        "x.com",
        "www.x.com",
        "twitter.com",
        "www.twitter.com",
    }:
        raise ValueError("X Source URL must be `@handle` or an x.com/<handle> profile URL.")

    segments = [seg for seg in parsed.path.split("/") if seg]
    if len(segments) != 1:
        raise ValueError(
            "X Source URL must point directly to a single user profile (`x.com/<handle>`)."
        )
    handle = segments[0]
    if not _X_HANDLE_RE.match(handle) or handle.lower() in _X_RESERVED_PATHS:
        raise ValueError("X Source URL contains an invalid or reserved handle.")
    return f"https://x.com/{handle}"


def canonicalize_url(raw_url: str) -> str:
    """Normalize HTTP(S) URLs by stripping fragments, default ports, and tracking parameters."""
    trimmed = raw_url.strip()
    parsed = urlparse(trimmed)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must use http or https scheme with a valid host")

    hostname = (parsed.hostname or "").lower()
    formatted_host = f"[{hostname}]" if ":" in hostname else hostname
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = f"{formatted_host}:{port}" if port is not None else formatted_host

    path = parsed.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")

    filtered_params = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=False)
        if not (
            key.lower() in _TRACKING_PARAM_NAMES
            or any(key.lower().startswith(prefix) for prefix in _TRACKING_PARAM_PREFIXES)
        )
    ]
    filtered_params.sort()
    query = urlencode(filtered_params, doseq=True)

    return urlunparse((scheme, netloc, path, "", query, ""))


def compute_url_hash(canonical_url: str) -> str:
    """Return lowercase SHA-256 hex digest of a canonical URL."""
    return hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()


def compute_simhash(text: str) -> int:
    """Compute a deterministic signed 64-bit SimHash suitable for PostgreSQL BIGINT storage."""
    normalized = text.lower()
    tokens = _WORD_RE.findall(normalized)
    if len(tokens) >= 3:
        features = [
            f"{tokens[i]} {tokens[i + 1]} {tokens[i + 2]}" for i in range(len(tokens) - 2)
        ] + tokens
    elif tokens:
        features = tokens
    else:
        features = [normalized[:64]] if normalized else [""]

    bit_weights = [0] * 64
    for feature in features:
        digest = hashlib.sha256(feature.encode("utf-8")).digest()
        feature_hash = int.from_bytes(digest[:8], byteorder="big", signed=False)
        for bit_index in range(64):
            if (feature_hash >> bit_index) & 1:
                bit_weights[bit_index] += 1
            else:
                bit_weights[bit_index] -= 1

    unsigned_simhash = 0
    for bit_index, weight in enumerate(bit_weights):
        if weight > 0:
            unsigned_simhash |= 1 << bit_index

    if unsigned_simhash >= (1 << 63):
        return unsigned_simhash - (1 << 64)
    return unsigned_simhash


def hamming_distance(left: int, right: int) -> int:
    """Count differing bits between two signed 64-bit SimHash fingerprints."""
    mask = (1 << 64) - 1
    return ((left ^ right) & mask).bit_count()


class _SafeHtmlTextExtractor(HTMLParser):
    """Extract readable plain text while discarding script/style/iframe/chrome tags."""

    def __init__(
        self, *, skip_chrome: bool, main_only: bool, preserve_paragraphs: bool = False
    ) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_chrome = skip_chrome
        self._main_only = main_only
        self._preserve_paragraphs = preserve_paragraphs
        self._ignored_depth = 0
        self._main_depth = 0
        self._chunks: list[str] = []

    def _append_break(self, tag: str) -> None:
        if not self._preserve_paragraphs:
            self._chunks.append(" ")
        elif tag == "br":
            self._chunks.append("\n")
        else:
            self._chunks.append("\n\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        if lowered in _IGNORED_HTML_TAGS or (self._skip_chrome and lowered in _CHROME_HTML_TAGS):
            self._ignored_depth += 1
            return
        if self._main_only and lowered in {"article", "main"}:
            self._main_depth += 1
        if lowered in _BLOCK_BREAK_TAGS and self._ignored_depth == 0:
            if not self._main_only or self._main_depth > 0:
                self._append_break(lowered)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in _IGNORED_HTML_TAGS or (self._skip_chrome and lowered in _CHROME_HTML_TAGS):
            if self._ignored_depth > 0:
                self._ignored_depth -= 1
            return
        if self._main_only and lowered in {"article", "main"} and self._main_depth > 0:
            self._main_depth -= 1
        if lowered in _BLOCK_BREAK_TAGS and self._ignored_depth == 0:
            if not self._main_only or self._main_depth > 0:
                self._append_break(lowered)

    def handle_data(self, data: str) -> None:
        if self._ignored_depth > 0:
            return
        if self._main_only and self._main_depth == 0:
            return
        self._chunks.append(data)

    def get_text(self) -> str:
        joined = "".join(self._chunks)
        if not self._preserve_paragraphs:
            return _WHITESPACE_RE.sub(" ", joined).strip()
        collapsed_h = _HORIZONTAL_WS_RE.sub(" ", joined)
        trimmed_lines = _LINE_TRIM_RE.sub("\n", collapsed_h)
        return _MULTI_NEWLINE_RE.sub("\n\n", trimmed_lines).strip()


def sanitize_html_to_text(raw_html: str, *, max_chars: int = 20_000) -> str:
    """Strip HTML tags and executable elements, returning bounded clean plain text."""
    if not raw_html:
        return ""
    parser = _SafeHtmlTextExtractor(skip_chrome=False, main_only=False)
    parser.feed(raw_html)
    parser.close()
    text = parser.get_text()
    return text[:max_chars].strip()


def sanitize_article_body(raw_text: str, *, max_chars: int = 20_000) -> str:
    """Strip any residual HTML/script markup while preserving plain-text paragraph breaks."""
    if not raw_text:
        return ""
    parser = _SafeHtmlTextExtractor(skip_chrome=False, main_only=False, preserve_paragraphs=True)
    parser.feed(raw_text)
    parser.close()
    return parser.get_text()[:max_chars].strip()


def extract_readable_text(raw_html: str, *, max_chars: int = 20_000) -> str:
    """Extract clean article text prioritizing `<article>`/`<main>` and removing chrome."""
    if not raw_html:
        return ""
    focused_parser = _SafeHtmlTextExtractor(skip_chrome=True, main_only=True)
    focused_parser.feed(raw_html)
    focused_parser.close()
    focused_text = focused_parser.get_text()
    if len(focused_text) >= 40:
        return focused_text[:max_chars].strip()

    fallback_parser = _SafeHtmlTextExtractor(skip_chrome=True, main_only=False)
    fallback_parser.feed(raw_html)
    fallback_parser.close()
    return fallback_parser.get_text()[:max_chars].strip()


def is_within_freshness_window(
    published_at: datetime,
    *,
    now: datetime,
    freshness_hours: int,
) -> bool:
    """Verify whether a UTC timestamp falls inside the active freshness window."""
    published_utc = (
        published_at.replace(tzinfo=UTC)
        if published_at.tzinfo is None
        else published_at.astimezone(UTC)
    )
    now_utc = now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
    cutoff = now_utc - timedelta(hours=freshness_hours)
    return published_utc >= cutoff


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Compute cosine similarity in [-1.0, 1.0] between two equal-length float vectors."""
    if len(left) != len(right) or not left:
        return 0.0
    dot = 0.0
    norm_left = 0.0
    norm_right = 0.0
    for lv, rv in zip(left, right, strict=True):
        dot += lv * rv
        norm_left += lv * lv
        norm_right += rv * rv
    if norm_left <= 0.0 or norm_right <= 0.0:
        return 0.0
    return dot / (math.sqrt(norm_left) * math.sqrt(norm_right))


def is_semantic_duplicate(
    similarity: float,
    *,
    candidate_fetched_at: datetime,
    existing_published_at: datetime,
) -> bool:
    """Apply Stage 2 cosine thresholds: >=0.85 overall or >=0.80 within 24 hours."""
    tolerance = 1e-6
    if similarity >= SEMANTIC_DEDUP_OVERALL_THRESHOLD - tolerance:
        return True
    fetched_utc = (
        candidate_fetched_at.replace(tzinfo=UTC)
        if candidate_fetched_at.tzinfo is None
        else candidate_fetched_at.astimezone(UTC)
    )
    published_utc = (
        existing_published_at.replace(tzinfo=UTC)
        if existing_published_at.tzinfo is None
        else existing_published_at.astimezone(UTC)
    )
    within_24h = published_utc >= fetched_utc - timedelta(hours=SEMANTIC_DEDUP_RECENT_HOURS)
    return within_24h and similarity >= SEMANTIC_DEDUP_RECENT_THRESHOLD - tolerance
