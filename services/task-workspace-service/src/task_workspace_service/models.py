"""SQLAlchemy models for task-workspace-service (ADR-034).

This service intentionally holds **only** the audit/snapshot table —
the diff body and enrichment payload live in Redis under content-hash
keys.  Postgres records WHEN we observed each (head_sha, working_tree_hash)
identity, not WHAT it contained, so MR review can later answer
«what was the working-tree state at the moment the user clicked Push»
without us paying storage cost on every keystroke.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Declarative base for the task-workspace-service Postgres schema."""


class TaskDiffSnapshot(Base):
    """One observed (head_sha, working_tree_hash) identity for a task.

    Inserted on every cache miss (when ``GetTaskDiff`` actually pulls
    from the agent and stores a fresh body in Redis).  Purely for audit
    and point-in-time MR review — Redis remains the source of the diff
    bytes.
    """

    __tablename__ = "task_diff_snapshot"
    __table_args__ = (
        UniqueConstraint(
            "task_id",
            "head_sha",
            "working_tree_hash",
            name="uq_task_diff_snapshot_identity",
        ),
    )

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    # NOT a foreign key — state-service owns the canonical ``task`` table
    # in a different database (ADR-010 «database per service»).  The
    # value is the same UUID; cross-DB referential integrity is enforced
    # at the application layer.
    task_id: Mapped[str] = mapped_column(UUID(as_uuid=False), nullable=False, index=True)
    head_sha: Mapped[str] = mapped_column(String(64), nullable=False)
    working_tree_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        index=True,
    )
