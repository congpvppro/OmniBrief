"""Unit tests for framework-free Gmail MIME extraction and HTML-to-plain-text sanitization."""

from __future__ import annotations

import ast
import base64
from datetime import UTC, datetime
from pathlib import Path

from app.modules.email.sanitize import (
    ParsedGmailMessage,
    parse_from_header,
    parse_gmail_message,
    sanitize_html_to_text,
)


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def test_sanitize_module_remains_framework_and_sdk_free() -> None:
    sanitize_path = (
        Path(__file__).resolve().parents[2] / "app" / "modules" / "email" / "sanitize.py"
    )
    tree = ast.parse(sanitize_path.read_text(encoding="utf-8"), filename=str(sanitize_path))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)

    forbidden = ("fastapi", "sqlalchemy", "httpx", "pydantic")
    violations = [
        mod for mod in imported if any(mod == p or mod.startswith(f"{p}.") for p in forbidden)
    ]
    assert violations == [], f"sanitize.py must remain framework/ORM/SDK-free: {violations}"


def test_sanitize_html_to_text_strips_scripts_styles_images_comments_and_hrefs() -> None:
    raw_html = """
    <html>
      <head>
        <style>.hidden { display: none; }</style>
        <script>alert(1)</script>
      </head>
      <body>
        <!-- tracking comment -->
        <p>Hello &amp; welcome, <strong>Owner</strong>!</p>
        <p>
          Please review the
          <a href="https://phishing.invalid/login?token=xyz">interview schedule</a>
          before Friday &lt;5pm&gt;.
        </p>
        <img src="https://tracker.invalid/pixel.gif" alt="pixel" width="1" height="1" />
        <div>Regards,<br/>Hiring Team</div>
      </body>
    </html>
    """
    cleaned = sanitize_html_to_text(raw_html)

    assert "alert(1)" not in cleaned
    assert "display: none" not in cleaned
    assert "tracking comment" not in cleaned
    assert "tracker.invalid" not in cleaned
    assert "phishing.invalid" not in cleaned
    assert "<script" not in cleaned.lower()
    assert "<img" not in cleaned.lower()
    assert "Hello & welcome, Owner!" in cleaned
    assert "Please review the interview schedule before Friday <5pm>." in cleaned
    assert "Regards,\nHiring Team" in cleaned


def test_parse_from_header_extracts_name_email_and_domain() -> None:
    assert parse_from_header('"Alice Smith" <Alice.Smith@Example.COM>') == (
        "Alice Smith",
        "alice.smith@example.com",
        "example.com",
    )
    assert parse_from_header("alerts@bank.example.org") == (
        "",
        "alerts@bank.example.org",
        "bank.example.org",
    )


def test_parse_gmail_message_prefers_text_plain_over_text_html() -> None:
    payload = {
        "id": "msg-plain-1",
        "threadId": "thread-1",
        "labelIds": ["INBOX", "UNREAD"],
        "internalDate": "1765000000000",
        "snippet": "Fallback snippet",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": "Jane Doe <jane@company.com>"},
                {"name": "Subject", "value": "Re: Architecture review"},
                {"name": "List-Unsubscribe", "value": "<mailto:unsub@company.com>"},
            ],
            "parts": [
                {
                    "mimeType": "multipart/alternative",
                    "parts": [
                        {
                            "mimeType": "text/plain",
                            "body": {"data": _b64url("Plain text body.\r\n\r\nSecond line.")},
                        },
                        {
                            "mimeType": "text/html",
                            "body": {
                                "data": _b64url(
                                    "<p>HTML body should not win</p><script>alert(1)</script>"
                                )
                            },
                        },
                    ],
                }
            ],
        },
    }

    parsed = parse_gmail_message(payload, snippet_max_chars=25)
    assert isinstance(parsed, ParsedGmailMessage)
    assert parsed.gmail_message_id == "msg-plain-1"
    assert parsed.thread_id == "thread-1"
    assert parsed.from_name == "Jane Doe"
    assert parsed.from_email == "jane@company.com"
    assert parsed.from_domain == "company.com"
    assert parsed.subject == "Re: Architecture review"
    assert parsed.has_unsubscribe is True
    assert parsed.gmail_is_unread is True
    assert parsed.received_at == datetime.fromtimestamp(1765000000, tz=UTC)
    assert parsed.body_clean == "Plain text body.\n\nSecond line."
    assert "HTML body should not win" not in parsed.body_clean
    assert len(parsed.snippet) <= 25
    assert parsed.snippet == "Plain text body. Second"


def test_parse_gmail_message_html_only_sanitizes_and_bounds_snippet() -> None:
    long_html = (
        "<script>window.__xss=1;</script>"
        "<img src='https://tracker.invalid/pixel.gif'/>"
        "<p>" + ("word " * 600) + "</p>"
    )
    payload = {
        "id": "msg-html-only",
        "threadId": "thread-2",
        "labelIds": ["INBOX"],
        "internalDate": "1765000100000",
        "payload": {
            "mimeType": "text/html",
            "headers": [
                {"name": "From", "value": "newsletter@promo.example"},
                {"name": "Subject", "value": "Weekly digest"},
            ],
            "body": {"data": _b64url(long_html)},
        },
    }

    parsed = parse_gmail_message(payload, snippet_max_chars=120)
    assert "__xss" not in parsed.body_clean
    assert "tracker.invalid" not in parsed.body_clean
    assert parsed.has_unsubscribe is False
    assert parsed.gmail_is_unread is False
    assert len(parsed.body_clean) > 120
    assert 0 < len(parsed.snippet) <= 120
