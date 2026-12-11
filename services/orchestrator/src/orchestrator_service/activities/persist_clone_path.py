"""Persist Council-side clone path for a project (T2.5.d, ADR-024).

Thin wrapper over ``state-service.SetProjectLocalClonePath`` (T2.5.a RPC).
Called by ``AnalyzeProjectWorkflow`` after a successful clone — keeps the
``projects.local_clone_path`` column in sync with what's actually on the
``/clones`` Docker volume so subsequent workflow runs (or hot-poll
re-analysis) reuse the same on-disk tree without re-cloning.

The activity tolerates the benign race where the project is deleted
between clone and persist: ``SetProjectLocalClonePath`` returns
``updated=False`` (not ``NOT_FOUND``) per T2.5.a contract, and we surface
that as ``persisted=False`` rather than raising. Workflow logs and moves on.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ai_council_proto.ai_council.state.v1 import (
    SetProjectLocalClonePathRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@dataclass
class PersistClonePathResult:
    """Outcome of one ``SetProjectLocalClonePath`` round-trip.

    ``persisted`` is True iff the row was updated; False covers the race
    where the project was deleted mid-flight. Errors surface via raised
    exceptions (state-service is the durable source of truth for projects
    — a transient outage should be retried by Temporal rather than
    silently dropped).
    """

    persisted: bool


@activity.defn
async def persist_local_clone_path(
    project_id: str,
    local_clone_path: str,
) -> PersistClonePathResult:
    """Stamp ``projects.local_clone_path`` after the clone activity finishes."""
    if not project_id:
        raise ValueError("project_id is required")
    if not local_clone_path:
        raise ValueError("local_clone_path is required")

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.set_project_local_clone_path(
            SetProjectLocalClonePathRequest(
                project_id=project_id,
                local_clone_path=local_clone_path,
            ),
        )
    finally:
        await close_channel_safely(channel)
    if not resp.updated:
        # Benign — project deleted between clone and persist. The clone
        # is still on disk; a future run can either re-use or GC it.
        logger.warning(
            "persist_local_clone_path: project %s not found in state-service",
            project_id,
        )
    return PersistClonePathResult(persisted=bool(resp.updated))
