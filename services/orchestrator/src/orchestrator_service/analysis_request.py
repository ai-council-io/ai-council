"""What an analysis request ASKED for, what the analysis then runs on, and how the queue is addressed.

The analysis's contract between workflows and activities: the request (``AnalysisRequestSpec``),
the input it resolves to (``AnalyzeProjectInput``), the queue's own input
(``AnalysisQueueInput``), the deterministic ids, and the names the queue workflow is started,
signalled and queried by. It sits at the package root because both sides need it, and an
activity must not import a workflow module (RF-3.1, gated by
``test_no_activity_reaches_a_workflow``): the queue workflow declares itself with these names,
and activities address it by them.

The split between "what was requested" (``AnalysisRequestSpec``) and "what the project
looks like" (:class:`AnalyzeProjectInput`, built at drain time) is the fix for
the 2026-07-09 incident: the servicer used to snapshot ``project.repositories``
when the request was CREATED, so a request queued behind 25 others analysed a
project that no longer existed in that shape — and the stale-prune pass then
deleted the newer repositories' clones and graph data while reporting
``completed``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

# A runtime import, not a TYPE_CHECKING one: Temporal resolves ``AnalyzeProjectInput``'s field
# types by name in THIS module when it decodes the input inside the workflow sandbox.
from orchestrator_service.activities.prepare_project_root import RepoToPrepare

if TYPE_CHECKING:
    from ai_council_proto.ai_council.orchestrator.v1 import StartAnalysisRequest


def queue_workflow_id(project_id: str) -> str:
    """Deterministic id of a project's analysis queue."""
    return f"analysis-queue-{project_id}"


def analysis_child_workflow_id(project_id: str, job_id: str) -> str:
    """Deterministic id of the ``AnalyzeProjectWorkflow`` run for one job.

    Derivable from the job row alone, which is what lets ``cancel_analysis``
    stop a running analysis after an orchestrator restart — the previous
    in-memory ``job_id -> workflow_id`` map did not survive one.
    """
    return f"analyze-{project_id}-{job_id}"


@dataclass
class AnalysisRequestSpec:
    """One queued analysis request.

    ``request_key`` is the dedup handle, held while the request is pending or
    running and released when it reaches a terminal state — mirroring the
    workflow-id collision that used to provide dedup:

    * manual runs and the repo add/remove auto-trigger pass their unique
      ``job_id``, so they never collapse ON THE KEY;
    * the nightly sweep passes ``nightly-<YYYYMMDD>``, so a same-day re-fire
      of the same scheduled trigger does not double-analyse;
    * the main-poll sweep passes ``poll-<sha8>``, so re-observing the same head
      does not double-analyse.

    "The user asked N times" and "the same trigger fired twice" are different
    questions; ``request_key`` is exactly that discriminator.

    The key is not the only thing that collapses a request, and this docstring used to say
    it was ("N clicks -> N honest analyses"). The queue also coalesces equivalent unpinned
    requests that are still waiting, including main polls and structural refreshes from the same requester.
    See ``AnalysisQueueWorkflow._covering_request``.
    """

    project_id: str
    job_id: str
    request_key: str
    # ADR-027 two-speed analysis: "full" (every layer), "hot" (enforcement
    # subset, what a push-to-main triggers), "batch" (quality subset).
    mode: str = "full"
    layers: list[str] | None = None
    changed_files: list[str] | None = None
    # A poll records the head it observed. Preparation fetches the branch at drain time.
    # The job's repo_heads record which revisions were actually analysed.
    commit_sha: str | None = None
    # Who asked. Used only as the owner-token FALLBACK when the project owner
    # has no forge token. Empty for sweeps (never an admin — no cross-tenant
    # clone-credential leak).
    requester_user_id: str = ""


def analysis_spec_from_rpc(req: StartAnalysisRequest, job_id: str) -> AnalysisRequestSpec:
    """Resolve the hot selector to the existing structural mode for file-change notifications."""
    layers = list(req.layers)
    changed_files = list(req.changed_files) or None
    hot_refresh = layers == ["hot"] and changed_files is None
    return AnalysisRequestSpec(
        project_id=req.project_id,
        job_id=job_id,
        request_key=job_id,
        mode="hot" if hot_refresh else "full",
        layers=None if hot_refresh else layers or None,
        changed_files=changed_files,
        requester_user_id=req.user_id,
    )


@dataclass
class AnalyzeProjectInput:
    """Input for the project analysis workflow.

    Forge-identity fields (``provider``/``canonical_url``/``default_branch``/
    ``clone_user_id``/``provider_project_id``) added in T2.5.d so the workflow
    can clone forge-based projects Council-side before parsing. Empty
    ``provider`` (or explicit ``"local"``) takes the legacy local path —
    ``repository_url`` is used as-is and no clone is attempted. Both
    callers (``OrchestratorServiceImpl.start_analysis`` and
    ``ProjectMainPollSweepWorkflow``) populate the forge fields from the
    state-service ``Project`` row they already have in hand.
    """

    project_id: str
    repository_url: str
    languages: list[str] = field(default_factory=list)
    commit_sha: str | None = None
    layers: list[str] | None = None
    job_id: str | None = None
    changed_files: list[str] | None = None

    # ADR-041 phase 7.3: tenant the project belongs to, stamped by the servicer from
    # the (already-authorised) state-service ``Project`` row. Carried into the
    # workflow so activities can make company-aware decisions; empty for
    # owner-less / legacy projects predating tenancy.
    company_id: str = ""

    # ADR-027 two-speed analysis mode: "full" (default, all layers),
    # "hot" (enforcement subset), or "batch" (retrospective-quality subset).
    # The push-to-main poll triggers "hot"; project.created / manual stay
    # "full" until the nightly batch (T11.3) backfills the quality view.
    mode: str = "full"

    # T2.5.d forge-identity fields. Empty string = "local provider, no
    # clone needed". Non-empty ``provider`` other than ``"local"`` triggers
    # the clone-or-pull path before parsing.
    provider: str = ""
    canonical_url: str = ""
    default_branch: str = ""
    # Identity whose forge OAuth token mints the clone credential. Resolved by
    # the caller as the project owner (owner-token model). Empty only for local
    # projects / owners with no token — the clone then falls back to anonymous
    # (works for public repos, surfaces a clean auth error for private ones).
    clone_user_id: str = ""
    # Owner-token fallback: the requester's user_id (same company), used only
    # when the owner has no forge token. Empty for sweeps and local projects;
    # never an admin (no cross-tenant fallback).
    fallback_clone_user_id: str = ""
    provider_project_id: str = ""

    # ADR-046 multi-repo (M2.2). ``repos`` carries the project's repository
    # set (``RepoToPrepare`` WITHOUT credentials — the workflow mints those
    # per repo); ``repos_resolved=True`` marks a caller that actually read
    # ``project.repositories`` (so an EMPTY list means a genuine zero-repo
    # project → complete early, not "legacy caller" → legacy clone path).
    repos: list[RepoToPrepare] = field(default_factory=list)
    repos_resolved: bool = False
    # Human project name — rendered into the generated intro files (M4.2).
    project_name: str = ""


#: The analysis queue's contract on the wire: the workflow type it is started as, the signal that
#: enqueues a request, and the query a sweep asks which jobs it still holds. The workflow declares
#: itself with these names and activities address it by them, so no activity imports the workflow.
QUEUE_WORKFLOW_TYPE = "AnalysisQueueWorkflow"
ENQUEUE_SIGNAL = "enqueue"
ACTIVE_JOB_IDS_QUERY = "active_job_ids"
MAIN_POLL_RETRY_SHA_QUERY = "main_poll_retry_sha"


@dataclass
class AnalysisQueueInput:
    """Workflow input, carried across ``continue_as_new``."""

    project_id: str
    # Requests not yet drained. Non-empty only on a rotated run.
    pending: list[AnalysisRequestSpec] = field(default_factory=list)
    # Jobs cancelled before their request was seen. Carried too: dropping them
    # on rotation would run an analysis the user already cancelled.
    cancelled: list[str] = field(default_factory=list)
    latest_poll_job_id: str = ""
    main_poll_retry_sha: str = ""
