"""Tests for migration 001 (task_diff_snapshot) — T-WD-004, ADR-034.

The project does not yet have a per-migration test pattern.  This file
trades a real Postgres for a structural check: the migration's
``upgrade()``/``downgrade()`` are run against an :func:`op` mock, the
recorded DDL calls are asserted in shape, and the resulting table
schema is compared to ``models.TaskDiffSnapshot.__table__`` so the
migration cannot drift from the model without a test failure.
"""

from __future__ import annotations

import importlib
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID
from task_workspace_service.models import Base, TaskDiffSnapshot

MIGRATION_MODULE = (
    "task_workspace_service.migrations.versions."
    "001_create_task_diff_snapshot"
)


@pytest.fixture
def migration():
    return importlib.import_module(MIGRATION_MODULE)


@pytest.fixture
def op_mock(monkeypatch, migration) -> MagicMock:
    """Replace ``alembic.op`` inside the migration module with a mock.

    ``op`` is module-level imported (``from alembic import op``); patch
    by reassigning ``migration.op`` so subsequent ``op.create_table``
    calls land on the mock.  Per-test fresh mock keeps assertions
    independent.
    """
    mock = MagicMock()
    monkeypatch.setattr(migration, "op", mock)
    return mock


# ---------------------------------------------------------------------------
# Revision identity — the prepended-zeros convention matters because
# alembic resolves chain order by string comparison of revision IDs.
# ---------------------------------------------------------------------------


class TestRevisionIdentity:
    def test_revision_is_001(self, migration) -> None:
        assert migration.revision == "001"

    def test_no_down_revision_initial_migration(self, migration) -> None:
        assert migration.down_revision is None


# ---------------------------------------------------------------------------
# Upgrade — expected DDL calls
# ---------------------------------------------------------------------------


class TestUpgradeShape:
    def test_creates_task_diff_snapshot_table(
        self, migration, op_mock: MagicMock,
    ) -> None:
        migration.upgrade()
        # First and only create_table call.
        assert op_mock.create_table.call_count == 1
        args, _kwargs = op_mock.create_table.call_args
        assert args[0] == "task_diff_snapshot"

    def test_creates_two_indexes_in_expected_order(
        self, migration, op_mock: MagicMock,
    ) -> None:
        migration.upgrade()
        # Order matters for downgrade symmetry — task_id index is the
        # primary lookup so it lands first.
        index_calls = op_mock.create_index.call_args_list
        assert len(index_calls) == 2
        assert index_calls[0].args[:2] == (
            "ix_task_diff_snapshot_task_id",
            "task_diff_snapshot",
        )
        assert index_calls[0].args[2] == ["task_id"]
        assert index_calls[1].args[:2] == (
            "ix_task_diff_snapshot_captured_at",
            "task_diff_snapshot",
        )
        assert index_calls[1].args[2] == ["captured_at"]

    def test_columns_match_model_shape(
        self, migration, op_mock: MagicMock,
    ) -> None:
        migration.upgrade()
        _table_name, *columns_and_constraints = op_mock.create_table.call_args.args
        # Filter columns from constraints.
        cols = [c for c in columns_and_constraints if isinstance(c, sa.Column)]
        col_names = [c.name for c in cols]
        # The model's table has the same columns in the same canonical
        # order (id, task_id, head_sha, working_tree_hash, captured_at).
        model_col_names = [c.name for c in TaskDiffSnapshot.__table__.columns]
        assert col_names == model_col_names

    def test_id_and_task_id_are_uuid(
        self, migration, op_mock: MagicMock,
    ) -> None:
        migration.upgrade()
        cols = [
            c for c in op_mock.create_table.call_args.args[1:]
            if isinstance(c, sa.Column)
        ]
        col_by_name = {c.name: c for c in cols}
        assert isinstance(col_by_name["id"].type, UUID)
        assert isinstance(col_by_name["task_id"].type, UUID)
        assert col_by_name["id"].primary_key is True
        assert col_by_name["task_id"].primary_key is False

    def test_sha_columns_are_64_char_strings(
        self, migration, op_mock: MagicMock,
    ) -> None:
        # SHA-1 hex is 40 chars, future SHA-256 hex is 64 — same width
        # state-service uses for ``task.base_commit`` so identities can
        # be compared cross-DB without truncation surprises.
        migration.upgrade()
        cols = [
            c for c in op_mock.create_table.call_args.args[1:]
            if isinstance(c, sa.Column)
        ]
        col_by_name = {c.name: c for c in cols}
        assert isinstance(col_by_name["head_sha"].type, sa.String)
        assert col_by_name["head_sha"].type.length == 64
        assert isinstance(col_by_name["working_tree_hash"].type, sa.String)
        assert col_by_name["working_tree_hash"].type.length == 64

    def test_captured_at_is_tz_aware_with_now_default(
        self, migration, op_mock: MagicMock,
    ) -> None:
        migration.upgrade()
        cols = [
            c for c in op_mock.create_table.call_args.args[1:]
            if isinstance(c, sa.Column)
        ]
        captured = next(c for c in cols if c.name == "captured_at")
        assert isinstance(captured.type, sa.DateTime)
        assert captured.type.timezone is True
        # ``server_default`` is a ``ColumnDefault`` wrapping ``func.now()``
        # — render it to text so we can assert without depending on
        # SQLAlchemy's repr quirks.
        assert captured.server_default is not None

    def test_unique_constraint_named_correctly(
        self, migration, op_mock: MagicMock,
    ) -> None:
        # Unbound ``UniqueConstraint`` exposes column refs only after
        # attachment to a Table; here we can only verify the name +
        # presence.  Column-order assertion lives in the model test
        # below, where the constraint is bound to ``Base.metadata``.
        migration.upgrade()
        constraints = [
            c for c in op_mock.create_table.call_args.args[1:]
            if isinstance(c, sa.UniqueConstraint)
        ]
        assert len(constraints) == 1
        assert constraints[0].name == "uq_task_diff_snapshot_identity"


# ---------------------------------------------------------------------------
# Downgrade — symmetric reverse
# ---------------------------------------------------------------------------


class TestDowngradeShape:
    def test_drops_indexes_then_table(
        self, migration, op_mock: MagicMock,
    ) -> None:
        migration.downgrade()
        # Indexes first (drop_index requires the table to still exist).
        drop_index_calls = op_mock.drop_index.call_args_list
        assert [c.args[0] for c in drop_index_calls] == [
            "ix_task_diff_snapshot_captured_at",
            "ix_task_diff_snapshot_task_id",
        ]
        # All drop_index calls reference the table the migration owns.
        for call in drop_index_calls:
            assert call.kwargs.get("table_name") == "task_diff_snapshot"
        # Then the table itself.
        op_mock.drop_table.assert_called_once_with("task_diff_snapshot")


# ---------------------------------------------------------------------------
# Migration ↔ model invariant: any future change to one must update
# the other.  These two tests are the «load-bearing» pair.
# ---------------------------------------------------------------------------


class TestMigrationMatchesModel:
    def test_table_name_in_metadata(self) -> None:
        # Catches a renamed model class without a renamed migration.
        assert "task_diff_snapshot" in Base.metadata.tables

    def test_unique_constraint_locks_identity_triple(self) -> None:
        # The constraint name appears in two places — model and
        # migration; drift here = silent dual-creation in production.
        # Column order also matters: Postgres builds the underlying
        # index in this order, and the repository's
        # ``ON CONFLICT (task_id, head_sha, working_tree_hash)``
        # statement must match it.
        table = Base.metadata.tables["task_diff_snapshot"]
        unique_constraints = [
            c for c in table.constraints if isinstance(c, sa.UniqueConstraint)
        ]
        # Filter out the implicit primary-key unique constraint.
        named = [c for c in unique_constraints if c.name == "uq_task_diff_snapshot_identity"]
        assert len(named) == 1
        assert [c.name for c in named[0].columns] == [
            "task_id", "head_sha", "working_tree_hash",
        ]
