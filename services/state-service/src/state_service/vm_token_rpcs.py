"""The RPCs over a developer VM's row and its agent tokens: the read and the fresh token (RN-5.2).

A class of its own, mixed into `servicer.StateServiceImpl`, which only assembles the areas. Thin, as
every handler there: the ledger is `vm_token_storage`'s, the wire shape `developer_vm_wire`'s.

Why the read is here and not beside the other VM RPCs: since a VM's token can be replaced while
the VM lives, "is this agent allowed in?" is a question about the token as much as the VM, and
the two places an agent authenticates ask it through this read.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
    IssueDeveloperVmTokenRequest,
    IssueDeveloperVmTokenResponse,
)

from state_service.developer_vm_wire import TOKEN_STATES, require_future_expiry, vm_to_proto
from state_service.request_checks import require_uuid
from state_service.vm_token_storage import TokenRefusal

if TYPE_CHECKING:
    from state_service.repository import StateRepository

#: Why a fresh token was not issued, by ledger refusal — each worded for whoever acts on it.
_TOKEN_ISSUE_REFUSALS: dict[TokenRefusal, tuple[grpclib.const.Status, str]] = {
    "missing": (grpclib.const.Status.NOT_FOUND, "Developer VM not found: {vm_id}"),
    "revoked": (
        grpclib.const.Status.FAILED_PRECONDITION,
        "Developer VM {vm_id} is revoked; enrol a new one instead of renewing its token",
    ),
    "no_grants": (
        grpclib.const.Status.FAILED_PRECONDITION,
        "Developer VM {vm_id} has no token to carry its grants from; enrol it again",
    ),
}


class VmTokenRpcs:
    """``GetDeveloperVM`` and ``IssueDeveloperVMToken``."""

    _repo: StateRepository

    async def get_developer_vm(
        self,
        get_developer_vm_request: GetDeveloperVmRequest,
    ) -> GetDeveloperVmResponse:
        """Fetch a single developer_vm row by id; ``NOT_FOUND`` on miss.

        With ``token_jti`` set it also answers what the ledger says about that agent token.
        """
        req = get_developer_vm_request
        if not req.vm_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
            )
        vm = await self._repo.get_developer_vm(req.vm_id)
        if vm is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Developer VM not found: {req.vm_id}",
            )
        ledger = await self._repo.vm_agent_token_state(req.vm_id, req.token_jti) if req.token_jti else ""
        return GetDeveloperVmResponse(vm=vm_to_proto(vm), token_state=TOKEN_STATES[ledger])

    async def issue_developer_vm_token(
        self,
        issue_developer_vm_token_request: IssueDeveloperVmTokenRequest,
    ) -> IssueDeveloperVmTokenResponse:
        """A fresh agent token for an existing VM, which keeps its id (RN-5.2)."""
        req = issue_developer_vm_token_request
        vm_id = require_uuid(req.vm_id, "vm_id")
        user_id = require_uuid(req.user_id, "user_id")
        expires_at = require_future_expiry(req.expires_at)
        issue = await self._repo.issue_developer_vm_token(
            vm_id=vm_id, user_id=user_id, expires_at=expires_at,
        )
        if isinstance(issue, str):
            status, refusal = _TOKEN_ISSUE_REFUSALS[issue]
            raise grpclib.GRPCError(status, refusal.format(vm_id=vm_id))
        return IssueDeveloperVmTokenResponse(
            vm=vm_to_proto(issue.vm),
            token_jti=issue.token_jti,
            expires_at=int(expires_at.timestamp()),
            scopes=list(issue.scopes),
            tokens_retired=issue.tokens_retired,
        )
