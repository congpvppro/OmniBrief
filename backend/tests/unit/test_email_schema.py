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
