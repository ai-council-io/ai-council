"""An agent task's row on the store: creation on a VM that can take it, reads and listings, the MR,
session ids and working note, deletion (ADR-025).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from state_service.models import (
    DeveloperVM,
    Project,
    Repository,
    Task,
)
from state_service.row_company import _company_of_project
from state_service.vm_storage import VmNotFoundError, VmRevokedError

logger = logging.getLogger(__name__)


async def _hold_a_vm_that_can_take_a_task(session: AsyncSession, vm_id: str) -> None:
    """Share-lock the VM row for the rest of the transaction, refusing one that cannot take a task.

    ``FOR SHARE`` conflicts with the row lock a revoke's UPDATE takes, so the two serialise:
    either the revoke committed first and is seen here, or it waits for this transaction and
    its abandon sweep then finds the new task. Only ``revoked`` refuses — a ``pending`` or
    ``offline`` agent can still connect (T3.2).
    """
    vm = (
        await session.execute(
            select(DeveloperVM.name, DeveloperVM.enrollment_status)
            .where(DeveloperVM.id == vm_id)
            .with_for_update(read=True),
        )
    ).one_or_none()
    if vm is None:
        raise VmNotFoundError(vm_id)
    if vm.enrollment_status == "revoked":
        raise VmRevokedError(vm.name)


class TaskStorage:
    """The task rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def create_task(
        self,
        *,
        user_id: str,
        project_id: str,
        vm_id: str | None,
        branch: str,
        backend_config: dict[str, Any],
        name: str | None = None,
    ) -> Task:
        """Insert a new task row in status ``created``.

        Server defaults fill ``status='created'`` + ``created_at`` /
        ``updated_at`` — we do not override them so the CHECK/defaults
        stay the single source of truth. ``name`` is optional; an empty
        string at the wire boundary translates to ``None`` here so the
        DB column carries NULL until the user explicitly names the task.

        ``vm_id`` may be ``None``: the column is a nullable FK to
        ``developer_vm`` (a task can be created before a VM is attached, or
        outlive its VM via ``ON DELETE SET NULL``). Workspace-flow callers
        pass a real VM id; ``None`` is for VM-less tasks.

        A named VM must exist and must not be revoked — :class:`VmNotFoundError` /
        :class:`VmRevokedError`, and nothing is written. The VM row is read ``FOR SHARE`` in
        the insert's own transaction: a revoke that already updated it makes this wait and then
        refuse, and one that comes later waits for this commit and abandons the new task with
        the rest. A plain read would let a racing revoke slip between check and insert — the
        foreign-key check does not wait on a revoke, which leaves the key alone.
        """
        async with self._session_factory() as session:
            if vm_id is not None:
                await _hold_a_vm_that_can_take_a_task(session, vm_id)
            row = Task(
                user_id=user_id,
                project_id=project_id,
                vm_id=vm_id,
                branch=branch,
                backend_config=backend_config,
                name=name,
                # The work is the project's tenant's — not the VM's, which may be enrolled
                # in another company (ADR-121).
                company_id=await _company_of_project(session, project_id),
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
        logger.info(
            "Task created: id=%s user=%s project=%s vm=%s",
            row.id, user_id, project_id, vm_id,
        )
        return row

    async def get_task_working_note(self, task_id: str) -> tuple[str, str]:
        """The task's working note and when it was written, or ``("", "")`` (AM-12.1).

        An absent note and an empty one are the same thing to a reader — there is nothing to
        pick up — so they are not distinguished here. That differs from provenance's `recorded`
        flag deliberately: there, "said nothing" and "nothing to say" lead to different
        conclusions about whether a claim can be checked; here both mean "start fresh".
        """
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(Task.working_note, Task.working_note_updated_at).where(
                        Task.id == task_id,
                    ),
                )
            ).one_or_none()
        if row is None:
            return "", ""
        note, written_at = row
        return (note or ""), (written_at.isoformat() if written_at else "")

    async def set_task_working_note(self, task_id: str, note: str) -> bool:
        """Replace the note. Returns False when the task does not exist.

        A full replace, because "freely editable" means the agent restructures the note rather
        than appending forever. The BOUND is enforced by `ai_council_shared.task_note` before
        this is called — a silent database-level cut is the one behaviour AM-12.1 rejects.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(
                    working_note=note or None,
                    working_note_updated_at=datetime.now(UTC),
                ),
            )
            await session.commit()
        # Same ignore as the other rowcount usages in this file (see ~line 268).
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def get_task(self, task_id: str) -> Task | None:
        """Fetch one task row by id, or ``None`` when absent."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Task).where(Task.id == task_id),
            )
            return result.scalar_one_or_none()

    async def update_task(
        self,
        task_id: str,
        *,
        status: str | None = None,
        base_commit: str | None = None,
        stand_path: str | None = None,
        name: str | None = None,
        error_message: str | None = None,
        repo_state: dict | None = None,
    ) -> Task | None:
        """Apply a partial update to a task. Returns the refreshed row or ``None``.

        Any field left as ``None`` is not written — the caller uses
        empty-string ↔ None translation at the servicer boundary. The CHECK
        constraint on ``status`` is the only validation gate; callers pass
        through whatever the workflow decides and let Postgres reject
        garbage.
        """
        changes: dict[str, Any] = {}
        if status is not None:
            changes["status"] = status
        if repo_state is not None:
            changes["repo_state"] = repo_state
        if base_commit is not None:
            changes["base_commit"] = base_commit
        if stand_path is not None:
            changes["stand_path"] = stand_path
        if name is not None:
            changes["name"] = name
        if error_message is not None:
            changes["error_message"] = error_message
        if not changes:
            # Nothing to write — still return the current row for symmetry
            # (caller treats this as "no-op update").
            return await self.get_task(task_id)

        async with self._session_factory() as session:
            existing = await session.execute(
                select(Task).where(Task.id == task_id),
            )
            row = existing.scalar_one_or_none()
            if row is None:
                return None
            for field, value in changes.items():
                setattr(row, field, value)
            await session.commit()
            await session.refresh(row)
        return row

    async def list_tasks(
        self,
        *,
        user_id: str | None = None,
        project_id: str | None = None,
        company_id: str | None = None,
        status_filter: Sequence[str] = (),
    ) -> Sequence[Task]:
        """List tasks matching filters, newest first.

        At least one of ``user_id`` / ``project_id`` must be set — the
        servicer enforces that gate; this method trusts its caller and
        silently returns an unfiltered query if both are None. ``status_filter``
        is an IN-clause; empty means "any status".

        ``company_id`` is the tenant lens (ADR-065). ``None`` means "no WHERE
        clause", and the servicer makes that reachable only through an explicit
        ``all_companies`` scope — a system sweep, never a lost variable.

        The lens is the company of the task's PROJECT, not ``task.company_id``.
        That column records the owner's company at write time (ADR-121) and
        ``move_project_to_company`` relabels only the ``projects`` row, so after
        a project moves the task's own column names the company that no longer
        holds it. Reading through the project also makes this list agree by
        construction with ``GET /projects``, which the Workspace hub uses to
        turn ``project_id`` into a name: before this lens existed, a task from
        another company arrived with a project the caller could not resolve and
        the screen printed a raw UUID.

        The join drops nothing: ``task.project_id`` is NOT NULL with
        ``ON DELETE CASCADE``, so a task without a project row cannot exist
        (pinned in ``TestTheTaskListIsScopedToOneCompany``).
        """
        async with self._session_factory() as session:
            stmt = select(Task).order_by(Task.created_at.desc())
            if user_id:
                stmt = stmt.where(Task.user_id == user_id)
            if project_id:
                stmt = stmt.where(Task.project_id == project_id)
            if company_id:
                stmt = stmt.join(Project, Task.project_id == Project.id).where(
                    Project.company_id == company_id,
                )
            if status_filter:
                stmt = stmt.where(Task.status.in_(list(status_filter)))
            result = await session.execute(stmt)
            return result.scalars().all()

    async def list_tasks_for_poll(
        self,
        status_filter: Sequence[str],
    ) -> Sequence[tuple[Task, Project]]:
        """Cross-user listing of tasks joined with their project (T1.9.b).

        Used exclusively by the ``task_mr_poll`` sweep — the servicer
        gates ``status_filter`` non-emptiness so this method cannot be
        accidentally invoked as a full-table scan.

        Server-side filters:

        * ``task.status`` ∈ ``status_filter`` (caller's responsibility)
        * ``task.mr_provider_id IS NOT NULL`` — tasks without an MR are
          un-pollable (P8.5 sets this before flipping status to
          ``submitted``, but a defensive NULL check keeps the sweep
          robust against hand-mutated rows).
        * ``projects.provider != 'local'`` — legacy rows never have a
          forge-side MR.

        Returns a list of ``(Task, Project)`` tuples — servicer picks
        out only the columns needed for the proto shape, so the ORM
        objects are not returned as-is.
        """
        async with self._session_factory() as session:
            stmt = (
                select(Task, Project)
                .join(Project, Task.project_id == Project.id)
                .options(selectinload(Project.repositories))
                .where(Task.status.in_(list(status_filter)))
                # Legacy single-MR rows (columns) OR multi-repo tasks whose
                # per-repo MR set lives in ``repo_state`` (ADR-046, M5.4).
                # The servicer drops repo_state rows without actual MR
                # entries, so the JSONB coarse filter here only trims the
                # scan, it does not decide pollability.
                .where(
                    or_(
                        and_(
                            Task.mr_provider_id.is_not(None),
                            select(Repository.id)
                            .where(
                                Repository.project_id == Project.id,
                                Repository.provider != "local",
                            )
                            .exists(),
                        ),
                        Task.repo_state.is_not(None),
                    ),
                )
                .order_by(Task.created_at.asc())
            )
            result = await session.execute(stmt)
            return [(row[0], row[1]) for row in result.all()]

    async def set_task_mr(
        self,
        task_id: str,
        **fields: Any,  # noqa: ANN401 — kwargs passthrough to SQLAlchemy column values
    ) -> bool:
        """Update MR tracking columns on a task (T1.9.a, ADR-024).

        ``fields`` must contain at least one of ``mr_provider_id`` /
        ``mr_state`` / ``mr_web_url`` / ``mr_target_branch`` /
        ``mr_last_polled_at`` — the servicer enforces non-emptiness of
        the kwargs dict; this method trusts its caller.

        Returns ``True`` when a row was updated, ``False`` when the task
        was not found (sweep deletion-race tolerance — caller treats this
        as a benign skip rather than an error).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Task).where(Task.id == task_id).values(**fields),
            )
            await session.commit()
            # See repository.set_project_last_polled_sha for the rowcount
            # type-ignore rationale — pyright's overload resolution surfaces
            # the base ``Result`` class that lacks ``rowcount``.
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_task_repo_mr(
        self,
        task_id: str,
        repo_name: str,
        mr_fields: dict[str, str],
        mr_last_polled_at: int = 0,
    ) -> bool:
        """Merge MR fields into ``task.repo_state[repo_name]`` (ADR-046, M5.4).

        Atomic: SELECT ... FOR UPDATE + merge + write inside one
        transaction, so two concurrent per-repo MR writes never clobber
        each other's entries. Only non-empty ``mr_fields`` values are
        merged (empty = leave unchanged, mirroring ``SetTaskMR``).
        ``mr_last_polled_at`` (non-zero) stamps the COLUMN — the poll
        timestamp stays task-level.

        Returns ``False`` when the task row is gone (sweep race).
        """
        async with self._session_factory() as session:
            row = await session.execute(
                select(Task).where(Task.id == task_id).with_for_update(),
            )
            task = row.scalar_one_or_none()
            if task is None:
                return False
            state = dict(task.repo_state or {})
            entry = dict(state.get(repo_name) or {})
            for key, value in mr_fields.items():
                if value:
                    entry[key] = value
            state[repo_name] = entry
            values: dict[str, Any] = {"repo_state": state}
            if mr_last_polled_at:
                values["mr_last_polled_at"] = datetime.fromtimestamp(
                    mr_last_polled_at, tz=UTC,
                )
            await session.execute(
                update(Task).where(Task.id == task_id).values(**values),
            )
            await session.commit()
            return True

    async def set_task_session_id(
        self, task_id: str, session_id: str | None,
    ) -> bool:
        """Set the runner-side ``session_id`` on a task (P6.5, T6.10.e).

        ``session_id=None`` (or empty string at the servicer layer) clears
        the column to NULL — used when re-clone (T2.6) evicts the on-disk
        session.

        Returns ``True`` on a successful update, ``False`` when the task
        was not found.  The unknown-task case is benign: re-clone races
        with task deletion can reach this code with a stale id.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(session_id=session_id),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_task_mentor_session_id(
        self, task_id: str, mentor_session_id: str | None,
    ) -> bool:
        """Set the MENTOR session id on a task (mentor/worker dual-session).

        Mirrors :meth:`set_task_session_id` but writes ``mentor_session_id``,
        keeping the worker (``session_id``) and mentor sessions independent.
        ``None`` clears the column. Returns ``True`` when a row was updated.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Task)
                .where(Task.id == task_id)
                .values(mentor_session_id=mentor_session_id),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def delete_task(self, task_id: str, user_id: str) -> bool:
        """Delete a task. Returns ``True`` when a row was removed.

        The ``user_id`` gate is applied in the DELETE WHERE clause so we
        never leak existence of tasks belonging to another user — the
        caller sees ``False`` equally for "does not exist" and
        "not yours".
        """
        async with self._session_factory() as session:
            result = await session.execute(
                delete(Task).where(
                    Task.id == task_id,
                    Task.user_id == user_id,
                ),
            )
            await session.commit()
            # See existing "rowcount on Result[Any]" pattern; baseline ignore.
            deleted = int(result.rowcount)  # type: ignore[attr-defined]
        if deleted:
            logger.info("Task deleted: id=%s user=%s", task_id, user_id)
        return deleted > 0
