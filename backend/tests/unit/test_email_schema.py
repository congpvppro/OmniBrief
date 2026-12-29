"""Unit tests verifying Phase 2 Email SQLAlchemy schema and Alembic migration graph."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import DateTime

from app.infrastructure.database.base import Base
from app.modules.email import models as email_models  # noqa: F401


def test_email_models_define_expected_tables_utc_timestamps_and_owner_scoping() -> None:
    expected_tables = {
        "email_connections",
        "emails",
        "email_classifications",
        "email_feedback",
        "email_sync_runs",
        "email_triage_state",
    }
    assert expected_tables.issubset(Base.metadata.tables.keys())

    for table_name in (
        "email_connections",
        "emails",
        "email_feedback",
        "email_sync_runs",
        "email_triage_state",
    ):
        assert "owner_id" in Base.metadata.tables[table_name].c

    for table_name in expected_tables:
        table = Base.metadata.tables[table_name]
        for col in table.c:
            if isinstance(col.type, DateTime):
                assert col.type.timezone is True, f"{table_name}.{col.name} must be TIMESTAMPTZ"

    sync_runs = Base.metadata.tables["email_sync_runs"]
    partial_indexes = [
        idx
        for idx in sync_runs.indexes
        if idx.unique and dict(idx.dialect_options.get("postgresql", {})).get("where") is not None
    ]
    assert len(partial_indexes) == 1


def test_alembic_revision_graph_has_single_head_including_0006() -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    script = ScriptDirectory.from_config(alembic_cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    revisions = {rev.revision for rev in script.walk_revisions()}
    assert "20261207_0006" in revisions


def test_email_classification_check_constraints_match_domain_literals() -> None:
    import re
    from typing import get_args

    from sqlalchemy import CheckConstraint

    from app.modules.email.domain import TopicName, TrayName, TriageProviderName

    table = Base.metadata.tables["email_classifications"]
    by_name = {
        constraint.name: str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint) and constraint.name
    }
    expected = {
        "ck_email_classifications_provider": set(get_args(TriageProviderName)),
        "ck_email_classifications_tray": set(get_args(TrayName)),
        "ck_email_classifications_topic": set(get_args(TopicName)),
    }
    for name, expected_values in expected.items():
        assert name in by_name, f"Missing CheckConstraint {name}"
        found_values = set(re.findall(r"'([^']+)'", by_name[name]))
        assert found_values == expected_values, (
            f"CheckConstraint {name} drift: SQL={found_values} vs Literal={expected_values}"
        )
