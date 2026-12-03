"""SQLAlchemy declarative base shared across domain persistence models."""

from __future__ import annotations

from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """Declarative ORM base for Alembic metadata discovery."""
