"""Persist a discovered forge identity onto a ``provider=local`` project.

Thin wrapper over ``state-service.UpdateProjectForgeIdentity``.  Called by
``TaskLifecycleWorkflow``'s ADR-033 Path A branch: when a local project's git
origin matches a registered forge installation, the workflow rewrites the
dispatch fields *in memory* to drive the clone — but the project row in the DB
stays ``provider=local``, which keeps the api-gateway push/MR gate
(``provider == "local"`` → 409) closed.  This activity writes the identity
back so subsequent push/MR is unblocked.

Best-effort by contract: the caller wraps the ``execute_activity`` call in
try/except and proceeds with the clone regardless.  Two outcomes are treated
as benign no-ops (``persisted=False``) rather than raised:

* ``ALREADY_EXISTS`` — another project already claims this ``canonical_url``
  (the user has a separate forge-backed project for the same repo).  The clone
  still works via the transient rewrite; we just can't promote this row.
* ``NOT_FOUND`` — the project was deleted between task start and persist.

Other gRPC errors propagate so Temporal can retry a transient state-service
outage; if they ultimately exhaust, the caller's best-effort guard keeps the
task alive.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    StateServiceStub,
    UpdateProjectForgeIdentityRequest,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@dataclass
class PersistForgeIdentityResult:
    """Outcome of one ``UpdateProjectForgeIdentity`` round-trip.

    ``persisted`` is True iff the project row was promoted; False covers the
    benign ``ALREADY_EXISTS`` / ``NOT_FOUND`` races (logged, not raised).
    """

    persisted: bool


@activity.defn
async def persist_forge_identity(
    project_id: str,
    provider: str,
    canonical_url: str,
    provider_repo_id: str,
    default_branch: str = "",
) -> PersistForgeIdentityResult:
    """Promote ``projects`` row from ``provider=local`` to the matched forge.

    Also used to self-heal a stale ``default_branch``: ``UpdateProjectForge
    Identity`` re-writes the (unchanged) provider identity and, when
    ``default_branch`` is non-empty, corrects the stored branch so the poll
    path + UI stop pointing at a branch the repo doesn't have. Empty
    ``default_branch`` keeps the current value (RPC semantics).
    """
    if not project_id:
        raise ValueError("project_id is required")
    if not provider:
        raise ValueError("provider is required")
    if not canonical_url:
        raise ValueError("canonical_url is required")
    if not provider_repo_id:
        raise ValueError("provider_repo_id is required")

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.update_project_forge_identity(
            UpdateProjectForgeIdentityRequest(
                project_id=project_id,
                provider=provider,
                canonical_url=canonical_url,
                provider_project_id=provider_repo_id,
                default_branch=default_branch,
            ),
        )
    except grpclib.GRPCError as exc:
        if exc.status in (
            grpclib.const.Status.ALREADY_EXISTS,
            grpclib.const.Status.NOT_FOUND,
        ):
            # Benign — another project owns this canonical_url, or the row was
            # deleted mid-flight.  The clone still proceeds via the transient
            # rewrite; we just can't promote this row.
            logger.warning(
                "persist_forge_identity: skipped promote for project %s "
                "(provider=%s repo_id=%s): %s",
                project_id, provider, provider_repo_id, exc.status.name,
            )
            return PersistForgeIdentityResult(persisted=False)
        raise
    finally:
        await close_channel_safely(channel)

    logger.info(
        "persist_forge_identity: promoted project %s to provider=%s repo_id=%s",
        project_id, provider, provider_repo_id,
    )
    return PersistForgeIdentityResult(persisted=True)
