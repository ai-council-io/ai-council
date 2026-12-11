"""Initial telemetry schema.

Creates four tables — two partitioned by month (``mcp_tool_call`` and
``client_hook_event``) and two regular (``agent_session``,
``session_outcome``). Generated columns, JSONB, ARRAY types and
partitioning require raw SQL (the SQLAlchemy DSL cannot express
``PARTITION BY RANGE`` at migration time).

Initial partitions cover the previous, current and next calendar month
so a fresh install can accept writes immediately. The
``ArchiveOldPartitionsWorkflow`` in the orchestrator (phase 0.F) is
responsible for rolling new partitions forward and archiving old ones.

Revision ID: 001
Revises:
Create Date: 2026-04-09
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _month_bounds(year: int, month: int) -> tuple[str, str]:
    """Return (inclusive_start, exclusive_end) as ISO-date strings."""
    start = datetime(year, month, 1, tzinfo=UTC)
    end = (
        datetime(year + 1, 1, 1, tzinfo=UTC)
        if month == 12
        else datetime(year, month + 1, 1, tzinfo=UTC)
    )
    return start.date().isoformat(), end.date().isoformat()


def _adjacent_months(reference: datetime) -> list[tuple[int, int]]:
    """Return (year, month) tuples for prev/current/next month."""
    y, m = reference.year, reference.month
    prev_y, prev_m = (y - 1, 12) if m == 1 else (y, m - 1)
    next_y, next_m = (y + 1, 1) if m == 12 else (y, m + 1)
    return [(prev_y, prev_m), (y, m), (next_y, next_m)]


def _create_month_partitions(parent: str, time_col: str) -> None:
    """Create initial month partitions for a partitioned parent table."""
    now = datetime.now(UTC)
    for year, month in _adjacent_months(now):
        start, end = _month_bounds(year, month)
        partition = f"{parent}_y{year:04d}m{month:02d}"
        op.execute(
            f"CREATE TABLE IF NOT EXISTS {partition} "
            f"PARTITION OF {parent} "
            f"FOR VALUES FROM ('{start}') TO ('{end}')"
        )


def upgrade() -> None:
    # --- mcp_tool_call (partitioned by month on started_at) ---
    op.execute(
        """
        CREATE TABLE mcp_tool_call (
            id BIGSERIAL NOT NULL,
            started_at TIMESTAMPTZ NOT NULL,
            session_id TEXT NOT NULL,
            project_id UUID,
            user_id UUID,
            tool_name TEXT NOT NULL,
            client_name TEXT,
            client_version TEXT,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            success BOOLEAN NOT NULL,
            error_type TEXT,
            request_size_bytes INTEGER,
            response_size_bytes INTEGER,
            estimated_input_tokens INTEGER,
            estimated_output_tokens INTEGER,
            args_hash TEXT,
            args_fingerprint JSONB,
            feature_flags JSONB,
            mcp_profile TEXT,
            active_modes TEXT[],
            PRIMARY KEY (id, started_at)
        ) PARTITION BY RANGE (started_at)
        """
    )
    op.execute(
        "CREATE INDEX ix_mcp_tool_call_session_started "
        "ON mcp_tool_call (session_id, started_at)"
    )
    op.execute(
        "CREATE INDEX ix_mcp_tool_call_project_tool_started "
        "ON mcp_tool_call (project_id, tool_name, started_at DESC)"
    )
    op.execute(
        "CREATE INDEX ix_mcp_tool_call_user_started "
        "ON mcp_tool_call (user_id, started_at DESC)"
    )
    op.execute(
        "CREATE INDEX ix_mcp_tool_call_tool_failures "
        "ON mcp_tool_call (tool_name, success) WHERE success = false"
    )
    _create_month_partitions("mcp_tool_call", "started_at")

    # --- agent_session (not partitioned) ---
    op.execute(
        """
        CREATE TABLE agent_session (
            session_id TEXT PRIMARY KEY,
            project_id UUID,
            user_id UUID,
            client_name TEXT,
            started_at TIMESTAMPTZ NOT NULL,
            last_activity_at TIMESTAMPTZ NOT NULL,
            ended_at TIMESTAMPTZ,
            git_head_start TEXT,
            git_status_start TEXT[],
            git_head_end TEXT,
            git_status_end TEXT[],
            edited_files TEXT[],
            feature_flags_snapshot JSONB
        )
        """
    )
    op.execute(
        "CREATE INDEX ix_agent_session_user_started "
        "ON agent_session (user_id, started_at DESC)"
    )
    op.execute(
        "CREATE INDEX ix_agent_session_project_started "
        "ON agent_session (project_id, started_at DESC)"
    )

    # --- session_outcome (not partitioned, 1:1 with agent_session) ---
    op.execute(
        """
        CREATE TABLE session_outcome (
            session_id TEXT PRIMARY KEY
                REFERENCES agent_session(session_id) ON DELETE CASCADE,
            smells_before INTEGER,
            smells_after INTEGER,
            smells_introduced INTEGER
                GENERATED ALWAYS AS (smells_after - smells_before) STORED,
            smells_introduced_fqns TEXT[],
            smells_resolved_fqns TEXT[],
            conventions_violated_must INTEGER,
            conventions_violated_should INTEGER,
            violations_detail JSONB,
            knowledge_entries_created INTEGER,
            conventions_created INTEGER,
            files_touched_again_24h TEXT[],
            rework_rate DOUBLE PRECISION,
            total_mcp_calls INTEGER,
            unique_tools_used INTEGER,
            pre_edit_check_performed BOOLEAN,
            reflection_tools_used INTEGER,
            reanalysis_duration_ms INTEGER,
            measured_at TIMESTAMPTZ NOT NULL
        )
        """
    )

    # --- client_hook_event (partitioned by month on occurred_at) ---
    op.execute(
        """
        CREATE TABLE client_hook_event (
            id BIGSERIAL NOT NULL,
            occurred_at TIMESTAMPTZ NOT NULL,
            session_id TEXT NOT NULL,
            user_id UUID,
            event_type VARCHAR(64) NOT NULL,
            payload JSONB,
            PRIMARY KEY (id, occurred_at)
        ) PARTITION BY RANGE (occurred_at)
        """
    )
    op.execute(
        "CREATE INDEX ix_client_hook_event_session_occurred "
        "ON client_hook_event (session_id, occurred_at)"
    )
    op.execute(
        "CREATE INDEX ix_client_hook_event_user_occurred "
        "ON client_hook_event (user_id, occurred_at DESC)"
    )
    _create_month_partitions("client_hook_event", "occurred_at")


def downgrade() -> None:
    # Drop in reverse dependency order. Partitions drop with the parent.
    op.execute("DROP TABLE IF EXISTS client_hook_event CASCADE")
    op.execute("DROP TABLE IF EXISTS session_outcome CASCADE")
    op.execute("DROP TABLE IF EXISTS agent_session CASCADE")
    op.execute("DROP TABLE IF EXISTS mcp_tool_call CASCADE")
