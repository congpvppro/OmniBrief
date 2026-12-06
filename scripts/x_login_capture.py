"""Interactive CLI helper capturing X `auth_token` + `ct0` cookies into encrypted DB."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from time import monotonic

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.actor import ActorContext  # noqa: E402
from app.core.config import LlmSettings, Settings  # noqa: E402
from app.infrastructure.database.session import DatabaseManager  # noqa: E402
from app.modules.news.ports import (  # noqa: E402
    CurationInput,
    CurationResult,
    NewsRepository,
    ScraperCredentialRecord,
)
from app.modules.news.repository import SqlNewsRepository  # noqa: E402
from app.modules.news.service import NewsService  # noqa: E402

DEFAULT_X_LOGIN_URL = "https://x.com/i/flow/login"
_TARGET_COOKIE_NAMES = ("auth_token", "ct0")


class _NoopCurator:
    """Minimal curator placeholder for CLI operations that do not execute sync."""

    async def curate(self, candidate: CurationInput) -> CurationResult:
        _ = candidate
        raise NotImplementedError("Curation is not used by x_login_capture CLI.")


def _domain_priority(domain: str) -> int:
    lowered = domain.lower().lstrip(".")
    if lowered == "x.com" or lowered.endswith(".x.com"):
        return 2
    if lowered == "twitter.com" or lowered.endswith(".twitter.com"):
        return 1
    return 0


def extract_x_auth_cookies(raw_cookies: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Extract normalized `auth_token` and `ct0` cookies, preferring `x.com` domains."""
    best_by_name: dict[str, tuple[int, dict[str, object]]] = {}
    for raw in raw_cookies:
        raw_name = raw.get("name")
        raw_value = raw.get("value")
        if not isinstance(raw_name, str) or not isinstance(raw_value, str):
            continue
        name = raw_name.strip()
        value = raw_value.strip()
        if name not in _TARGET_COOKIE_NAMES or not value:
            continue

        raw_domain = raw.get("domain")
        domain = (
            raw_domain.strip() if isinstance(raw_domain, str) and raw_domain.strip() else ".x.com"
        )
        priority = _domain_priority(domain)
        if priority == 0:
            continue

        path = raw.get("path")
        resolved_path = path.strip() if isinstance(path, str) and path.strip() else "/"
        entry: dict[str, object] = {
            "name": name,
            "value": value,
            "domain": ".x.com",
            "path": resolved_path,
        }
        if isinstance(raw.get("secure"), bool):
            entry["secure"] = raw["secure"]
        if isinstance(raw.get("httpOnly"), bool):
            entry["httpOnly"] = raw["httpOnly"]
        same_site = raw.get("sameSite")
        if isinstance(same_site, str) and same_site in {"Strict", "Lax", "None"}:
            entry["sameSite"] = same_site

        existing = best_by_name.get(name)
        if existing is None or priority >= existing[0]:
            best_by_name[name] = (priority, entry)

    if not all(cookie_name in best_by_name for cookie_name in _TARGET_COOKIE_NAMES):
        return []
    return [best_by_name["auth_token"][1], best_by_name["ct0"][1]]


async def capture_x_cookies_interactive(
    *,
    login_url: str = DEFAULT_X_LOGIN_URL,
    timeout_seconds: float = 300.0,
) -> list[dict[str, object]]:
    """Open a visible Chromium window for Owner X login and capture auth cookies."""
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    deadline = monotonic() + max(5.0, timeout_seconds)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=False)
        context = await browser.new_context(viewport={"width": 1280, "height": 860})
        page = await context.new_page()
        try:
            await page.goto(login_url, wait_until="domcontentloaded")
            print(
                "Browser opened for X login. Sign in normally; this script will "
                "detect `auth_token` and `ct0` automatically once login finishes."
            )
            while monotonic() < deadline:
                if page.is_closed():
                    break
                raw_cookies = await context.cookies(["https://x.com", "https://twitter.com"])
                captured = extract_x_auth_cookies(raw_cookies)
                if captured:
                    return captured
                await asyncio.sleep(1.0)
        except PlaywrightError as exc:
            raise RuntimeError(
                "Browser window closed before X login cookies were captured."
            ) from exc
        finally:
            try:
                await context.close()
            finally:
                await browser.close()

    raise TimeoutError(
        f"Timed out after {int(timeout_seconds)}s waiting for X login (`auth_token` + `ct0`)."
    )


async def persist_captured_x_cookies(
    *,
    cookies: Sequence[Mapping[str, object]],
    settings: Settings | None = None,
    repository: NewsRepository | None = None,
    enable_x_sources: bool = False,
) -> tuple[ScraperCredentialRecord, int]:
    """Encrypt and store captured X cookies using the authoritative `NewsService` (`ING-04`)."""
    resolved_settings = settings if settings is not None else Settings(_env_file=REPO_ROOT / ".env")
    db_manager: DatabaseManager | None = None
    resolved_repo: NewsRepository
    if repository is not None:
        resolved_repo = repository
    else:
        db_manager = DatabaseManager(
            database_url=resolved_settings.database_url.get_secret_value(),
            pool_size=2,
            max_overflow=0,
            health_timeout_seconds=resolved_settings.database_health_timeout_seconds,
        )
        resolved_repo = SqlNewsRepository(db_manager.session_factory)

    try:
        news_service = NewsService(
            repository=resolved_repo,
            fetchers={},
            curator=_NoopCurator(),
            settings=resolved_settings,
            llm_settings=LlmSettings(_env_file=None, api_key=None),
        )
        actor = ActorContext(
            user_id=resolved_settings.owner_id,
            email=resolved_settings.owner_email,
            auth_mode="cookie",
        )
        saved = await news_service.save_scraper_credentials(
            actor=actor,
            provider="x",
            cookies=cookies,
        )

        enabled_count = 0
        if enable_x_sources:
            for source in await news_service.list_sources(actor=actor):
                if source.source_type == "x_kol" and not source.is_enabled:
                    await news_service.update_source(
                        actor=actor,
                        source_id=source.id,
                        is_enabled=True,
                    )
                    enabled_count += 1

        return saved, enabled_count
    finally:
        if db_manager is not None:
            await db_manager.dispose()


async def _run_cli(args: argparse.Namespace) -> int:
    cookies = await capture_x_cookies_interactive(
        login_url=args.login_url,
        timeout_seconds=args.timeout,
    )
    saved, enabled_count = await persist_captured_x_cookies(
        cookies=cookies,
        enable_x_sources=args.enable_x_sources,
    )
    print(
        f"Encrypted X credentials saved: status={saved.status}, "
        f"cookies={saved.cookie_count}, enabled_x_sources={enabled_count}"
    )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Open a Playwright Chromium window to log into X, capture `auth_token` + `ct0`, "
            "and store them encrypted in OmniBrief's PostgreSQL database."
        )
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=300.0,
        help="Maximum seconds to wait for manual X login (default: 300).",
    )
    parser.add_argument(
        "--login-url",
        default=DEFAULT_X_LOGIN_URL,
        help=f"Initial X login URL (default: {DEFAULT_X_LOGIN_URL}).",
    )
    parser.add_argument(
        "--enable-x-sources",
        action="store_true",
        help="Automatically enable all configured `x_kol` sources after saving cookies.",
    )
    return parser


def main() -> int:
    """CLI entrypoint for interactive X cookie capture."""
    parser = _build_parser()
    args = parser.parse_args()
    try:
        return asyncio.run(_run_cli(args))
    except (KeyboardInterrupt, TimeoutError, RuntimeError) as exc:
        print(f"X login capture stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
