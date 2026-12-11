"""The owner token a host job carries (ADR-055): minted in-stack, spent on the host.

A host job — a model turn the ``agent-job-worker`` runs with ``claude -p`` — writes to the
knowledge base through MCP as the person it acts for. The orchestrator holds the deployment
``jwt_secret`` and mints that person's token here; the host worker never sees the secret, it
receives the ready token as an argument and renders its MCP config from it.

``ReviewGroupsWorkflow`` dispatches this activity BY NAME (``"mint_ingest_token"``) before each
review wave, so the name is part of every recorded history that minted one and does not change.
"""

from __future__ import annotations

import logging

from ai_council_shared.auth import mint_session_token
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: The lifetime an owner token got before its minters started sizing it (2026-09-17).
#:
#: Every caller now passes ``ttl_seconds`` derived from the budget of the dispatch the
#: token rides on (``out_of_band.job_token_ttl_seconds``). The default survives for ONE
#: reader: a review run recorded before ``job-token-per-dispatch``, which mints with three
#: arguments and must keep doing what it was recorded doing.
LEGACY_INGEST_TOKEN_TTL_SECONDS = 1800


@activity.defn
async def mint_ingest_token(
    owner_id: str,
    owner_role: str,
    company_id: str,
    ttl_seconds: int = LEGACY_INGEST_TOKEN_TTL_SECONDS,
) -> str:
    """Mint a short-lived Council session token AS the person a host job acts for.

    ``ttl_seconds`` is the caller's: only the workflow knows the budget of the dispatch
    this token will be spent in. See ``LEGACY_INGEST_TOKEN_TTL_SECONDS`` for the default.

    The token carries the person's role and the project's company, so the gateway
    attributes the job's knowledge writes to them and does not 404 the project
    cross-company. Returns "" when the secret or the person is missing — the host job
    then fails closed.
    """
    if not settings.jwt_secret or not owner_id:
        logger.error(
            "mint_ingest_token: missing jwt_secret or owner_id (owner=%s)", owner_id,
        )
        return ""
    if ttl_seconds <= 0:
        # A token that is already dead fails the job as "not authenticated", which reads
        # as a credential problem; the defect is the caller's arithmetic.
        raise ValueError(
            f"mint_ingest_token: a token lifetime must be positive, got {ttl_seconds}",
        )
    return mint_session_token(
        owner_id,
        settings.jwt_secret,
        role=owner_role or "user",
        company_id=company_id,
        ttl_seconds=ttl_seconds,
        # The host job runs in a staging directory with `--setting-sources ""`: no working
        # tree and no context hook to measure a branch. See `mint_ticket_distill_token` for
        # what an unsatisfiable branch refusal was measured to make such an agent do. Its
        # knowledge belongs on the project's default branches.
        treeless=True,
    )
