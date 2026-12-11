"""The agent task RPCs: create, read, update, list, delete, the MR, session ids, the poll listing and
the working note (ADR-025).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    CreateTaskRequest,
    CreateTaskResponse,
    DeleteTaskRequest,
    DeleteTaskResponse,
    GetTaskRequest,
    GetTaskResponse,
    ListTasksForPollRequest,
    ListTasksForPollResponse,
    ListTasksRequest,
    ListTasksResponse,
    SetTaskMentorSessionIdRequest,
    SetTaskMentorSessionIdResponse,
    SetTaskMrRequest,
    SetTaskMrResponse,
    SetTaskSessionIdRequest,
    SetTaskSessionIdResponse,
    SetTaskWorkingNoteRequest,
    SubmittedTaskForPoll,
    TaskWorkingNoteRequest,
    TaskWorkingNoteResponse,
    UpdateTaskRequest,
    UpdateTaskResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    Task as ProtoTask,
)
from ai_council_shared.task_note import NoteTooLargeError, prepare_note
from ai_council_shared.tenant_scope import company_filter

from state_service.models import (
    Project,
    Task,
)
from state_service.vm_storage import VmNotFoundError, VmRevokedError

if TYPE_CHECKING:
    from state_service.repository import StateRepository

logger = logging.getLogger(__name__)


# Canonical MR state vocabulary (T1.9.a, ADR-024). Mirrors ``ForgeMRState``
# (forge.proto) minus the UNSPECIFIED zero-value, and matches migration
# 012's ``ck_task_mr_state`` CHECK constraint on the column.
_MR_STATE_VOCAB: frozenset[str] = frozenset(
    {"open", "merged", "closed", "locked"},
)


def _first_forge_provider(project: Project) -> str:
    """Provider of the project's first forge repository (M8.1)."""
    for r in project.__dict__.get("repositories") or []:
        if (r.provider or "local") != "local":
            return r.provider
    return ""


def _first_forge_repo_id(project: Project) -> str:
    for r in project.__dict__.get("repositories") or []:
        if (r.provider or "local") != "local":
            return r.provider_repo_id or ""
    return ""


def _build_repo_mrs(task: Task, project: Project) -> list[dict[str, str]]:
    """Per-repo MR set of a multi-repo task (ADR-046, M5.4).

    Joins ``task.repo_state`` entries carrying an MR with the project's
    repositories (by name) for the forge identity. Entries whose repo no
    longer exists on the project (removed mid-flight) are skipped — the
    sweep cannot poll an MR without its forge identity.
    """
    state = task.repo_state or {}
    if not isinstance(state, dict):
        return []
    repos_by_name = {r.name: r for r in getattr(project, "repositories", [])}
    out: list[dict[str, str]] = []
    for name, entry in sorted(state.items()):
        if not isinstance(entry, dict):
            continue
        mr_id = str(entry.get("mr_provider_id") or "")
        if not mr_id:
            continue
        repo = repos_by_name.get(name)
        if repo is None or not repo.provider or repo.provider == "local":
            continue
        out.append({
            "repo_name": name,
            "provider": repo.provider,
            "provider_repo_id": repo.provider_repo_id or "",
            "mr_provider_id": mr_id,
            "mr_state": str(entry.get("mr_state") or ""),
        })
    return out


def _task_to_proto(row: Task) -> ProtoTask:
    """Map ORM :class:`Task` → proto ``Task`` (T4.2.a, ADR-025).

    Empty strings encode NULL-able fields (vm_id / base_commit / stand_path)
    so the wire shape has no nullable branches.  ``backend_config`` ships as
    JSON-encoded string for the same reason the VM's metadata does — the
    proto layer doesn't need to mirror the JSONB shape, and runners parse it
    with ``json.loads``.
    """
    return ProtoTask(
        id=row.id,
        user_id=row.user_id,
        project_id=row.project_id,
        vm_id=row.vm_id or "",
        branch=row.branch,
        base_commit=row.base_commit or "",
        stand_path=row.stand_path or "",
        status=row.status,
        backend_config_json=json.dumps(row.backend_config or {}),
        created_at=int(row.created_at.timestamp()) if row.created_at else 0,
        updated_at=int(row.updated_at.timestamp()) if row.updated_at else 0,
        # MR tracking (T1.9.a, ADR-024). NULL → empty string / 0 to keep
        # the wire shape free of nullable branches.
        mr_provider_id=row.mr_provider_id or "",
        mr_state=row.mr_state or "",
        mr_web_url=row.mr_web_url or "",
        repo_state_json=json.dumps(row.repo_state) if row.repo_state else "",
        mr_target_branch=row.mr_target_branch or "",
        mr_last_polled_at=(
            int(row.mr_last_polled_at.timestamp())
            if row.mr_last_polled_at else 0
        ),
        # Workspace chat session (P6.5, T6.10.e). NULL → empty string on
        # the wire — keeps the proto shape free of nullable branches.
        session_id=row.session_id or "",
        # Mentor session for the mentor/worker dual-session flow (migration
        # 026). NULL → empty string on the wire.
        mentor_session_id=row.mentor_session_id or "",
        # User-editable name (migration 017). NULL → empty string on the
        # wire; UI promotes empty back to "no name" via fallback display.
        name=row.name or "",
        # Failure reason captured by the workflow on terminal abandon
        # (migration 018). NULL → empty string on the wire.
        error_message=row.error_message or "",
    )


class TaskRpcs:
    """Task CRUD, MR and session ids, the poll listing and the working note."""

    _repo: StateRepository

    async def create_task(
        self,
        create_task_request: CreateTaskRequest,
    ) -> CreateTaskResponse:
        """Insert a new task row in status ``created``.

        Validates that user_id, project_id, vm_id and branch are non-empty.
        ``backend_config_json`` is parsed as JSON — empty string becomes
        ``{}``. Bad JSON is rejected with ``INVALID_ARGUMENT`` rather than
        letting the DB hit a type error. The VM is judged with the insert: an
        unknown one is ``NOT_FOUND``, a revoked one ``FAILED_PRECONDITION``
        naming it (the gateway answers 409 with this text). An unknown user or
        project still reaches the INSERT as a foreign-key violation →
        grpclib's default ``UNKNOWN``; the gateway resolves both before calling.
        """
        req = create_task_request
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        if not req.branch or not req.branch.strip():
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "branch is required",
            )
        backend_config: dict[str, Any] = {}
        if req.backend_config_json:
            try:
                parsed = json.loads(req.backend_config_json)
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    f"backend_config_json is not valid JSON: {exc}",
                ) from exc
            if not isinstance(parsed, dict):
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    "backend_config_json must decode to a JSON object",
                )
            backend_config = parsed

        # Optional name — empty string at the wire boundary becomes
        # NULL in the DB column. Trim + cap defensively at 200 chars
        # to match the column constraint; over-long input is truncated
        # silently rather than rejected, since the dialog already gates
        # length on the UI side.
        raw_name = (req.name or "").strip()
        name: str | None = raw_name[:200] if raw_name else None

        try:
            row = await self._repo.create_task(
                user_id=req.user_id,
                project_id=req.project_id,
                vm_id=req.vm_id,
                branch=req.branch.strip(),
                backend_config=backend_config,
                name=name,
            )
        except VmNotFoundError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "VM not found",
            ) from exc
        except VmRevokedError as exc:
            # The person reads this sentence verbatim in the New Task dialog.
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                f"VM '{exc.vm_name}' was revoked: its agent can no longer connect, so a task "
                "there would never start. Pick another VM, or enroll the machine again "
                "(Settings → Developer VMs).",
            ) from exc
        return CreateTaskResponse(task=_task_to_proto(row))

    async def get_task(
        self,
        get_task_request: GetTaskRequest,
    ) -> GetTaskResponse:
        """Fetch a single task row by id.  ``NOT_FOUND`` on miss."""
        req = get_task_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        row = await self._repo.get_task(req.task_id)
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Task not found: {req.task_id}",
            )
        return GetTaskResponse(task=_task_to_proto(row))

    async def update_task(
        self,
        update_task_request: UpdateTaskRequest,
    ) -> UpdateTaskResponse:
        """Apply a partial update (status / base_commit / stand_path).

        Empty strings mean "leave unchanged". No-op requests (all three
        empty) still return the current row; the DB CHECK constraint
        rejects invalid ``status`` values and surfaces as an
        ``IntegrityError`` propagated as ``UNKNOWN`` — same cost/benefit
        trade-off as ``create_task``.  ``NOT_FOUND`` when the id does not
        exist.
        """
        req = update_task_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        # ``name`` follows the same empty-string-= -leave-unchanged
        # convention as the other fields; clearing a name back to NULL
        # is intentionally not exposed (UI rename dialog enforces a
        # non-empty input on submit).
        new_name = (req.name or "").strip()[:200] if req.name else ""
        # ``error_message`` follows the same empty-string convention.
        # Trim whitespace defensively (the workflow concatenates upstream
        # messages — they sometimes carry trailing newlines).
        error_message = (req.error_message or "").strip() or None
        repo_state: dict | None = None
        if req.repo_state_json:
            try:
                loaded = json.loads(req.repo_state_json)
                if isinstance(loaded, dict):
                    repo_state = loaded
            except ValueError:
                logger.warning("update_task: invalid repo_state_json ignored")
        row = await self._repo.update_task(
            req.task_id,
            status=req.status or None,
            base_commit=req.base_commit or None,
            stand_path=req.stand_path or None,
            name=new_name or None,
            error_message=error_message,
            repo_state=repo_state,
        )
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Task not found: {req.task_id}",
            )
        return UpdateTaskResponse(task=_task_to_proto(row))

    async def list_tasks(
        self,
        list_tasks_request: ListTasksRequest,
    ) -> ListTasksResponse:
        """List tasks matching filters, newest first.

        At least one of ``user_id`` / ``project_id`` must be non-empty — we
        never return the entire table. ``status_filter`` is ORed at the DB
        layer (``status IN (...)``); empty list = any status.
        """
        req = list_tasks_request
        # ADR-041 / ADR-065: the caller states its tenant lens, and it is read
        # in its own statement BEFORE any other work — Python resolves
        # ``self._repo`` before evaluating arguments, so inlining this into the
        # call below would make "refuse before doing anything" accidental.
        #
        # ``user_id`` is NOT a tenant filter: one person belongs to several
        # companies, so a user-only listing returned every company's tasks and
        # the Workspace Task Manifest of one company showed another's work.
        company_id = company_filter(req.scope)
        if not req.user_id and not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "at least one of user_id / project_id is required",
            )
        # Filter out empty-string entries the UI might send — matches the
        # same defensive normalisation we do on ``scopes`` for developer VMs.
        statuses = tuple(s for s in req.status_filter if s)
        rows = await self._repo.list_tasks(
            user_id=req.user_id or None,
            project_id=req.project_id or None,
            company_id=company_id,
            status_filter=statuses,
        )
        return ListTasksResponse(tasks=[_task_to_proto(r) for r in rows])

    async def delete_task(
        self,
        delete_task_request: DeleteTaskRequest,
    ) -> DeleteTaskResponse:
        """Delete a task row (row-level only; VM-side rm is agent's job).

        Ownership gate: the row must belong to ``user_id``.  We surface
        ``deleted=false`` for both "missing" and "not yours" so enumeration
        cannot leak other users' tasks — same discipline as the
        ``RevokeDeveloperVM`` flow (T3.3.a).
        """
        req = delete_task_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        deleted = await self._repo.delete_task(req.task_id, req.user_id)
        return DeleteTaskResponse(deleted=deleted)

    async def set_task_mr(
        self, set_task_mr_request: SetTaskMrRequest,
    ) -> SetTaskMrResponse:
        """Update MR tracking columns on a task (T1.9.a, ADR-024).

        Partial-update shape: empty strings on string fields and ``0`` on
        ``mr_last_polled_at`` mean "leave unchanged".  Validates the
        mr_state vocabulary, column-length caps, and refuses an all-empty
        request body (caller bug rather than silent no-op).  Returns
        ``updated=false`` when the row was deleted between sweep listing
        and this write — benign race for the T1.9 sweep, no NOT_FOUND.
        """
        req = set_task_mr_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if req.mr_state and req.mr_state not in _MR_STATE_VOCAB:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"mr_state must be one of {sorted(_MR_STATE_VOCAB)}",
            )
        # Column-length pre-checks — same shape as set_project_last_polled_sha.
        # Reject before the DB so the user-facing error is a clean validation
        # failure, not an IntegrityError surfaced as UNKNOWN.
        if len(req.mr_provider_id) > 255:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "mr_provider_id must be ≤255 chars",
            )
        if len(req.mr_web_url) > 1024:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "mr_web_url must be ≤1024 chars",
            )
        if len(req.mr_target_branch) > 255:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "mr_target_branch must be ≤255 chars",
            )
        if req.mr_last_polled_at < 0:
            # 0 means "leave unchanged"; negatives are unambiguously a bug.
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "mr_last_polled_at must be ≥0",
            )

        # Build the kwargs the repo will receive — only explicitly-set
        # fields land here, so a sweep that touches just mr_state +
        # mr_last_polled_at never overwrites P8.5's mr_provider_id.
        kwargs: dict[str, Any] = {}
        if req.mr_provider_id:
            kwargs["mr_provider_id"] = req.mr_provider_id
        if req.mr_state:
            kwargs["mr_state"] = req.mr_state
        if req.mr_web_url:
            kwargs["mr_web_url"] = req.mr_web_url
        if req.mr_target_branch:
            kwargs["mr_target_branch"] = req.mr_target_branch
        if req.mr_last_polled_at > 0:
            kwargs["mr_last_polled_at"] = datetime.fromtimestamp(
                req.mr_last_polled_at, tz=UTC,
            )

        if not kwargs:
            # All fields empty / zero — the call has no effect.  Treat as
            # caller bug: T1.9 sweep always sets at least mr_state +
            # mr_last_polled_at; P8.5 always sets mr_provider_id +
            # mr_web_url + mr_state.
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "set_task_mr requires at least one MR field to update",
            )

        if req.repo_name:
            # ADR-046 (M5.4): merge the MR fields into the per-repo entry
            # of ``task.repo_state`` (atomic server-side). The poll
            # timestamp stays column-level.
            mr_fields = {
                k: v for k, v in (
                    ("mr_provider_id", req.mr_provider_id),
                    ("mr_state", req.mr_state),
                    ("mr_web_url", req.mr_web_url),
                    ("mr_target_branch", req.mr_target_branch),
                ) if v
            }
            updated = await self._repo.set_task_repo_mr(
                req.task_id,
                req.repo_name,
                mr_fields,
                mr_last_polled_at=req.mr_last_polled_at,
            )
            return SetTaskMrResponse(updated=updated)

        updated = await self._repo.set_task_mr(req.task_id, **kwargs)
        return SetTaskMrResponse(updated=updated)

    async def set_task_session_id(
        self, set_task_session_id_request: SetTaskSessionIdRequest,
    ) -> SetTaskSessionIdResponse:
        """Persist the runner-side session id on a task (P6.5, T6.10.e).

        Empty ``session_id`` clears the column to NULL — used when
        re-clone (T2.6) evicts the on-disk session.  Length-cap matches
        the migration's ``VARCHAR(128)``.

        Returns ``updated=False`` when the task row was deleted between
        the writer's read and write (benign race; same shape as
        ``set_task_mr`` and ``set_project_last_polled_sha``).  No
        ``NOT_FOUND`` status — caller treats absent rows as "session no
        longer matters".
        """
        req = set_task_session_id_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if len(req.session_id) > 128:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "session_id must be ≤128 chars",
            )
        # Empty string at the wire layer maps to NULL in the DB column —
        # the dual-state (NULL = no session, non-empty = active session)
        # is preserved end-to-end.
        new_value: str | None = req.session_id or None
        updated = await self._repo.set_task_session_id(
            req.task_id, new_value,
        )
        return SetTaskSessionIdResponse(updated=updated)

    async def set_task_mentor_session_id(
        self, set_task_mentor_session_id_request: SetTaskMentorSessionIdRequest,
    ) -> SetTaskMentorSessionIdResponse:
        """Persist the MENTOR session id on a task (mentor/worker flow).

        Mirrors :meth:`set_task_session_id` exactly, writing the independent
        ``mentor_session_id`` column. Empty string clears it to NULL.
        """
        req = set_task_mentor_session_id_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if len(req.mentor_session_id) > 128:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "mentor_session_id must be ≤128 chars",
            )
        new_value: str | None = req.mentor_session_id or None
        updated = await self._repo.set_task_mentor_session_id(
            req.task_id, new_value,
        )
        return SetTaskMentorSessionIdResponse(updated=updated)

    async def list_tasks_for_poll(
        self, list_tasks_for_poll_request: ListTasksForPollRequest,
    ) -> ListTasksForPollResponse:
        """Cross-user listing of tasks for the ``task_mr_poll`` sweep (T1.9.b).

        Server joins ``task`` ↔ ``projects`` and returns only the fields
        the sweep needs — keeps Temporal history payloads small. The
        only validation is non-empty ``status_filter``: allowing empty
        would quietly turn this into a full-table scan across all
        statuses on every sweep cycle.
        """
        req = list_tasks_for_poll_request
        statuses = tuple(s for s in req.status_filter if s)
        if not statuses:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "status_filter is required (non-empty)",
            )
        rows = await self._repo.list_tasks_for_poll(status_filter=statuses)
        tasks: list[SubmittedTaskForPoll] = []
        for t, p in rows:
            repo_mrs = _build_repo_mrs(t, p)
            has_forge_repo = any(
                (r.provider or "local") != "local"
                for r in p.__dict__.get("repositories") or []
            )
            legacy_pollable = bool(t.mr_provider_id and has_forge_repo)
            if not repo_mrs and not legacy_pollable:
                # repo_state without MR entries (working-state only) —
                # nothing to poll on this row.
                continue
            tasks.append(SubmittedTaskForPoll(
                task_id=t.id,
                user_id=t.user_id,
                provider=_first_forge_provider(p),
                provider_repo_id=_first_forge_repo_id(p),
                mr_provider_id=t.mr_provider_id or "",
                mr_state=t.mr_state or "",
                repo_mrs_json=json.dumps(repo_mrs) if repo_mrs else "",
            ))
        return ListTasksForPollResponse(tasks=tasks)

    async def get_task_working_note(
        self, task_working_note_request: TaskWorkingNoteRequest,
    ) -> TaskWorkingNoteResponse:
        """The note and its age. `found=False` for an unknown task."""
        req = task_working_note_request
        task = await self._repo.get_task(req.task_id)
        if task is None:
            return TaskWorkingNoteResponse(found=False)
        note, written_at = await self._repo.get_task_working_note(req.task_id)
        return TaskWorkingNoteResponse(note=note, updated_at=written_at, found=True)

    async def set_task_working_note(
        self, set_task_working_note_request: SetTaskWorkingNoteRequest,
    ) -> TaskWorkingNoteResponse:
        """Replace the note.

        The size bound is applied HERE rather than trusted from the caller: this is the last
        place before the database, and a note that arrived over the wire has not been through
        `prepare_note`. Over the cap is `INVALID_ARGUMENT` carrying both numbers, so the agent
        trims deliberately instead of having its work cut.
        """
        req = set_task_working_note_request
        try:
            prepared = prepare_note(req.note)
        except NoteTooLargeError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, str(exc),
            ) from exc
        if not await self._repo.set_task_working_note(req.task_id, prepared.content):
            return TaskWorkingNoteResponse(found=False)
        note, written_at = await self._repo.get_task_working_note(req.task_id)
        return TaskWorkingNoteResponse(note=note, updated_at=written_at, found=True)
