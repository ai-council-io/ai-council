"""Build ``AnalyzeProjectInput`` from the project as it is RIGHT NOW.

Called by ``AnalysisQueueWorkflow`` immediately before it starts the analysis —
never when the request is enqueued. That timing is the whole point.

Why (the 2026-07-09 incident)
-----------------------------
``servicer.start_analysis`` used to read ``project.repositories`` up front and
carry the snapshot inside the request. Twenty-seven analyses of one project were
triggered within five minutes (one per repository added through the UI), each
pinned to the repo set as it looked at its own start. The run that won the race
had been created when the project held 13 repositories, so
``prepare_project_root._cleanup_stale_entries`` deleted the clones of the other
13 and the graph purge removed their data — and the job reported ``completed``.
Resolving late means every run, however long it waited in the queue, analyses
the project that actually exists.

Single source of truth
----------------------
This replaces three drifted copies of the same construction:
``servicer.start_analysis``, ``nightly_analysis._build_full_input`` and
``project_main_poll._sweep_one``. They disagreed: the nightly copy dropped
``languages`` for forge projects, which let ``detect_and_persist_languages``
overwrite an operator's explicit list (``analyze_project`` gates autodetect on
an EMPTY list precisely to avoid that).

Error model
-----------
A deleted project is DATA (``project_gone=True``): the queue fails that one job
and drains on. Anything else — a state-service blip, a broken channel — RAISES,
so Temporal's activity retry can do its job. Conflating the two would either
hang a job in ``pending`` forever or silently fail an analysis over a transient
network error.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    StateServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from temporalio import activity

from orchestrator_service.activities.prepare_project_root import RepoToPrepare
from orchestrator_service.analysis_request import AnalysisRequestSpec, AnalyzeProjectInput
from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@dataclass
class ResolvedAnalyzeInput:
    """Outcome of one late resolve.

    ``input`` is always populated so callers need no ``None`` dance; when
    ``project_gone`` is set it carries only the project id and must not be
    used to start an analysis.
    """

    input: AnalyzeProjectInput
    project_gone: bool = False
    error: str = ""


@activity.defn
async def resolve_analyze_input(spec: AnalysisRequestSpec) -> ResolvedAnalyzeInput:
    """Read the current project row and build the workflow input."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        try:
            response = await stub.get_project(GetProjectRequest(id=spec.project_id))
        except GRPCError as exc:
            if exc.status == GRPCStatus.NOT_FOUND:
                logger.warning(
                    "resolve_analyze_input: project %s was deleted while its "
                    "analysis waited in the queue", spec.project_id,
                )
                return ResolvedAnalyzeInput(
                    input=AnalyzeProjectInput(
                        project_id=spec.project_id, repository_url="",
                    ),
                    project_gone=True,
                    error="project was deleted while the analysis was queued",
                )
            raise
    finally:
        await close_channel_safely(channel)

    project = response.project

    # Owner-token model (ADR-024 §3): clone under the project OWNER's forge
    # token; fall back to the requester only when the owner has none (same
    # company — the gateway authorised this project for them). Never an admin.
    clone_user_id = project.owner_id or spec.requester_user_id
    fallback_clone_user_id = (
        spec.requester_user_id
        if (spec.requester_user_id and spec.requester_user_id != clone_user_id)
        else ""
    )

    repos = [
        RepoToPrepare(
            name=r.name,
            provider=r.provider or "local",
            canonical_url=r.canonical_url,
            branch=r.default_branch or "main",
            local_path=r.local_path,
            provider_repo_id=r.provider_repo_id,
            repository_id=r.id,
            description=r.description,
        )
        for r in project.repositories
    ]

    resolved = AnalyzeProjectInput(
        project_id=spec.project_id,
        # Local projects analyse this path in place; forge projects overwrite it
        # with the prepared clone root before parsing.
        repository_url=project.path,
        # Operator-set list, lowercased. Left empty the workflow autodetects.
        languages=[lang.lower() for lang in project.languages],
        mode=spec.mode,
        layers=list(spec.layers) if spec.layers else None,
        changed_files=list(spec.changed_files) if spec.changed_files else None,
        job_id=spec.job_id,
        # A pinned head (the poll sweep's observed SHA) wins; otherwise the
        # project's watermark rides along so a COMPLETE full run stamps
        # ``last_batch_sha`` and the quality page's "as of X" stays truthful.
        commit_sha=spec.commit_sha or project.last_polled_sha or None,
        provider=project.provider,
        canonical_url=project.canonical_url,
        default_branch=project.default_branch,
        clone_user_id=clone_user_id,
        fallback_clone_user_id=fallback_clone_user_id,
        provider_project_id=project.provider_project_id,
        company_id=project.company_id,
        repos=repos,
        # True even for an empty list: "this project genuinely has no
        # repositories" must not be mistaken for "nobody read the row".
        repos_resolved=True,
        project_name=project.name,
    )

    logger.info(
        "resolve_analyze_input: project=%s job=%s mode=%s repos=%d",
        spec.project_id, spec.job_id, spec.mode, len(repos),
    )
    return ResolvedAnalyzeInput(input=resolved)
