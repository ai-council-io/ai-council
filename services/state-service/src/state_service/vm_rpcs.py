"""The developer VM RPCs: enrolment, listings, revocation, deletion, the heartbeat, resource samples and
the silence sweep (ADR-025).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    CreateDeveloperVmRequest,
    CreateDeveloperVmResponse,
    DeleteDeveloperVmRequest,
    DeleteDeveloperVmResponse,
    ExpireStaleDeveloperVMsRequest,
    ExpireStaleDeveloperVMsResponse,
    ListDeveloperVMsRequest,
    ListDeveloperVMsResponse,
    ListVmResourceSamplesRequest,
    ListVmResourceSamplesResponse,
    ListVmToolkitStatesRequest,
    ListVmToolkitStatesResponse,
    RevokeDeveloperVmRequest,
    RevokeDeveloperVmResponse,
    UpdateDeveloperVmLastSeenRequest,
    UpdateDeveloperVmLastSeenResponse,
    VmResourceSamplePoint,
    VmToolkitState,
)
from ai_council_shared.tenant_scope import company_filter

from state_service.developer_vm_wire import require_future_expiry, require_placement
from state_service.developer_vm_wire import vm_to_proto as _vm_to_proto

if TYPE_CHECKING:
    from state_service.repository import StateRepository


class VmRpcs:
    """Enrolment, listing, revocation, deletion, heartbeat, resource samples and the silence sweep of developer VMs."""

    _repo: StateRepository

    async def create_developer_vm(
        self,
        create_developer_vm_request: CreateDeveloperVmRequest,
    ) -> CreateDeveloperVmResponse:
        """Atomic create of developer_vm + vm_agent_token ledger row.

        The JWT itself is encoded on the api-gateway side (it owns the
        signing key). This RPC returns the ``token_jti`` the caller must
        embed in the JWT plus the canonicalised scope list for symmetry.
        """
        req = create_developer_vm_request
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        if not req.name or not req.name.strip():
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "name is required",
            )
        if not req.scopes:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "scopes must not be empty",
            )
        expires_at_dt = require_future_expiry(req.expires_at)
        # Canonicalise scopes: strip/dedupe/sort so the JWT payload is
        # deterministic across renewals and the DB column holds the same
        # shape the caller gets back.
        scopes = sorted({s.strip() for s in req.scopes if s and s.strip()})
        if not scopes:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "scopes must contain at least one non-empty value",
            )
        vm, jti, stored_expires_at = await self._repo.create_developer_vm_with_token(
            user_id=req.user_id,
            name=req.name.strip(),
            scopes=scopes,
            expires_at=expires_at_dt,
            company_id=req.company_id or None,
            placement=require_placement(req.placement),
        )
        return CreateDeveloperVmResponse(
            vm=_vm_to_proto(vm),
            token_jti=jti,
            expires_at=int(stored_expires_at.timestamp()),
            scopes=scopes,
        )

    async def list_developer_v_ms(
        self,
        list_developer_v_ms_request: ListDeveloperVMsRequest,
    ) -> ListDeveloperVMsResponse:
        """List VMs owned by the calling user, newest first.

        Method name ``list_developer_v_ms`` matches betterproto's auto-
        generated mapping of ``ListDeveloperVMs`` → snake_case with the
        internal capital cluster split into ``_v_ms``. The RPC on the
        wire is still ``ListDeveloperVMs``.
        """
        req = list_developer_v_ms_request
        # ADR-041 phase 8.1: list by company (gateway filters to owner/granted) or by
        # owner (legacy). At least one scope is required.
        if not req.user_id and not req.company_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "user_id or company_id is required",
            )
        rows = await self._repo.list_developer_vms(
            user_id=req.user_id, company_id=req.company_id or None,
        )
        return ListDeveloperVMsResponse(vms=[_vm_to_proto(r) for r in rows])

    async def list_vm_toolkit_states(
        self,
        list_vm_toolkit_states_request: ListVmToolkitStatesRequest,
    ) -> ListVmToolkitStatesResponse:
        """Fleet-wide agent-bundle state, for the toolkit-drift check.

        ``company_filter`` raises INVALID_ARGUMENT on an unscoped request, in its own
        statement before anything else happens: an absent lens must refuse, never widen
        (ADR-065).
        """
        company_id = company_filter(list_vm_toolkit_states_request.scope)
        rows = await self._repo.list_vm_toolkit_states(company_id=company_id)
        return ListVmToolkitStatesResponse(
            vms=[
                VmToolkitState(
                    vm_id=r.id,
                    vm_name=r.name or "",
                    enrollment_status=r.enrollment_status or "",
                    installed_bundle_id=r.installed_bundle_id or "",
                )
                for r in rows
            ],
        )

    async def revoke_developer_vm(
        self,
        revoke_developer_vm_request: RevokeDeveloperVmRequest,
    ) -> RevokeDeveloperVmResponse:
        """Revoke the VM + cascade onto its live tokens. ``NOT_FOUND`` on miss."""
        req = revoke_developer_vm_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        existed, tokens_revoked = await self._repo.revoke_developer_vm(
            req.vm_id, req.user_id,
        )
        if not existed:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        return RevokeDeveloperVmResponse(tokens_revoked=tokens_revoked)

    async def delete_developer_vm(
        self,
        delete_developer_vm_request: DeleteDeveloperVmRequest,
    ) -> DeleteDeveloperVmResponse:
        """Permanently delete a revoked VM + cascade its tokens.

        ``NOT_FOUND`` when the VM is missing or owned by another user.
        ``FAILED_PRECONDITION`` when the VM exists but is not yet
        revoked — the operator must revoke first (cutting agent access)
        before the dead record can be purged from the list.
        """
        req = delete_developer_vm_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        if not req.user_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "user_id is required",
            )
        existed, was_revoked, tokens_deleted = await self._repo.delete_developer_vm(
            req.vm_id, req.user_id,
        )
        if not existed:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        if not was_revoked:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "Developer VM must be revoked before it can be deleted",
            )
        return DeleteDeveloperVmResponse(tokens_deleted=tokens_deleted)

    async def update_developer_vm_last_seen(
        self,
        update_developer_vm_last_seen_request: UpdateDeveloperVmLastSeenRequest,
    ) -> UpdateDeveloperVmLastSeenResponse:
        """Record a heartbeat — ``last_seen_at=now()`` + maybe flip online.

        ``revoked`` status is preserved so a VM whose token was revoked
        mid-session cannot re-activate itself by continuing to heartbeat
        — agent-gateway closes the stream when it observes the revoked
        status on the next heartbeat.
        """
        req = update_developer_vm_last_seen_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        # Presence, not contents: an agent predating resource telemetry sends no
        # sample, and passing None leaves the stored reading alone rather than
        # blanking a good one. A sample that IS present is authoritative in every
        # field, zeros included.
        sample = req.resources
        resources = (
            {
                "cpu_pct": sample.cpu_pct,
                "mem_used_bytes": sample.mem_used_bytes,
                "mem_total_bytes": sample.mem_total_bytes,
                "disk_used_bytes": sample.disk_used_bytes,
                "disk_total_bytes": sample.disk_total_bytes,
            }
            if sample is not None
            else None
        )
        vm = await self._repo.update_developer_vm_last_seen(req.vm_id, resources)
        if vm is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        return UpdateDeveloperVmLastSeenResponse(vm=_vm_to_proto(vm))

    async def list_vm_resource_samples(
        self,
        list_vm_resource_samples_request: ListVmResourceSamplesRequest,
    ) -> ListVmResourceSamplesResponse:
        """The VM's retained readings — one hour, one a minute, oldest first.

        An unknown VM answers with an EMPTY series rather than NOT_FOUND: a chart
        asking for history it has none of is a normal state (a VM that has never
        reported), not a caller error, and the VM's own existence is already
        established by the row the caller listed it from.

        A zero in a sample is a measured zero — a row exists only because a
        reading arrived — so unlike ``DeveloperVM`` there is no discriminator to
        carry here.
        """
        req = list_vm_resource_samples_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        samples = await self._repo.list_vm_resource_samples(req.vm_id)
        return ListVmResourceSamplesResponse(
            samples=[
                VmResourceSamplePoint(
                    sampled_at=int(s.sampled_at.timestamp()),
                    cpu_pct=s.cpu_pct or 0.0,
                    mem_used_bytes=s.mem_used_bytes or 0,
                    mem_total_bytes=s.mem_total_bytes or 0,
                    disk_used_bytes=s.disk_used_bytes or 0,
                    disk_total_bytes=s.disk_total_bytes or 0,
                )
                for s in samples
            ],
        )

    async def expire_stale_developer_v_ms(  # noqa: N802 — betterproto name-mangling
        self,
        expire_stale_developer_v_ms_request: ExpireStaleDeveloperVMsRequest,
    ) -> ExpireStaleDeveloperVMsResponse:
        """Batch-flip ``online`` VMs silent longer than the threshold.

        Called by agent-gateway's watchdog loop (T3.6.e).  Positive
        ``max_silence_seconds`` is enforced here rather than in the
        repository because the servicer is the one mapping it to gRPC
        ``INVALID_ARGUMENT``; the repo raises ``ValueError`` as a
        defence-in-depth guard against direct-callers.
        """
        req = expire_stale_developer_v_ms_request
        if req.max_silence_seconds <= 0:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "max_silence_seconds must be > 0",
            )
        expired = await self._repo.expire_stale_developer_vms(req.max_silence_seconds)
        return ExpireStaleDeveloperVMsResponse(expired_count=expired)
