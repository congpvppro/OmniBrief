"""Structured JSON logging configuration with sensitive field redaction."""

from __future__ import annotations

import json
import logging
from typing import Any

_REDACTED_KEYS = frozenset(
    {
        "password",
        "owner_password",
        "secret",
        "secret_key",
        "token",
        "cookie",
        "authorization",
        "database_url",
        "api_key",
    }
)


def configure_logging(level: int = logging.INFO) -> None:
    """Initialize process logging for the `omnibrief` logger hierarchy idempotently."""
    app_logger = logging.getLogger("omnibrief")
    app_logger.setLevel(level)
    if not app_logger.handlers:
        handler = logging.StreamHandler()
        handler.setLevel(level)
        handler.setFormatter(logging.Formatter("%(message)s"))
        app_logger.addHandler(handler)
    app_logger.propagate = False


def log_event(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    """Emit a single-line structured JSON log with sensitive keys redacted."""
    safe_fields = {
        key: ("[REDACTED]" if key.lower() in _REDACTED_KEYS else value)
        for key, value in fields.items()
    }
    payload = {"event": event, "level": logging.getLevelName(level), **safe_fields}
    logger.log(level, "%s", json.dumps(payload, default=str))
