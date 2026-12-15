"""Standalone FastAPI dev/eval entrypoint for `agent/` (without backend coupling)."""

from __future__ import annotations

from agent.api.server import create_agent_dev_app

__all__ = ["create_agent_dev_app"]
