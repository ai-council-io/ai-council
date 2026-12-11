"""Council-side branch-protection fetch (T8.3.4.b.2.a, ADR-024 §4).

Thin wrapper around forge-service ``GetBranchProtection`` (T8.3.3) for
the rag-service policy-aware push pipeline.  The Council-side
``push_for_task`` glue (T8.3.4.b.2.b) calls this helper before invoking
the :class:`PushPolicyEvaluator` (T8.3.4.a).

Why no cache
------------

Per the T8.3 architecture decision §E, the push-policy path MUST NOT
cache the protection state.  The cached UI hint surfaced separately
(stale up to ~1 minute, opportunistic only) is fine for fast feedback
before the operator clicks; the server-side re-evaluation at push time
needs fresh data so a window of "rule was just changed forge-side but
our cache hasn't refreshed yet" cannot let an unauthorised push through.
The forge-side pre-receive hook is the third layer of defence.

Failure handling
----------------

A clean unprotected response (forge returns
``ForgeBranchProtection(protected=False)`` per T8.3.3's 404 invariant)
is NOT a failure — it propagates verbatim, the evaluator simply allows
the push.  Real failures (forge unreachable, 4xx on the credential,
4xx on the repo lookup, transport blip) collapse into a single
:class:`BranchProtectionFetchError` so the upstream glue has one thing
to catch and the servicer one thing to map (UNAVAILABLE / 503).

Channel hygiene mirrors the sibling helpers
(``commit_prompt_assembler``, ``dispatch_commit``, etc.): one-shot
``create_channel`` per call via the shared helper, closed in
``finally``.  Push is a one-click low-frequency action — no pooling.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol

from ai_council_proto.ai_council.forge.v1 import (
    ForgeBranchProtection,
    ForgeServiceStub,
    GetBranchProtectionRequest,
    GetBranchProtectionResponse,
)
from ai_council_shared.forge_providers import forge_names
from ai_council_shared.grpc_client import (
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


class BranchProtectionFetchError(RuntimeError):
    """Raised when the forge-service ``GetBranchProtection`` call fails.

    Covers grpclib status errors (FAILED_PRECONDITION on user-not-
    connected; UNAVAILABLE on transport blip; INTERNAL on bug) and any
    other transport-level exception.  Unprotected branches surface as
    ``ForgeBranchProtection(protected=False)`` per the T8.3.3 contract
    and do NOT raise — they are valid data, not errors.

    The rag-service ``PushForTask`` servicer (T8.3.4.b.2.b) will catch
    this and map to ``UNAVAILABLE`` so api-gateway returns 503; the
    operator clicks retry once the forge or transport stabilises.
    """


class _SupportsGetBranchProtection(Protocol):
    """Subset of ``ForgeServiceStub`` we depend on.

    Tests inject lightweight stubs implementing only this method;
    production wires through the real betterproto stub via
    :class:`_OneShotForgeStub`.  Same Protocol pattern as the other
    rag-service helpers — duplicated rather than lifted into a shared
    module so each helper keeps its own narrow import surface.
    """

    async def get_branch_protection(
        self, request: GetBranchProtectionRequest,
    ) -> GetBranchProtectionResponse: ...


ForgeStubFactory = Callable[[], _SupportsGetBranchProtection]


async def fetch_branch_protection(
    *,
    user_id: str,
    provider: str,
    provider_repo_id: str,
    branch: str,
    forge_stub_factory: ForgeStubFactory | None = None,
) -> ForgeBranchProtection:
    """Fetch fresh branch-protection state from forge-service.

    Args:
        user_id: Council session user — forge-service uses this to
            resolve which OAuth token / installation to call the forge
            with.
        provider: ``"gitlab"`` or ``"github"``.  Forge-service rejects
            unknowns at the seam.
        provider_repo_id: Forge-side repo id (numeric on GitLab,
            ``owner/name`` on GitHub).
        branch: Branch name to query protection for.  Slash-bearing
            names (e.g. ``release/2026.04``) survive the wire intact —
            forge-service URL-encodes per provider.
        forge_stub_factory: Override for the ForgeServiceStub source.
            Defaults to a one-shot channel via
            :class:`_OneShotForgeStub`.

    Returns:
        ``ForgeBranchProtection`` with the protection state.  An
        unprotected branch returns ``ForgeBranchProtection(protected=False)``
        — this is normal data, not a failure.

    Raises:
        BranchProtectionFetchError: forge-service unreachable, returned
            an error status, or the transport raised.
        ValueError: any of ``user_id``, ``provider``, ``provider_repo_id``,
            ``branch`` is empty.  Fail-fast — a malformed request never
            reaches forge-service.
    """
    if not user_id:
        msg = "user_id is required"
        raise ValueError(msg)
    if not provider:
        msg = f"provider is required ({forge_names()})"
        raise ValueError(msg)
    if not provider_repo_id:
        msg = "provider_repo_id is required"
        raise ValueError(msg)
    if not branch:
        msg = "branch is required"
        raise ValueError(msg)

    factory = forge_stub_factory or _default_forge_stub_factory
    stub = factory()
    try:
        response = await stub.get_branch_protection(
            GetBranchProtectionRequest(
                user_id=user_id,
                provider=provider,
                provider_repo_id=provider_repo_id,
                branch=branch,
            ),
        )
    except GRPCError as exc:
        status_name = exc.status.name if exc.status is not None else "UNKNOWN"
        msg = (
            f"forge-service GetBranchProtection failed ({status_name}): "
            f"{exc.message or exc}"
        )
        raise BranchProtectionFetchError(msg) from exc
    except Exception as exc:  # noqa: BLE001 — translate everything to one type
        msg = f"forge-service GetBranchProtection raised: {exc}"
        raise BranchProtectionFetchError(msg) from exc

    return response.protection


def _default_forge_stub_factory() -> _SupportsGetBranchProtection:
    """Production stub source — short-lived channel per single RPC.

    Same one-shot pattern as ``commit_prompt_assembler``'s graph stub
    and ``dispatch_*`` helpers' agent-gateway stubs.
    """
    return _OneShotForgeStub()


class _OneShotForgeStub:
    """T31 locals-only pattern — channel + stub never on self."""

    async def get_branch_protection(
        self, request: GetBranchProtectionRequest,
    ) -> GetBranchProtectionResponse:
        return await one_shot_call(
            ForgeServiceStub,
            settings.forge_service_host,
            lambda stub: stub.get_branch_protection(request),
        )
