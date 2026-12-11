"""A developer VM on the wire: the ORM row as proto, and the checks on what a request says about one.

Its own module so every VM RPC mixin and the storage that shapes a VM share one mapping.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime

import grpclib
from ai_council_proto.ai_council.state.v1 import DeveloperVm as ProtoDeveloperVM
from ai_council_proto.ai_council.state.v1 import VmAgentTokenState

from state_service.models import DeveloperVM

#: The local agent on the Council server that the installation registers (RN-5.2).
COUNCIL_HOST = "council_host"

#: Where an agent may run (RN-5.2): a developer's machine, or the local agent on the Council
#: server. Mirrored by ``Placement`` in api_gateway.schemas.vms.
VM_PLACEMENTS: tuple[str, ...] = ("vm", COUNCIL_HOST)

#: The ledger's word for an agent token (``VmTokenStorage.vm_agent_token_state``) on the wire;
#: "" is a read that did not ask about a token.
TOKEN_STATES: dict[str, VmAgentTokenState] = {
    "": VmAgentTokenState.UNSPECIFIED,
    "live": VmAgentTokenState.LIVE,
    "revoked": VmAgentTokenState.REVOKED,
    "unknown": VmAgentTokenState.UNKNOWN,
}


def require_placement(value: str) -> str:
    """The placement a create asks for; empty is a developer machine, anything unknown refused."""
    placement = value or "vm"
    if placement not in VM_PLACEMENTS:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"placement must be one of {', '.join(VM_PLACEMENTS)}, got {placement!r}",
        )
    return placement


def require_future_expiry(epoch_seconds: int) -> datetime:
    """A token's absolute expiry, refused unless it lies ahead — 0 and negatives included."""
    expires_at = datetime.fromtimestamp(max(epoch_seconds, 0), tz=UTC)
    if expires_at <= datetime.now(UTC):
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "expires_at must be in the future",
        )
    return expires_at


def placement_of(vm: DeveloperVM) -> str:
    """The stored placement; a row from before the field is a developer machine."""
    placement = (vm.vm_metadata or {}).get("placement")
    return placement if placement in VM_PLACEMENTS else "vm"


def _epoch(moment: datetime | None) -> int:
    """Epoch seconds on the wire; 0 is ``NULL`` in the column."""
    return int(moment.timestamp()) if moment else 0


def vm_to_proto(vm: DeveloperVM) -> ProtoDeveloperVM:
    """Map ORM :class:`DeveloperVM` → proto ``DeveloperVm`` (T3.3.a).

    Timestamp fields go over the wire as int64 epoch seconds — 0 means
    ``NULL`` at the DB level. ``metadata`` ships as JSON-encoded string
    so the proto layer doesn't need to mirror the JSONB shape; UI reads
    it through ``JSON.parse``.
    """
    return ProtoDeveloperVM(
        id=vm.id,
        user_id=vm.user_id,
        name=vm.name,
        enrollment_status=vm.enrollment_status,
        first_connected_at=_epoch(vm.first_connected_at),
        last_seen_at=_epoch(vm.last_seen_at),
        revoked_at=_epoch(vm.revoked_at),
        metadata_json=json.dumps(vm.vm_metadata or {}),
        created_at=_epoch(vm.created_at),
        # T10.4.c.0 — empty string when not configured.  T10.4.c.2
        # ``StartDevServer`` activity branches on this to fail-fast
        # before reaching the Caddy admin API.
        vm_host=vm.vm_host or "",
        # T-VMU — toolkit version tracking.  Empty string = unknown /
        # not-yet-reported; epoch seconds 0 = no update has run.
        installed_bundle_id=vm.installed_bundle_id or "",
        agent_version=vm.agent_version or "",
        update_status=vm.update_status or "",
        update_error=vm.update_error or "",
        updated_at=_epoch(vm.toolkit_updated_at),
        requested_bundle_id=vm.requested_bundle_id or "",
        # ADR-041 phase 7.2 — tenant the VM belongs to; drives the agent's company scope.
        company_id=vm.company_id or "",
        placement=placement_of(vm),
        shared_company_ids=list(vm.shared_company_ids or []),
        # Host resources, latest reading. ``resources_at=0`` is the ONLY signal
        # that the rest are meaningless — a VM that has never reported. The
        # values themselves cannot carry it, because 0 % CPU on an idle box is a
        # real measurement, so a consumer must branch on the timestamp.
        cpu_pct=vm.cpu_pct or 0.0,
        mem_used_bytes=vm.mem_used_bytes or 0,
        mem_total_bytes=vm.mem_total_bytes or 0,
        disk_used_bytes=vm.disk_used_bytes or 0,
        disk_total_bytes=vm.disk_total_bytes or 0,
        resources_at=_epoch(vm.resources_at),
    )
