"""The RPCs over a developer VM's host address and its toolkit: the address an operator sets, the
version an agent reports, an update's start and end (T-VMU).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    BeginToolkitUpdateRequest,
    BeginToolkitUpdateResponse,
    RecordAgentVersionRequest,
    RecordAgentVersionResponse,
    RecordToolkitUpdateResultRequest,
    RecordToolkitUpdateResultResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    SetDeveloperVmHostRequest as SetDeveloperVMHostRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    SetDeveloperVmHostResponse as SetDeveloperVMHostResponse,
)

from state_service.developer_vm_wire import vm_to_proto as _vm_to_proto

if TYPE_CHECKING:
    from state_service.repository import StateRepository


def _is_bracketed_ipv6_only(vm_host: str) -> bool:
    """True iff every ``:`` in ``vm_host`` lives inside ``[...]``.

    Allows IPv6 literal form ``[2001:db8::1]`` while rejecting
    operator paste mistakes like ``192.168.1.50:3000`` (port suffix)
    or bare ``::1`` (unbracketed IPv6 — Caddy upstream parser would
    misread the trailing port colon).
    """
    if not vm_host.startswith("[") or "]" not in vm_host:
        return False
    # Anything after the closing ``]`` must not contain ``:`` (no
    # port suffix on the bracketed literal).
    after_bracket = vm_host.rsplit("]", 1)[1]
    return ":" not in after_bracket


class VmToolkitRpcs:
    """``SetDeveloperVMHost``, ``RecordAgentVersion``, ``BeginToolkitUpdate`` and ``RecordToolkitUpdateResult``."""

    _repo: StateRepository

    async def set_developer_vm_host(
        self,
        set_developer_vm_host_request: SetDeveloperVMHostRequest,
    ) -> SetDeveloperVMHostResponse:
        """Set the operator-supplied network address for the developer's VM.

        Foundation for T10.4.c.2 — Caddy reverse-proxy on Council
        forwards ``<task-id>.preview.<domain>:<port>`` to
        ``<vm_host>:<port>``.  Empty ``vm_host`` clears the column
        (e.g. operator un-configures a VM that lost connectivity);
        T10.4.c.2 surfaces ``"VM has no host configured"`` rather than
        attempting a Caddy route to nothing.

        Validation:
          * ``vm_id`` non-empty.
          * ``vm_host`` ≤ 255 chars (CHECK at SQL too).
          * ``vm_host`` does NOT include a scheme prefix
            (``http://`` / ``https://`` / ``tcp://`` / etc.) — operator
            passes a bare host, Caddy upstream composes
            ``<vm_host>:<port>``.  Scheme prefix would silently produce
            broken upstreams; reject up-front.
        """
        req = set_developer_vm_host_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        vm_host = req.vm_host.strip()
        if len(vm_host) > 255:  # noqa: PLR2004
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"vm_host must be ≤255 chars, got {len(vm_host)}",
            )
        # Reject scheme prefixes — operator passes a bare host.  Match
        # the common protocols + a generic ``scheme://`` shape.
        if "://" in vm_host:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"vm_host must be a bare host (no scheme prefix), got {vm_host!r}",
            )
        # Reject port suffix.  T10.4.c.2 Caddy upstream is composed as
        # ``f"{vm_host}:{port}"`` so a stored ``192.168.1.50:3000``
        # would silently become ``192.168.1.50:3000:80`` and break the
        # reverse-proxy with a confusing connection error rather than
        # a clean validation message.  Common operator paste mistake.
        #
        # Bracketed IPv6 literals (``[::1]``) MUST be allowed even
        # though they contain ``:`` — Caddy's upstream parser handles
        # ``[ipv6]:port`` correctly.  The rule: ``:`` is OK iff it
        # appears only inside ``[...]``.
        if vm_host and ":" in vm_host and not _is_bracketed_ipv6_only(vm_host):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"vm_host must NOT contain a port suffix — port comes "
                f"from request.port in StartDevServer; IPv6 literals "
                f"must be bracketed (``[::1]``).  Got {vm_host!r}",
            )
        # ``actor_id`` (T10.4.followup-c): caps at the AuditLog
        # column width (String(64)) so a malformed caller surfaces
        # as a clean INVALID_ARGUMENT here instead of a mid-
        # transaction Postgres "value too long" error after the
        # SELECT has already run.  Empty string (= no-audit signal)
        # is fine.
        if len(req.actor_id) > 64:  # noqa: PLR2004
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"actor_id must be ≤64 chars, got {len(req.actor_id)}",
            )
        # Empty string → write NULL (operator clears the column).
        # ``if_empty=True`` + empty vm_host is a no-op shape — the
        # guard exists to prevent agent-self-report from overwriting
        # an operator value, not to clear it.  Reject so caller
        # surfaces the misuse early.
        if req.if_empty and not vm_host:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "if_empty=True with empty vm_host is a no-op — pass "
                "an actual value or drop if_empty to clear the column",
            )
        normalised = vm_host or None
        # Audit hook (T10.4.followup-c): only pass actor_id through
        # when the caller threaded one — empty string from the agent-
        # gateway heartbeat forwarder collapses to None so the repo's
        # ``actor_id is not None`` gate skips the SELECT-for-audit
        # round-trip and the audit row write.  Operator-driven
        # api-gateway PUT populates actor_id from the session.
        repo_actor_id: str | None = req.actor_id or None
        vm = await self._repo.set_developer_vm_host(
            req.vm_id, normalised,
            if_empty=req.if_empty, actor_id=repo_actor_id,
        )
        if vm is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        return SetDeveloperVMHostResponse(vm=_vm_to_proto(vm))

    async def record_agent_version(
        self,
        record_agent_version_request: RecordAgentVersionRequest,
    ) -> RecordAgentVersionResponse:
        """Persist the toolkit version the agent reports on AgentHello (T-VMU).

        Called by agent-gateway on every accepted handshake.  Stores the
        content-derived ``installed_bundle_id`` (the basis for the UI's
        current-vs-latest comparison) plus the human display string, and
        folds in a terminal update echo when the VM is mid-update.  Empty
        ``installed_bundle_id`` is accepted (older agent) and stored as
        NULL so the UI shows "unknown" rather than a stale value.
        """
        req = record_agent_version_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        vm = await self._repo.record_agent_version(
            req.vm_id,
            installed_bundle_id=req.installed_bundle_id,
            agent_version=req.agent_version,
            last_update_status=req.last_update_status,
            last_update_error=req.last_update_error,
            last_update_bundle_id=req.last_update_bundle_id,
        )
        if vm is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        return RecordAgentVersionResponse(vm=_vm_to_proto(vm))

    async def begin_toolkit_update(
        self,
        begin_toolkit_update_request: BeginToolkitUpdateRequest,
    ) -> BeginToolkitUpdateResponse:
        """Mark a toolkit update as in flight (T-VMU).

        Flips ``update_status`` to ``updating`` + stamps
        ``requested_bundle_id`` + audit row.  Called by
        ``UpdateToolkitWorkflow`` before dispatching the op to the agent.
        """
        req = begin_toolkit_update_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        if len(req.actor_id) > 64:  # noqa: PLR2004
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"actor_id must be ≤64 chars, got {len(req.actor_id)}",
            )
        vm = await self._repo.begin_toolkit_update(
            req.vm_id, req.target_bundle_id, actor_id=req.actor_id or None,
        )
        if vm is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        return BeginToolkitUpdateResponse(vm=_vm_to_proto(vm))

    async def record_toolkit_update_result(
        self,
        record_toolkit_update_result_request: RecordToolkitUpdateResultRequest,
    ) -> RecordToolkitUpdateResultResponse:
        """Record the terminal outcome of a toolkit update (T-VMU).

        Authoritative terminal write owned by ``UpdateToolkitWorkflow``.
        Writes ``update_status`` + ``update_error`` + ``toolkit_updated_at``
        (and ``installed_bundle_id`` on success) + audit row.
        """
        req = record_toolkit_update_result_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        if not req.status:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "status is required",
            )
        if len(req.actor_id) > 64:  # noqa: PLR2004
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"actor_id must be ≤64 chars, got {len(req.actor_id)}",
            )
        vm = await self._repo.record_toolkit_update_result(
            req.vm_id,
            req.status,
            bundle_id=req.bundle_id,
            error=req.error,
            actor_id=req.actor_id or None,
        )
        if vm is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        return RecordToolkitUpdateResultResponse(vm=_vm_to_proto(vm))
