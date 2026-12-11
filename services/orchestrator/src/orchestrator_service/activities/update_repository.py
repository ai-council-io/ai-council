"""Repository self-heal writes (ADR-046, M3.1).

The clone step discovers a repository's REAL default branch when the stored
one is stale (``CloneOrPullResult.resolved_branch``); persisting it here
stops the poll sweep and the UI from pointing at a phantom branch.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    StateServiceStub,
    UpdateRepositoryRequest,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@activity.defn
async def update_repository_default_branch(
    repository_id: str, default_branch: str,
) -> bool:
    """Persist a repository's self-healed default branch.

    Returns ``True`` when the row was updated; ``False`` on NOT_FOUND-style
    failures (repository removed mid-run — benign, callers are best-effort).
    """
    if not repository_id or not default_branch:
        return False
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.update_repository(
            UpdateRepositoryRequest(
                repository_id=repository_id,
                default_branch=default_branch,
            ),
        )
        return True
    except Exception as exc:  # noqa: BLE001 — best-effort self-heal
        logger.warning(
            "Failed to persist self-healed default_branch %r for repo %s: %s",
            default_branch, repository_id, exc,
        )
        return False
    finally:
        await close_channel_safely(channel)
