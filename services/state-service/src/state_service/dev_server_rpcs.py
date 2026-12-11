"""The dev-server RPCs: register, status update, unregister, get and list (T10.4).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    DevServer as ProtoDevServer,
)
from ai_council_proto.ai_council.state.v1 import (
    GetDevServerRequest,
    GetDevServerResponse,
    ListDevServersRequest,
    ListDevServersResponse,
    RegisterDevServerRequest,
    RegisterDevServerResponse,
    UnregisterDevServerRequest,
    UnregisterDevServerResponse,
    UpdateDevServerStatusRequest,
    UpdateDevServerStatusResponse,
)

from state_service.models import (
    DevServer,
)

if TYPE_CHECKING:
    from state_service.repository import StateRepository


def _dev_server_to_proto(row: DevServer) -> ProtoDevServer:
    """Map ORM :class:`DevServer` → proto ``DevServer`` (T10.4.b, P10).

    Timestamps go as int64 epoch seconds (matches the rest of
    state-service's wire convention).  Nullable columns (exit_code,
    error_message) map to proto zero / empty-string sentinels —
    operator distinguishes "no exit yet" via ``status`` (starting /
    running) rather than a nullable exit_code branch.
    """
    return ProtoDevServer(
        task_id=row.task_id,
        vm_id=row.vm_id,
        port=row.port,
        pid=row.pid,
        status=row.status,
        started_at=int(row.started_at.timestamp()) if row.started_at else 0,
        updated_at=int(row.updated_at.timestamp()) if row.updated_at else 0,
        exit_code=row.exit_code if row.exit_code is not None else 0,
        error_message=row.error_message or "",
        # Model B preview only — NULL columns map to empty-string sentinels.
        container_host=row.container_host or "",
        entrypoints_json=row.entrypoints or "",
    )


class DevServerRpcs:
    """Registering, updating, unregistering, reading and listing a task's dev servers."""

    _repo: StateRepository

    async def register_dev_server(
        self,
        register_dev_server_request: RegisterDevServerRequest,
    ) -> RegisterDevServerResponse:
        req = register_dev_server_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        # Same range gate as the agent (T10.4.a) and the SQL CHECK
        # constraint.  Triple-defence so a bug in any layer surfaces as a
        # clean INVALID_ARGUMENT here rather than an IntegrityError
        # leaking through.
        if req.port < 1024 or req.port > 65535:  # noqa: PLR2004
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"port {req.port} out of range (1024..65535)",
            )
        if req.pid <= 0:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"pid must be positive, got {req.pid}",
            )
        if req.started_at <= 0:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "started_at must be a positive epoch second",
            )

        started_at = datetime.fromtimestamp(req.started_at, tz=UTC)
        row = await self._repo.register_dev_server(
            task_id=req.task_id,
            vm_id=req.vm_id,
            port=req.port,
            pid=req.pid,
            started_at=started_at,
            # Model B preview only — empty in host mode (repo maps to NULL).
            container_host=req.container_host,
            entrypoints_json=req.entrypoints_json,
        )
        # T10.4.followup-e L1: the repo's INSERT-ON-CONFLICT-WHERE keeps
        # rows in ``starting``/``running`` un-overwritten and returns
        # ``None`` to signal that an active lifecycle holds the slot.
        # Map to ALREADY_EXISTS so the orchestrator can fail the Start
        # activity cleanly (the servicer pre-flight check normally
        # catches this; this is the DB-layer backstop on a race).
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS,
                f"dev_server has an active row for task {req.task_id}",
            )
        return RegisterDevServerResponse(dev_server=_dev_server_to_proto(row))

    async def update_dev_server_status(
        self,
        update_dev_server_status_request: UpdateDevServerStatusRequest,
    ) -> UpdateDevServerStatusResponse:
        req = update_dev_server_status_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        # Status vocabulary mirrors the SQL CHECK + T10.4.a proto enum.
        # The proto's no-NULL semantics mean "starting" is a valid value
        # callers can write — but in practice ``Register`` sets it and
        # ``Update`` is only used for forward transitions.  We don't
        # gate transitions here (no state-machine enforcement) because
        # the orchestrator activity owns that logic; we just enforce
        # vocabulary.
        valid_statuses = {"starting", "running", "stopped", "crashed"}
        if req.status not in valid_statuses:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"status must be one of {sorted(valid_statuses)}, "
                f"got {req.status!r}",
            )

        # Semantic invariant: ``exit_code`` + ``error_message`` are
        # meaningful ONLY when status is terminal (``stopped`` /
        # ``crashed``).  For ``starting`` / ``running`` we force them
        # to NULL regardless of what the caller serialised — proto's
        # int32 has no NULL representation so a caller doing
        # ``UpdateDevServerStatus(status="running")`` without setting
        # ``exit_code`` would otherwise send the proto default 0 and
        # overwrite a previously-meaningful ``exit_code`` in the DB
        # (e.g. a stale 137 from a prior crashed → restart flow,
        # though that transition isn't supposed to happen — we still
        # guard against the silent overwrite class of bug).  Symmetric
        # treatment of ``error_message`` prevents the same shape of
        # stale-value carryover.
        if req.status in ("starting", "running"):
            exit_code_to_write: int | None = None
            error_message_to_write: str | None = None
        else:
            # status in ('stopped', 'crashed') — pass caller's values
            # through.  ``exit_code=0`` is a legitimate clean-exit
            # signal here; empty error_message normalises to NULL at
            # the repo boundary.
            exit_code_to_write = req.exit_code
            error_message_to_write = req.error_message or None
        # T10.4.followup-e L1: caller-supplied state-machine guard.
        # Empty list = unconditional back-compat (reconciliation sweep).
        # When non-empty, the repo rejects the write if the row is not
        # in the expected set and returns ``None`` — we surface that as
        # the boolean ``not_in_expected_state`` flag instead of NOT_FOUND
        # so the caller can distinguish "row gone" from "row changed
        # state between read and write".
        expected_from = (
            tuple(req.expected_from_statuses)
            if req.expected_from_statuses
            else None
        )
        row = await self._repo.update_dev_server_status(
            task_id=req.task_id,
            status=req.status,
            exit_code=exit_code_to_write,
            error_message=error_message_to_write,
            expected_from_statuses=expected_from,
        )
        if row is None:
            existing = await self._repo.get_dev_server(req.task_id)
            if existing is None:
                raise grpclib.GRPCError(
                    grpclib.const.Status.NOT_FOUND,
                    f"dev_server not found for task {req.task_id}",
                )
            # Row exists but failed the gate (expected_from mismatch or
            # disallowed-transition guard) — surface as a soft signal
            # rather than NOT_FOUND so callers retry / re-evaluate.
            return UpdateDevServerStatusResponse(
                not_in_expected_state=True,
            )
        return UpdateDevServerStatusResponse(dev_server=_dev_server_to_proto(row))

    async def unregister_dev_server(
        self,
        unregister_dev_server_request: UnregisterDevServerRequest,
    ) -> UnregisterDevServerResponse:
        req = unregister_dev_server_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        # T10.4.followup-e L1: optional gate on status set.  Empty list =
        # unconditional back-compat (Stop activity normal path and
        # reconciliation sweep both rely on this).  Start activity's
        # failure-cleanup passes the appropriate filter to avoid racing
        # a parallel Stop into deleting the wrong row.
        expected = (
            tuple(req.expected_statuses)
            if req.expected_statuses
            else None
        )
        deleted = await self._repo.unregister_dev_server(
            req.task_id, expected_statuses=expected,
        )
        return UnregisterDevServerResponse(deleted=deleted)

    async def get_dev_server(
        self,
        get_dev_server_request: GetDevServerRequest,
    ) -> GetDevServerResponse:
        req = get_dev_server_request
        if not req.task_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "task_id is required",
            )
        row = await self._repo.get_dev_server(req.task_id)
        if row is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"dev_server not found for task {req.task_id}",
            )
        return GetDevServerResponse(dev_server=_dev_server_to_proto(row))

    async def list_dev_servers(
        self,
        list_dev_servers_request: ListDevServersRequest,
    ) -> ListDevServersResponse:
        req = list_dev_servers_request
        # Reject empty filter — accidental full-table scan would be a
        # bug at the caller, not a useful query (the reconciliation
        # sweep always specifies ('starting', 'running')).
        status_filter = [s for s in req.status_filter if s.strip()]
        if not status_filter:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "status_filter must contain at least one non-empty value",
            )
        valid_statuses = {"starting", "running", "stopped", "crashed"}
        for s in status_filter:
            if s not in valid_statuses:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    f"unknown status in filter: {s!r}",
                )
        rows = await self._repo.list_dev_servers_by_status(status_filter)
        return ListDevServersResponse(
            dev_servers=[_dev_server_to_proto(r) for r in rows],
        )
