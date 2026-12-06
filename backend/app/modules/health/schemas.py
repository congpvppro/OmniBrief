"""Schemas for liveness and readiness health responses."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class LiveHealthResponse(BaseModel):
    """Liveness response indicating the API process can handle HTTP traffic."""

    status: Literal["ok"]
    service: Literal["omnibrief-api"]


class ReadyHealthResponse(BaseModel):
    """Readiness response confirming PostgreSQL connectivity and pgvector availability."""

    status: Literal["ready"]
    database: Literal["ok"]
    pgvector: Literal[True]
