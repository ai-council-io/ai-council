"""Postgres data access for task-workspace-service.

T-WD-003 stands up the session factory + a single ``record_snapshot``
operation that ``GetTaskDiff`` (T-WD-005) calls on cache miss.  All
hot diff/enrichment data lives in Redis (see ``cache.py``); Postgres
is only the audit log of observed (head_sha, wt_hash) identities.
"""

from __future__ import annotations

import uuid

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import async_sessionmaker

from task_workspace_service.models import TaskDiffSnapshot


class TaskWorkspaceRepository:
    def __init__(self, session_factory: async_sessionmaker) -> None:
        self._session_factory = session_factory

    async def record_snapshot(
        self,
        task_id: str,
        head_sha: str,
        working_tree_hash: str,
    ) -> str:
        """Idempotently record a (task_id, head_sha, wt_hash) identity.

        Returns the snapshot id.  Uses ``ON CONFLICT DO NOTHING`` so
        repeat calls (e.g. cache evicted but agent's working tree
        hasn't actually changed) collapse into one row.
        """
        snapshot_id = str(uuid.uuid4())
        stmt = pg_insert(TaskDiffSnapshot).values(
            id=snapshot_id,
            task_id=task_id,
            head_sha=head_sha,
            working_tree_hash=working_tree_hash,
        ).on_conflict_do_nothing(
            index_elements=["task_id", "head_sha", "working_tree_hash"],
        )
        async with self._session_factory() as session, session.begin():
            await session.execute(stmt)
        return snapshot_id
