"""Temporal activity: mirror a project's git branches into the graph (ADR-061, B1.2.c).

Ties the two halves built before it: :mod:`ai_council_shared.git_branches` reads
the clone, ``GraphService.SyncBranches`` writes the result. This activity owns
only the wiring and the failure policy.

Reads the same clone analysis reads, and reads it read-only — no checkout, no
fetch. Refreshing the clone is the clone activity's job; doing it here would race
a running analysis for the working tree.

Nothing calls this yet: triggers are B1.5, and until then the graph's branch
dimension stays empty and no read path consults it. That is deliberate — a
half-filled branch graph would answer visibility questions selectively, which is
worse than not answering them at all.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any

from ai_council_proto.ai_council.forge.v1 import (
    ForgeMergeRequest,
    ForgeServiceStub,
    ListMergedMRsRequest,
    ListOpenMRsRequest,
)
from ai_council_proto.ai_council.graph.v1 import (
    AnchorReadmission,
    BranchInferenceRecord,
    BranchSpec,
    GraphServiceStub,
    ListLineCutoffsRequest,
    ListStaleAnchorsRequest,
    MergeSpec,
    ProjectRequest,
    ReadmitAnchorsRequest,
    SyncBranchesRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    ListTasksRequest,
    StateServiceStub,
)
from ai_council_shared import disk_space
from ai_council_shared.analysis_contract import OVERLAY_PATHS_SUFFIX, write_overlay_paths
from ai_council_shared.branch_inference import (
    INFERENCE_RECIPE,
    InferenceConditions,
    InferencePlan,
    inference_recipe,
    plan_for_history,
)
from ai_council_shared.branch_vocabulary import (
    BRANCH_STATUS_DELETED,
    BRANCH_STATUS_MERGED,
    MERGE_KIND_FAST_FORWARD,
    MERGE_KIND_MERGE,
    MERGE_KIND_SQUASH,
)
from ai_council_shared.git_branches.ancestry import (
    ANCESTOR,
    ANCESTRY_UNKNOWN,
    Ancestry,
    commit_ancestry,
    contained_in,
    first_parent_shas,
    merged_into,
    tips_containing,
)
from ai_council_shared.git_branches.changes import changed_paths
from ai_council_shared.git_branches.clones import repo_tree
from ai_council_shared.git_branches.content_merges import (
    PatchIds,
    content_contained_in,
    content_merged_into,
    patch_id_file_name,
)
from ai_council_shared.git_branches.export import export_tree, tree_size
from ai_council_shared.git_branches.parents import ParentGuess, PlannedPass, rank_parent
from ai_council_shared.git_branches.reachability import (
    ReachabilityIndex,
    build_reachability_index,
    shallow_boundaries,
)
from ai_council_shared.git_branches.refs import BranchRef, checked_out_branch, deletions_to_defer, list_branches
from ai_council_shared.git_branches.runner import is_shallow_clone
from ai_council_shared.grpc_client import (
    DEFAULT_GRPC_TIMEOUT_S,
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from ai_council_shared.merge_request_lines import listed_line, merge_request_number
from ai_council_shared.overlay_recipe import RECIPE_CHANGED
from ai_council_shared.staging import (
    BRANCH_OVERLAY_AREA,
    BRANCH_SWEEP_CACHE_AREA,
    StagingArea,
    slug_segment,
)
from ai_council_shared.tenant_scope import scope_every_company
from ai_council_shared.work_allowance import bounded_timeout
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.activities.branch_history_cache import BranchHistoryCache
from orchestrator_service.activities.clone_history import HistoryFetch, deepen_managed_clone
from orchestrator_service.activities.clone_repo import (
    MIRROR_GIT_FAILED,
    MergeRequestHead,
    MergeRequestState,
    maintain_clone,
    populate_merge_request_heads,
    populate_remote_branches,
    read_merge_request_state,
    read_mirror_state,
)
from orchestrator_service.activities.forge_credentials import (
    ForgeCredentialResult,
    get_forge_push_credential,
)
from orchestrator_service.activities.prepare_project_root import RepoToPrepare, materialise_missing
from orchestrator_service.anchor_placement import Clone, place_anchor_points
from orchestrator_service.branch_sweep_log import log_branch_sync
from orchestrator_service.branch_witness import (
    BranchHistory,
    fast_forward_into_default,
    merge_proof,
    own_work_seen,
)
from orchestrator_service.config import settings
from orchestrator_service.coordinates import project_relative
from orchestrator_service.failure_messages import (
    branch_refresh_failure_message,
    merge_request_refresh_failure_message,
)
from orchestrator_service.line_cutoffs import settle_line_cutoffs
from orchestrator_service.tip_moves import judge_tip_moves

logger = logging.getLogger(__name__)

#: How long :func:`sync_project_branches` may run before Temporal abandons it, in seconds.
#:
#: Lives HERE, with the activity, and is imported by both workflows that start
#: it. They used to carry a literal each, one of them under a comment promising
#: the two were the same — a promise nothing enforced, and the analysis-side one
#: is the copy a reader is least likely to find.
#:
#: Thirty minutes against a measured 252 s on the largest project to hand (747
#: branches, heavily merged, 2026-08-04). The margin is deliberate: a timeout
#: here does not produce a slow sweep, it produces a project with NO branch
#: dimension at all, and the cost grows with branch count and history depth,
#: which belong to whoever owns the repository. Ten minutes was already exceeded
#: once, at 1 526 s, before the inference rebuild.
#:
#: ONE number for both caps on the sweep. Every stub the activity opens derives its
#: transport deadline from it (``deadline_for_budget``): on 2026-09-17 prod wrote a
#: 2 590-branch graph through a stub left on the generic 120 s default, and the one RPC
#: that carries every branch died as "Deadline exceeded" inside a thirty-minute budget.
SWEEP_BUDGET_S = 30 * 60
SWEEP_TIMEOUT = timedelta(seconds=SWEEP_BUDGET_S)

#: How long the sweep may go without saying it is alive.
#:
#: Deliberately GENEROUS — a third of the budget — and the reason is the failure mode, not
#: caution. Too long merely delays noticing a dead worker; too short KILLS a pass that is
#: working, and the killed pass reports nothing, which is the exact state this block exists
#: to end. An unmeasured bound must therefore err long.
#:
#: The pass beats before every unit of git work, so the silence between two beats is ONE of them,
#: whatever the size of the repository: one ranking, one trunk read, one repair question, one
#: git-merge target, one ancestry question, one vanished branch, one content-merge candidate or
#: one chunk of patch-id diffs (bounded by ``PATCH_ID_CHUNK_TIMEOUT_SECONDS``, pinned below this).
#: A beat is not a round trip: the SDK queues the details and sends at most one heartbeat per
#: min(0.8 x heartbeat_timeout, 60 s) (temporalio 1.31.0, ``max_heartbeat_throttle_interval``).
#:
#: Two productions paid for a unit that grew with the repository. On 2026-09-22 it beat once per
#: two hundred branches, and two hundred inferences on big-crm outlasted this timeout in 19
#: of 24 hours. On 2026-09-25 it beat once per content-merge TARGET, and one target was checked
#: against all 939 branches, two git processes each: the last heartbeat before the kill read
#: ``content merges: 1 of 239 targets (acme-develop)`` on 72 of 76 passes of big-crm, 63 of
#: 73 of huge-crm and 57 of 72 of northwind (ADR-168). ``test_the_sweep_is_never_silent_for_long.py``
#: now states the property itself — git processes between beats do not grow with the branches.
#:
#: **The blind spot, stated where it is read**: one ranking and one git-merge target are not
#: measured at their worst on the largest repository (a `rank_parent` or a `merged_into` against
#: 2 597 candidates), and ``list_branches`` asks one ancestry question per local head that differs
#: from its remote before the pass says anything — one head for a Council clone, as many as the
#: owner has diverged for a ``local`` repository. Ten minutes is far above every single step
#: observed, not above a proven worst case.
SWEEP_HEARTBEAT = timedelta(seconds=SWEEP_BUDGET_S // 3)

#: How much of :data:`SWEEP_BUDGET_S` the INFERENCE phase may spend, in seconds.
#:
#: Two thirds, DERIVED rather than written down again: raising the activity's allowance has
#: to raise the phase with it, or the sweep gets longer and the inference does not. What is
#: left covers the merge passes, the cycle repair and the graph write — and those are what
#: turn a pass into a RESULT: an inference that used the whole budget leaves a repository
#: with nothing written, which is the state this whole block exists to end (huge-crm, every hour
#: for three weeks).
#:
#: Deliberately NOT named `*_BUDGET_S`. In this package that suffix is a contract with
#: `test_activity_budget_deadlines.py`: a workflow spends the constant as a
#: `start_to_close_timeout`, and the activity's stubs derive their transport deadline from
#: the same constant. A phase satisfies neither and must not — it is an inner SHARE of an
#: allowance that already exists, spent by this activity against its own clock, and its whole
#: point is to expire EARLIER than the cap Temporal enforces. `*_PHASE_S` is that second
#: contract, gated by `test_every_inner_phase_is_spent_and_fits_inside_its_activity_s_budget`.
#:
#: It is a SOFT stop, not a timeout: the pass stops inferring, writes the answers it has not
#: written yet, reports how many branches it did not reach, and skips the graph write for that
#: repository — a half-inferred map would overwrite real parents with nothing. The next pass
#: starts from those answers and reaches further, which is what makes a repository too large
#: for one pass converge in several instead of never. That took three things, and until
#: 2026-09-23 none held on production (huge-crm re-inferred all 2 597 branches every hour): the
#: answers carry the pass they were ranked in (``ai_council_shared.branch_inference``), every
#: batch carries the conditions (ADR-106 amended), and this stop writes its tail.
#:
#: Shared across the repositories of one project rather than divided among them: the early
#: ones spend it, the late ones report pending immediately — and on the next pass the early
#: ones are cached and cheap, so the budget reaches the late ones. Dividing it would starve
#: a 2 590-branch repository behind twenty-five small ones, for ever.
INFER_PHASE_S = SWEEP_BUDGET_S * 2 // 3

#: Until when, counted from the start of the pass, the CONTENT-merge phase may keep asking, in
#: seconds (ADR-168).
#:
#: The content phase runs after every repository's branches are written, so what it does not
#: finish costs squash edges, never branches: a pass that stops here names the source → target
#: checks it left (``content_merges_unchecked``), does not mark its repositories landed, and the
#: next pass takes them up — with the patch-ids this one computed already on disk. Soft, like
#: :data:`INFER_PHASE_S`, and for the same reason: an activity Temporal kills reports nothing.
#:
#: The tenth it leaves is for what comes after the stop: the chunk of diffs already running when
#: the stop is noticed (up to ``PATCH_ID_CHUNK_TIMEOUT_SECONDS``, a relation pinned in
#: ``test_activity_budget_deadlines.py``) and the writes that land the pass. Counted from the
#: START of the pass rather than from the phase's own start, so inference and the branch writes
#: spend from the same allowance and nothing can push the pass past ``SWEEP_BUDGET_S``.
MERGE_PHASE_S = SWEEP_BUDGET_S - SWEEP_BUDGET_S // 10

#: The most merge pairs one branch write carries (ADR-168).
#:
#: What it does NOT bound: how many pairs a pass writes — that is :data:`GIT_MERGES_CAP`. This is
#: the size of ONE message, and it is cut HERE, by the sender, because the damage starts before
#: the database does. Measured on the stand 2026-09-25, when the mirror of huge-crm sent 1 010 127
#: pairs in one write: graph-service answered nobody for about a minute while it received and
#: parsed that one message (Prometheus had it down 10:56:45–10:57:45 UTC, two sessions' hooks timed
#: out, measured by a neighbouring session) — about 70 µs a pair — and the one transaction then ran
#: Neo4j out of heap ("OutOfMemoryError: Java heap space", 1.5 GB, production's setting too) and
#: cost graph-service its connection. The repository's branches were not written at all. Cut inside
#: graph-service instead, the database would be spared and graph-service would still go deaf.
#:
#: Ordinary merges are MERGE-idempotent edges nothing deletes, so beyond the first chunk they
#: follow the authoritative write as additive writes of this size: about a third of a second of
#: graph-service's time each. The merges a deletion's meaning rests on never leave the
#: authoritative write (see :func:`_write_branches`).
MERGE_WRITE_CHUNK = 5_000

#: The most merges read from HISTORY one repository's pass writes (ADR-168).
#:
#: Reachability names "merged into" wherever one branch's tip is in another's history, and a merge
#: carries along everything its source already held — so the pairs are the transitive closure of
#: the merges, not the merges. D15 removes only what already reached the DEFAULT branch. In huge-crm,
#: task branches back-merge release lines (``Merge branch 'release-2021-11-01' into #6340``) that
#: hold work from 2016 never merged into ``develop``: ``#1090`` sits inside 1 455 of 2 599 branches
#: (the stand; 1 457 in production), and the pairs number 1 020 795 against 89 692 for big-crm's 944
#: branches — 462 of them into ``develop`` and none into ``master`` (measured 2026-09-25, ADR-168).
#: Written, a set that size is carried by every visibility read (``branches:visible`` walks
#: MERGED_INTO incoming, unbounded). Past this cap only the merges INTO THE DEFAULT are written —
#: at most one per branch, the ones D15 does judge — and the pass says how many it withheld.
#: What it does not do: tell the direct merges among the withheld from the pairs they carried
#: along. That would take writing direct merges only and leaving the closure to the transitive
#: visibility read — measured in ADR-168, not built.
GIT_MERGES_CAP = 200_000

#: How often a pass that is WAITING on graph-service says it is alive, in seconds (ADR-168).
#: Well inside SWEEP_HEARTBEAT; temporalio throttles what it sends anyway. See _waiting_on.
BEAT_WHILE_WAITING_S = 60.0

#: How long :func:`refresh_branch_refs` may fetch every repository's refs, in seconds.
#:
#: One network fetch per repository, and a project may hold dozens. Declared beside the
#: activity for the same reason as the sweep's: the workflow's ``start_to_close`` and the
#: deadline of the state-service read the refresh makes are two uses of ONE allowance, and
#: two literals are two caps that drift.
REFRESH_BUDGET_S = 10 * 60
REFRESH_TIMEOUT = timedelta(seconds=REFRESH_BUDGET_S)

#: How many open merge requests one refresh asks the forge for, per repository (ADR-181).
#:
#: Above ten times the most measured anywhere (``keycloak/keycloak``, 512 on 2026-09-28), so the
#: listing is whole on every repository known; a listing that fills it cannot tell a closed merge
#: request from one beyond it, and the mirror then removes nothing. The forge pages it a hundred at
#: a time — about a hundred requests at the cap, six on keycloak.
MERGE_REQUEST_MIRROR_CAP = 10_000


@dataclass
class RepoToSync:
    """One repository of the project, as the branch sweep needs it.

    Deliberately NOT ``RepoToPrepare``: that carries forge credentials, and an
    activity that only reads refs has no business receiving tokens it cannot use.
    """

    #: Subdirectory under the project root. Empty = legacy single-repo layout,
    #: where the project root IS the repository.
    name: str
    #: ``repositories.id`` — what the graph scopes branches by (ADR-046). Two
    #: repositories of one project routinely have a branch of the same name.
    repo_id: str
    #: Used to break parent-inference ties and to give the default branch no
    #: parent of its own.
    default_branch: str = ""
    #: Forge identity. Empty for a ``local`` repository, which has no forge and
    #: therefore no merge requests — git history is then the only source, and
    #: that is not a degradation: for a local repo it IS the whole truth.
    provider: str = ""
    provider_repo_id: str = ""
    #: Where the repository comes from, for the pass that must fetch it before any analysis has
    #: (`_tree_or_prepare`): the forge URL, or the local checkout under the projects mount.
    canonical_url: str = ""
    local_path: str = ""


@dataclass
class ReposToSync:
    """What the manual sweep needs, read from the project as it is right now."""

    repos: list[RepoToSync] = field(default_factory=list)
    owner_user_id: str = ""
    #: Why the sweep CANNOT run, when it cannot. Empty on a normal resolve, and empty when
    #: there is simply nothing to sweep — see ``nothing_to_sweep``. A sweep of zero
    #: repositories otherwise reports zeros everywhere, which reads as "swept, all clean" —
    #: the same shape a successful sweep of a tidy project has.
    problem: str = ""
    #: There is nothing to sweep: the project holds no repositories at all. Separate from
    #: ``problem`` because the two are different kinds of fact, and sharing one channel made
    #: 196 of ~200 error rows on the live install a project state rather than a failure
    #: (audit AF-255).
    nothing_to_sweep: bool = False


@dataclass
class StaleOverlaySpec:
    """One branch whose overlay lags, as the sweep reported it."""

    repo_id: str
    branch: str
    #: Empty = never built, so the first pass is a full one by definition.
    computed_from: str = ""
    tip: str = ""
    #: The BASE commit the overlay was measured against, and where that base
    #: stands now. An overlay is a difference between two points: without the
    #: first of them a base that moved is invisible, and the plan's rescan set
    #: misses everything the base introduced (AF-66).
    base_computed_from: str = ""
    base_tip: str = ""
    base_branch: str = ""
    #: "never_computed" | "branch_moved" | "base_moved" | "both_moved" | "recipe_changed".
    reason: str = ""


@dataclass
class BranchSyncResult:
    """Per-repository outcome. ``errors`` names repositories, never hides them."""

    repos_synced: int = 0
    branches_upserted: int = 0
    #: Branches the sweep named and the graph already agreed with. Beside the count above
    #: because after ADR-105 the ordinary hourly pass writes NOTHING, and "wrote nothing,
    #: everything matched" must not read like "wrote nothing, saw nothing".
    branches_unchanged: int = 0
    edges_written: int = 0
    marked_deleted: int = 0
    #: Branches still sitting on a parent loop after the write, as the GRAPH reported them
    #: inside the writing transaction. Non-zero means the repair (ADR-104) did not settle this
    #: repository, and a loop costs both its members the default branch's knowledge.
    cycles_after_write: int = 0
    #: Parent edges the write REMOVED because the repair withdrew a parent. Read beside
    #: `cycles_after_write`: it is what explains a loop disappearing, and its absence on a
    #: pass that still reports cycles says the repair had nothing to offer rather than that
    #: the write ignored it.
    parent_edges_cleared: int = 0
    #: Branches this pass did not get to infer before the inference budget ran out. Their
    #: repository is NOT written: a map missing parents would overwrite real ones with
    #: nothing. Reported rather than hidden, because "wrote nothing, everything matched" and
    #: "wrote nothing, ran out of time" are opposite facts about the same zero.
    branches_pending: int = 0
    #: Content-merge checks (source → target) this pass left undecided, because the merge phase
    #: ran out of time (:data:`MERGE_PHASE_S`) or git could not diff a commit inside its
    #: allowance. Their repositories' branches ARE written; only squash edges wait for the next
    #: pass. ``None`` when no repository reached the content phase at all — an early death must
    #: not read as "0 unchecked". A phase skipped because nothing moved counts 0: measured, with
    #: nothing to check.
    content_merges_unchecked: int | None = None
    #: Knowledge anchors this pass moved back onto their branch's current incarnation, because
    #: git proved their commit is still on the branch's line, and stale anchors it could not
    #: decide (no commit yet, or git could not answer) — ADR-167. ``None`` when no repository
    #: reached the step, so an early death does not read as "nothing was hidden".
    anchors_readmitted: int | None = None
    anchors_undecided: int | None = None
    #: Branches the graph knows and the clone did not show that were NOT marked deleted, because
    #: the branch mirror could not vouch they were gone (ADR-167). ``None`` when no repository
    #: reached the write.
    deletions_deferred: int | None = None
    #: Every repository of this project was inferred, written and its merges settled. False
    #: means the next pass has work left — and, thanks to the caches, less of it.
    converged: bool = True
    refused: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    #: Branches whose overlay lags, as the graph reported them. Carried out of
    #: the sweep rather than re-asked: the sweep is what MOVED them, and it just
    #: wrote the new tips, so this is the first moment the answer is true.
    #: Asking again afterwards would race the next sweep.
    stale_overlays: list[StaleOverlaySpec] = field(default_factory=list)
    #: Stale overlays the per-sweep budget deferred to the next fire, and stale
    #: overlays of branches nobody has touched inside the activity window. Both
    #: are REPORTED rather than dropped — see ``branches.stale_overlays``.
    overlays_deferred: int = 0
    overlays_dormant: int = 0
    #: Stale overlays of branches that are no longer a line of work — merged, or never seen in
    #: a clone — which the graph therefore never ordered. Counted by graph-service, carried
    #: here so the journal and the button report what the queue left out and why.
    overlays_inactive: int = 0
    #: Of the ordered rebuilds — ``len(stale_overlays)`` — how many actually finished
    #: (audit AF-256). Filled by the WORKFLOW after the recompute loop, not by the sweep
    #: activity, because that is where the outcome is known; the sweep only decides what is
    #: stale. Carried here rather than only in the journal so the button and the journal
    #: report the same measured number instead of two answers to one question.
    overlays_rebuilt: int = 0
    #: The pass had nothing to sweep — no repositories at all. NOT an error (audit AF-255).
    nothing_to_sweep: bool = False


@activity.defn
async def resolve_repos_to_sync(
    project_id: str, requester_user_id: str = "",
) -> ReposToSync:
    """Turn a bare project id into the repository set to sweep (B1.5.b).

    The manual trigger knows only which project the user was looking at. Reading
    the project HERE rather than when the RPC arrives is the lesson of the
    2026-07-09 incident (see :mod:`orchestrator_service.activities.
    resolve_analyze_input`): a snapshot taken at request time describes a project
    that may no longer exist by the time the work runs.

    Repositories without a ``repositories.id`` are dropped. The graph scopes
    branches by exactly that (ADR-046), so writing them would produce branches
    nothing can address — the same reason the analysis-side trigger runs in
    repos-mode only.

    Error model, deliberately identical to ``resolve_analyze_input``: a deleted
    project is DATA (``problem`` is set, the caller answers cleanly), anything
    else RAISES so Temporal's activity retry can do its job. Conflating the two
    would turn a state-service blip into "this project has no branches".
    """
    return await _resolve_repos(project_id, requester_user_id)


async def _resolve_repos(
    project_id: str,
    requester_user_id: str,
    *,
    deadline: float | None = DEFAULT_GRPC_TIMEOUT_S,
) -> ReposToSync:
    """:func:`resolve_repos_to_sync` for a caller that runs under its own budget.

    The activity is a thirty-second read and takes the generic deadline. The REFRESH
    reads the same project inside a ten-minute allowance, and a read there must not be
    the cap that fires first — so the deadline is the caller's to pass.
    """
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host, timeout=deadline,
    )
    try:
        resp = await stub.get_project(GetProjectRequest(id=project_id))
    except GRPCError as exc:
        if exc.status == GRPCStatus.NOT_FOUND:
            return ReposToSync(problem="the project does not exist any more")
        raise
    finally:
        await close_channel_safely(channel)

    project = resp.project
    repos = [
        RepoToSync(
            name=r.name, repo_id=r.id,
            canonical_url=r.canonical_url, local_path=r.local_path,
            default_branch=r.default_branch or "main",
            # Mirrors ``resolve_analyze_input``: an unset provider means a local
            # repository. It has no merge requests, so the forge pass skips it
            # and git history is the whole truth there.
            provider=r.provider or "local",
            provider_repo_id=r.provider_repo_id,
        )
        for r in project.repositories
        if r.id
    ]

    problem = ""
    nothing_to_sweep = False
    if not repos:
        total = len(project.repositories)
        if total:
            # A DEFECT: the repositories are there and the graph cannot key branches by them.
            problem = (
                f"none of the project's {total} repositories carry a repository id "
                "— branches are scoped by it and cannot be written without one"
            )
        else:
            # NOT a defect: there is simply nothing to sweep. Kept apart from `problem`
            # because they used to share one channel, and on the live install that one
            # sentence made up 196 of ~200 error rows — 98 fires each for two empty
            # projects — which would bury a real failure in any list of them (AF-255).
            nothing_to_sweep = True

    # Owner-token model (ADR-024 §3): merge requests are listed under the
    # project OWNER's forge identity; whoever pressed the button is the
    # fallback for a project whose owner has no token.
    return ReposToSync(
        repos=repos,
        owner_user_id=project.owner_id or requester_user_id,
        problem=problem,
        nothing_to_sweep=nothing_to_sweep,
    )


@dataclass
class BranchRefsRefresh:
    """What one ref refresh did: how many repositories' refs MOVED, and which it could not read.

    ``unread`` holds one sentence per repository whose mirror FAILED (git could not list or
    fetch its heads), in git's own words and with the credential outage as the cause when there
    was one. It is the pass's error, not the mirror's detail: the sweep that follows reads the
    clone, so it swept those branches as Council last read them — and until 2026-09-23 the row
    said ``errors: []`` about exactly that (defect E, git_test).

    A pass that ran OUT OF TIME is deliberately not listed: its heads are deferred to the next
    pass by design (ADR-115), which is progress rather than failure, and a state in the failure
    channel buries the real failures (AF-255). ``BranchMirrorKeepsFallingBehind`` is what says
    when deferral keeps happening.
    """

    refreshed: int = 0
    unread: list[str] = field(default_factory=list)


@dataclass
class ForkMergeRequests:
    """A repository's open merge requests from forks, as the merge-request mirror needs them.

    ``complete`` is false when the forge's answer filled :data:`MERGE_REQUEST_MIRROR_CAP`: more may
    exist, so "not listed" is not "closed". ``unreadable`` says, in the forge's words, why nothing
    could be listed; empty when the forge answered — and an answer with no merge request in it is
    then a fact, unlike a forge listing no BRANCHES.
    """

    heads: list[MergeRequestHead] = field(default_factory=list)
    complete: bool = True
    unreadable: str = ""


async def _list_fork_merge_requests(repo: RepoToSync, owner_user_id: str) -> ForkMergeRequests:
    """The forge's open merge requests from forks of *repo*, under the project owner's identity.

    **What this does NOT do.** It keeps nothing but forks with a line and a head: a merge request
    from the repository itself is reviewed on its branch, which the branch mirror already holds,
    and one whose forge named no head cannot be fetched. It does not page past
    :data:`MERGE_REQUEST_MIRROR_CAP`, and says so in ``complete``. It carries each merge request's
    whole description across the hop — about 1 MB on keycloak, 11 MB at ten times it — because the
    listing RPC is shared with the screens that show them; grpclib caps no message, and none of it
    reaches Temporal. It never raises: a forge that cannot be asked is ``unreadable``, and the
    mirror then leaves every line as it was.

    The deadline is the refresh's own budget (case 4 of the budgeted-RPC rule): the listing runs
    inside :func:`refresh_branch_refs_v2`, whose ``start_to_close`` is :data:`REFRESH_BUDGET_S`.
    """
    stub, channel = create_stub(
        ForgeServiceStub, settings.forge_service_host,
        timeout=deadline_for_budget(REFRESH_BUDGET_S),
    )
    try:
        response = await stub.list_open_m_rs(ListOpenMRsRequest(
            user_id=owner_user_id,
            provider=repo.provider,
            provider_repo_id=repo.provider_repo_id,
            limit=MERGE_REQUEST_MIRROR_CAP,
        ))
    except GRPCError as exc:
        logger.warning(
            "listing the open merge requests of %s failed", repo.name or ".", exc_info=True,
        )
        return ForkMergeRequests(
            complete=False,
            unreadable=(
                f"the forge's open merge requests could not be listed: "
                f"{exc.status.name}: {exc.message or 'no detail'}"
            ),
        )
    except Exception as exc:  # noqa: BLE001 — errors-as-data: the pass names it, see docstring
        logger.warning(
            "listing the open merge requests of %s failed", repo.name or ".", exc_info=True,
        )
        return ForkMergeRequests(
            complete=False,
            unreadable=(
                f"the forge's open merge requests could not be listed: "
                f"{type(exc).__name__}: {exc}"
            ),
        )
    finally:
        await close_channel_safely(channel)
    return ForkMergeRequests(
        heads=[_fork_head(mr) for mr in response.mrs if _fetchable_fork(mr)],
        complete=len(response.mrs) < MERGE_REQUEST_MIRROR_CAP,
    )


def _fetchable_fork(mr: ForgeMergeRequest) -> bool:
    """A merge request from a fork with a line, a head, and somewhere to fetch that head from:
    the target's own head ref, or — where the target keeps none (Bitbucket, ADR-213) — the fork."""
    return (
        mr.source_is_fork and bool(mr.head_ref or mr.source_clone_url) and bool(mr.head_sha)
        and merge_request_number(mr.line) == mr.number > 0
    )


def _fork_head(mr: ForgeMergeRequest) -> MergeRequestHead:
    return MergeRequestHead(
        line=mr.line, number=mr.number, head_ref=mr.head_ref, head_sha=mr.head_sha,
        target_branch=mr.target_branch, source_repository=mr.source_repository,
        source_branch=mr.source_branch, source_clone_url=mr.source_clone_url,
    )


async def _mirror_fork_merge_requests(
    repo: RepoToSync, repo_dir: Path, *, owner_user_id: str, creds: ForgeCredentialResult,
) -> str:
    """List *repo*'s open merge requests from forks and bring their heads in (ADR-181).

    Returns the sentence for the pass's ``unread`` when the forge could not be listed or git could
    not bring the heads in, and ``""`` otherwise. A pass that ran out of allowance is progress, as
    for the branches, and says nothing here.
    """
    listing = await _list_fork_merge_requests(repo, owner_user_id)
    if listing.unreadable:
        return merge_request_refresh_failure_message(
            repo=repo.name, failures=[listing.unreadable],
        )
    outcome = await populate_merge_request_heads(
        repo_dir, listing.heads, complete=listing.complete,
        git_username=creds.username, git_token=creds.token,
    )
    if outcome.behind_because == MIRROR_GIT_FAILED:
        return merge_request_refresh_failure_message(repo=repo.name, failures=outcome.failures)
    return ""


@activity.defn
async def refresh_branch_refs(project_id: str, user_id: str = "") -> int:
    """The ref refresh for a pass scheduled by code older than ``refresh_branch_refs_v2``.

    Kept, and kept meaning exactly what it meant — repositories whose refs moved — because a
    workflow history records the activity it scheduled by NAME, and one recorded before the v2
    activity replays against this one (ADR-047). Same implementation; it drops the report.
    """
    return (await _refresh_branch_refs(project_id, user_id)).refreshed


async def _tree_or_prepare(
    project_id: str, repo: RepoToSync, owner_user_id: str, result: BranchRefsRefresh,
) -> tuple[Path, str]:
    """The repository's tree — fetched first when the project's root was never prepared.

    Before this, only an analysis prepared `<clones>/<project>/<repo>`, so a branch pass on a new
    project answered "no directory at /clones/…" and read as a breakage (defect 973083ff). The
    tree is materialised by the analysis's own code (`materialise_missing`), with a forge token
    minted as the mirror mints it. A fetch that fails is named in `unread` with git's words.
    """
    repo_dir, unreadable = repo_tree(Path(settings.clones_dir), project_id, repo.name)
    if not unreadable or not repo.name or repo_dir.exists() or repo_dir.is_symlink():
        return repo_dir, unreadable
    forge = bool(repo.provider) and repo.provider != "local"
    creds = (
        await get_forge_push_credential(owner_user_id, repo.provider, repo.provider_repo_id)
        if forge else None
    )
    prepared = await materialise_missing(project_id, RepoToPrepare(
        name=repo.name, provider=repo.provider or "local", canonical_url=repo.canonical_url,
        branch=repo.default_branch or "main", local_path=repo.local_path,
        git_username=creds.username if creds else "", git_token=creds.token if creds else "",
        provider_repo_id=repo.provider_repo_id,
    ))
    if prepared.error:
        cause = f" (forge credential: {creds.error})" if creds and creds.error else ""
        result.unread.append(
            f"{repo.name}: the repository could not be fetched for its first read of branches "
            f"— {prepared.error}{cause}",
        )
        return repo_dir, prepared.error
    return repo_tree(Path(settings.clones_dir), project_id, repo.name)


@activity.defn
async def refresh_branch_refs_v2(project_id: str, user_id: str = "") -> BranchRefsRefresh:
    """Bring each repository's remote refs up to date, and say which forges could not be read.

    See :class:`BranchRefsRefresh` for what the answer means and why a deferral is not in it.
    """
    return await _refresh_branch_refs(project_id, user_id)


async def _refresh_branch_refs(project_id: str, user_id: str) -> BranchRefsRefresh:
    """Bring each repository's remote refs up to date.

    The manual sweep exists to answer "is Council's picture of my repositories
    still true RIGHT NOW?" (B1.5.b). It reads the clone, and the clone is only
    refreshed by an analysis — so before this, pressing the button right after a
    push answered confidently from a stale clone: the branch was not there, and
    nothing said the picture was old. Found on the first live e2e (2026-08-02),
    where the sweep reported 6 branches while the forge had 8.

    **Refs only — never a checkout.** ``prepare_project_root`` would also fix the
    staleness, and it is the wrong tool: it checks out, and the working tree is
    what a running analysis is reading. That race is precisely why the sweep
    itself refuses to fetch. A mirror pass (``populate_remote_branches``: list the
    forge's heads, drop the gone ones, fetch the moved ones into ``origin/*``)
    touches no working tree — and it still is NOT safe to run beside an analysis's
    clone step on the same clone, so it takes turns with it (``clone_writer``). Its
    fetch rewrote ``FETCH_HEAD`` under that step's checkout, which then analysed the
    alphabetically first branch as the default one (big-crm, 2026-09-22), and two
    fetches into one repository collide on git's locks. Local
    repositories are skipped: their tree is the user's own checkout, current by
    definition, and not Council's to write into.

    **The merge requests opened from forks follow the branches (ADR-181).** Their heads live in
    other repositories, so no branch mirror sees them: the forge is asked for the repository's
    open merge requests (:func:`_list_fork_merge_requests`) and the merge-request mirror brings the
    forks' heads in from the forge's own refs. A listing the forge refused is named in ``unread``
    and removes nothing.

    Never raises: the sweep still reports what it found. ``refreshed`` counts the
    repositories whose refs actually CHANGED — not how many were attempted, because
    the first version of this counted attempts and reported success while every
    fetch was failing for want of a credential. ``unread`` names the ones whose forge
    did not answer, because a count of moves cannot tell "nothing moved" from
    "nothing could be asked".
    """
    resolved = await _resolve_repos(
        project_id, user_id, deadline=deadline_for_budget(REFRESH_BUDGET_S),
    )
    result = BranchRefsRefresh()
    owner = resolved.owner_user_id or user_id
    for repo in resolved.repos:
        repo_dir, unreadable = await _tree_or_prepare(
            project_id, repo, owner, result,
        )
        if unreadable:
            # Named, because a silent skip is indistinguishable from a repository whose refs did
            # not move; a tree that could not be FETCHED is already in `unread` with its cause.
            logger.debug("skipping %s: %s", repo.name or ".", unreadable)
            continue
        if not repo.provider or repo.provider == "local":
            # Nothing to refresh: a local repository's tree IS the user's own checkout,
            # reached through a symlink into /projects, so its branches are local heads and
            # always current (KB 60ebcd7e). Mirroring it was not only useless but a write
            # into a tree Council does not own — on a read-only mount, so it failed every
            # pass: 38 times in 72 hours on production ("Read-only file system", 2026-09-21).
            logger.debug("skipping %s: a local repository has no forge to mirror", repo.name)
            continue
        # A JIT-minted forge token, exactly as the clone path does (ADR-024/025).
        # Without it a private repository answers `could not read Username` and
        # the refresh silently does nothing — which is how the first version of
        # this activity shipped, and why it is checked live rather than assumed.
        creds = await get_forge_push_credential(owner, repo.provider, repo.provider_repo_id)
        before = (await list_branches(repo_dir)).refs
        outcome = await populate_remote_branches(
            repo_dir,
            git_username=creds.username,
            git_token=creds.token,
            depth=settings.clone_depth,
        )
        branches_unread = outcome.behind_because == MIRROR_GIT_FAILED
        if branches_unread:
            result.unread.append(branch_refresh_failure_message(
                repo=repo.name, failures=outcome.failures, credential_error=creds.error,
            ))
        merge_requests_unread = await _mirror_fork_merge_requests(
            repo, repo_dir, owner_user_id=owner, creds=creds,
        )
        # One sentence per repository: when its forge could not be read at all, the branch
        # sentence already says so, and the same outage is what failed the merge requests.
        if merge_requests_unread and not branches_unread:
            result.unread.append(merge_requests_unread)
        await _maintain_after_ref_refresh(project_id, repo, repo_dir, None if branches_unread else creds, result)
        after = (await list_branches(repo_dir)).refs
        if {b.name: b.tip_sha for b in before} != {b.name: b.tip_sha for b in after}:
            result.refreshed += 1
    logger.info(
        "refreshed refs for %d/%d repositories of %s (%d could not be read)",
        result.refreshed, len(resolved.repos), project_id, len(result.unread),
    )
    return result


@activity.defn
async def sync_project_branches(
    project_id: str,
    repos: list[RepoToSync],
    known_parents: dict[str, str] | None = None,
    owner_user_id: str = "",
) -> BranchSyncResult:
    """Read every repository's branches and mirror them into the graph.

    ``known_parents`` maps ``"<repo_id>/<branch>"`` to the branch it was actually
    cut from — a workspace task records its ``base_branch`` and therefore *knows*
    what git can only guess. Those entries are written with
    ``parent_inferred=false``; everything else is inferred and says so
    (ADR-061 §7).

    One repository's failure costs that repository, not the sweep. A multi-repo
    project has up to 26 of them here, and losing 25 because one clone is
    unreadable is the failure mode ADR-060 §3 already fixed for analysis layers.

    **Two phases, and their order is the point (ADR-168).** Phase one writes every repository's
    branches — parents, deletions, and every merge that is cheap to find. Phase two looks for
    content merges (a squash nobody reported) and adds what it finds as an ADDITIVE write. So a
    branch that exists reaches the graph whatever becomes of the squash search. On 2026-09-25 that
    search outlasted the heartbeat window on every hourly pass of three production repositories,
    and because it ran BEFORE the only write, no new branch of big-crm had reached the graph
    for three days — a review of one could not even start. Every repository is written before any
    of them starts its content phase, so one repository's search cannot cost another its branches.
    """
    result = BranchSyncResult()
    # One clock for both phases, read once. `monotonic` rather than the wall clock: the question
    # is "how long have we been working", and a clock stepped by ntp would answer it with a
    # number that has nothing to do with the work.
    started = monotonic()
    infer_deadline = started + INFER_PHASE_S
    merge_deadline = started + MERGE_PHASE_S
    # Explicitly supplied parents win: a caller that passes them knows
    # something the stored task rows do not.
    parents = {
        **await _known_parents_from_tasks(project_id, repos),
        **(known_parents or {}),
    }

    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(SWEEP_BUDGET_S),
    )
    try:
        written: list[_WrittenRepository] = []
        for repo in repos:
            try:
                landing = await _write_branches(
                    stub, project_id, repo, parents, result, owner_user_id,
                    infer_deadline=infer_deadline,
                )
            except Exception as exc:  # noqa: BLE001 — per-repository isolation
                result.errors.append(f"{repo.name or '.'}: {exc}")
                logger.warning(
                    "branch sync failed for repo %s of project %s",
                    repo.name or ".", project_id, exc_info=True,
                )
                continue
            if landing is not None:
                written.append(landing)
        for landing in written:
            try:
                await _settle_merges(
                    stub, project_id, landing, result, merge_deadline=merge_deadline,
                )
            except Exception as exc:  # noqa: BLE001 — per-repository isolation
                # The branches are written; what is missing is this pass's landing, so the
                # next one runs the merge passes again rather than trusting them.
                result.converged = False
                result.errors.append(
                    f"{landing.repo.name or '.'}: content merges were not settled: {exc}",
                )
                logger.warning(
                    "settling the content merges failed for repo %s of project %s",
                    landing.repo.name or ".", project_id, exc_info=True,
                )
            clone = Clone(landing.repo_dir, landing.shallow, _beat)
            await settle_line_cutoffs(stub, project_id, landing.repo, result, clone)
    finally:
        await close_channel_safely(channel)

    log_branch_sync(logger, project_id, result)
    return result


#: The most answers one cache write carries.
#:
#: Batches rather than one write at the end, because the pass this cache exists for is the one
#: that runs out of budget: a cache written only on success is empty exactly when it is needed.
#: This bounds the size of a write; :data:`_INFERENCE_WRITE_EVERY_S` bounds what a kill costs.
_INFERENCE_BATCH = 200

#: The longest stretch of answers the pass keeps unwritten, in seconds.
#:
#: By count alone a kill cost up to two hundred full inferences — on big-crm more than the
#: heartbeat timeout, so the kill always came before the first write. By time it costs a minute
#: of work whatever a single ranking takes, for one small write a minute.
_INFERENCE_WRITE_EVERY_S = 60.0


async def _maintain_after_ref_refresh(
    project_id: str, repo: RepoToSync, repo_dir: Path, creds: ForgeCredentialResult | None, result: BranchRefsRefresh,
) -> None:
    if creds is not None and (repo_dir / ".git" / "shallow").is_file():
        history_error = await _refresh_branch_history(project_id, repo, repo_dir, creds)
        if history_error:
            result.unread.append(f"{repo.name}: {history_error}")
    maintained = await maintain_clone(repo_dir)
    if maintained:
        logger.warning("maintenance of %s: %s", repo_dir, maintained)


async def _refresh_branch_history(
    project_id: str, repo: RepoToSync, repo_dir: Path, creds: ForgeCredentialResult,
) -> str:
    priorities = [repo.default_branch]
    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host, timeout=deadline_for_budget(REFRESH_BUDGET_S),
    )
    try:
        async with asyncio.timeout(bounded_timeout(5)):
            listing = await stub.list_line_cutoffs(ListLineCutoffsRequest(project_id=project_id, repo_id=repo.repo_id))
        priorities.extend(base.line for base in listing.bases)
        priorities.extend(name for fork in listing.forks for name in (fork.branch, fork.line))
    except Exception:  # noqa: BLE001 — without graph priorities, the rotating batch still runs
        logger.warning("could not prioritise history repair for %s", repo.repo_id, exc_info=True)
    finally:
        await close_channel_safely(channel)
    return await deepen_managed_clone(
        repo_dir, HistoryFetch(priorities, creds.username, creds.token),
    )


@dataclass(frozen=True)
class KnownBranches:
    """What Council currently believes one repository's branches are, by branch name.

    ``own_work`` — the commits each branch was seen carrying ahead of the default (ADR-061
    amendment 2026-10-28): the evidence the merge passes need to tell a fast-forward into the
    default from descent, recorded by earlier passes because this one can no longer see it.
    """

    tips: dict[str, str] = field(default_factory=dict)
    parents: dict[str, str] = field(default_factory=dict)
    own_work: dict[str, frozenset[str]] = field(default_factory=dict)
    deleted: frozenset[str] = frozenset()
    inferred: frozenset[str] = frozenset()

    def inference_parents(self) -> dict[str, str]:
        return {name: parent for name, parent in self.parents.items() if name in self.inferred}

    def active_tips(self) -> dict[str, str]:
        return {name: tip for name, tip in self.tips.items() if name not in self.deleted}

    def cycle_parents(self, current: Mapping[str, str], *, shallow: bool) -> dict[str, str]:
        if not shallow:
            return self.parents
        before = self.active_tips()
        unchanged = {name for name, tip in current.items() if before.get(name) == tip}
        return {
            name: parent for name, parent in self.parents.items()
            if name in unchanged and (not parent or parent in unchanged)
        }


async def _known_branches(
    stub: GraphServiceStub, project_id: str, repo_id: str,
) -> KnownBranches:
    """What Council currently believes this repository's branches are.

    Tips, parents and own work by branch name. Needed so a branch that has
    VANISHED from the clone can still be asked about: both its tip and its parent
    live on the graph node, and git answers for a commit whose ref is gone (see
    ``_merges_from_vanished``). The parent cannot come from the git-side
    inference here — that only covers branches git can still see.

    Never raises. Losing this costs the rescue of a squash-and-delete merge for
    one sweep — the next one tries again — while letting it escape would fail a
    sweep that had nothing else wrong with it.
    """
    try:
        resp = await stub.get_branches(ProjectRequest(project_id=project_id))
        payload = json.loads(resp.json_payload or "{}")
    except Exception:  # noqa: BLE001 — see docstring
        logger.warning(
            "could not read known branches of %s; a branch deleted since the "
            "last sweep cannot be checked for a merge this time",
            repo_id, exc_info=True,
        )
        return KnownBranches()
    return _vanishable(payload.get("branches", []), repo_id)


async def _repair_parent_chains(
    specs: list[BranchSpec],
    repo_dir: Path,
    refs: list[BranchRef],
    repo: RepoToSync,
    known_before: set[str],
    recorded_parents: Mapping[str, str] | None = None,
    *,
    index: ReachabilityIndex,
) -> None:
    """Apply :func:`resolve_parent_cycles` to the specs, in place.

    The adapter: it owns the two git questions the pure resolver asks — re-infer
    a branch's parent while pretending the cycle does not exist, and count how
    far the answer is. Both use the same helpers the sweep already uses, so a
    repaired parent is one the ordinary rule would have produced anyway.

    A repaired parent stays flagged ``parent_inferred``: it is still a guess,
    just one that does not strand its branch. A parent taken as FACT from a
    workspace task cannot be in a cycle to begin with — it is what the task was
    told to cut from — so nothing here can overwrite one.
    """
    parents = {s.name: s.parent for s in specs}
    if not parents:
        return

    by_name = {r.name: r for r in refs}

    async def _reinfer(name: str, excluded: frozenset[str]) -> str:
        ref = by_name.get(name)
        if ref is None:
            return ""
        # One ranking, announced like every other (see SWEEP_HEARTBEAT): a repair of a large
        # loop asks many of them in a row.
        _beat(f"{repo.name or '.'}: repairing the parent chain of {name}")
        # The sweep's own index, narrowed by the candidate list rather than rebuilt: the
        # repair asks with the cycle left out, and a per-question graph read is what made
        # this step 64% of a cold pass (2026-09-16).
        guess = await rank_parent(
            repo_dir,
            branch=ref,
            candidates=[c for c in refs if c.name not in excluded],
            default_branch=repo.default_branch,
            index=index,
        )
        return "" if guess.incomplete else guess.parent

    async def _distance(name: str, parent: str) -> int:
        me, them = by_name.get(name), by_name.get(parent)
        if me is None or them is None:
            return 0
        _beat(f"{repo.name or '.'}: measuring {name} against {parent}")
        rc, out = await _git_count(repo_dir, them.tip_sha, me.tip_sha)
        return out if rc else 0

    fixed, repaired = await resolve_parent_cycles(
        parents,
        default_branch=repo.default_branch,
        known_before=known_before,
        reinfer=_reinfer,
        distance=_distance,
        fixed_parents=frozenset(
            s.name for s in specs if s.parent and not s.parent_inferred
        ),
        recorded_parents=recorded_parents,
    )
    if not repaired:
        return
    changed = set(repaired)
    for spec in specs:
        if spec.name in changed:
            spec.parent = fixed[spec.name]
            spec.parent_inferred = True


async def _git_count(repo_dir: Path, base: str, tip: str) -> tuple[bool, int]:
    """Commits *tip* has that *base* does not. ``(False, 0)`` if git cannot say."""
    from ai_council_shared.git_branches.runner import run_git  # noqa: PLC0415

    rc, out, _ = await run_git(repo_dir, "rev-list", "--count", f"{base}..{tip}")
    if rc != 0:
        return False, 0
    try:
        return True, int(out.strip() or "0")
    except ValueError:
        return False, 0


class ParentRepairDidNotConvergeError(RuntimeError):
    """The repair ran its rounds and a chain still ends nowhere.

    Raised rather than logged, and named rather than left to a timeout. A repair that oscillates
    would otherwise run until the activity's 30-minute budget kills it — and a budget death reads
    as "the work is large", which is the reading that left this sweep failing every hour for three
    weeks while the cause sat in one step.
    """


#: How many times the repair may walk the map before it gives up.
#:
#: One round settles the ordinary case; a second exists because a repair's LANDING can itself be
#: unfinished — a name this map does not hold, or one whose own chain leads back. Eight is well
#: past anything observed (live repairs settle in one) and small enough that an oscillation is
#: reported in milliseconds rather than at the activity's budget.
_MAX_REPAIR_ROUNDS = 8


def _chain_is_broken(
    parents: Mapping[str, str], start: str, default_branch: str,
) -> list[str]:
    """The cycle *start* falls into, or [] if its chain ends at the default.

    Walking up ``BRANCHED_FROM`` is how a reader collects what it may see, so a
    chain that never reaches the default costs its branches everything the
    default knows — and, because the loop is mutual, hands each of them the
    other's private work.

    A chain ending in an EMPTY parent is fine: that branch simply stands alone.
    A chain ending in a name nothing has is not — it strands the same way a
    cycle does.
    """
    seen: list[str] = []
    node = start
    while node and node != default_branch:
        if node in seen:
            return seen[seen.index(node):]
        if node not in parents:
            return seen or [start]
        seen.append(node)
        node = parents[node]
    return []


async def resolve_parent_cycles(
    parents: Mapping[str, str],
    *,
    default_branch: str,
    known_before: set[str],
    reinfer: Callable[[str, frozenset[str]], Awaitable[str]],
    distance: Callable[[str, str], Awaitable[int]],
    fixed_parents: frozenset[str] = frozenset(),
    recorded_parents: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Redraw the one wrong edge in every parent chain that loops.

    Git records nothing about where a branch was cut from, so the parent is
    inferred: the branch whose history joins this one latest. Asked about a
    single branch that rule is honest; asked about two branches sitting on the
    SAME commit it answers symmetrically — each is nought commits from the
    other — and symmetry is a cycle. ``git checkout -b fresh a`` before the
    first commit produces exactly that, which makes this the most ordinary state
    a branch can be in.

    Measured on a real graph, a cycle costs two things at once: ``a`` stopped
    seeing the default branch's knowledge, and started seeing a note written on
    ``fresh`` that was never merged into it. The 743-branch repository holds the
    other shape — siblings diverged from one point — in four cycles over 11
    branches.

    **The ranking is not touched.** Every pairwise answer is right in isolation;
    only the assembled map is wrong, so only the map is repaired. Narrowing the
    ranking to dodge a cycle is what caused D9: excluding a candidate to break
    one cycle sent the inference into an unrelated sibling and leaked its
    knowledge.

    Which edge is the wrong one is decided by a FACT Council has and git does
    not — which branches existed at the previous sweep. A branch cannot have
    been cut from one that did not exist yet, so an edge from a known branch to
    a new one is backwards, and that is the one redrawn. Between two branches of
    the same age the fact runs out; then the nearer one when re-inferred outside
    the cycle wins, and an exact tie breaks alphabetically — the same repository
    must repair the same way on every sweep, or the graph churns.

    Re-inference EXCLUDES the cycle rather than pointing at the default: a cycle
    inside a stack has to land back on its own base, or the repair would cost
    those branches their real parent's knowledge to save the default's.

    ``fixed_parents`` names branches whose parent Council was TOLD rather than
    guessed — a workspace task carries the branch it was cut from (ADR-061 §7).
    Those are never redrawn: replacing a fact with a guess to tidy a chain is
    strictly worse than leaving the chain untidy, and a cycle made entirely of
    facts is the world being odd rather than the inference being wrong. Caught
    by the existing task-parent tests, which this repair broke on its first
    attempt by clobbering exactly those.

    ``recorded_parents`` is what the graph already holds, and it is what makes
    the repair a FIXED POINT. The inference re-derives the same cycle on every
    sweep, so the same question is asked again — and the first version answered
    it differently the second time, because "which branches existed at the
    previous sweep" discriminates on the sweep a branch APPEARS and never after.
    Live on ``git_test``, ``feat/rewind`` and ``feat/offshoot`` swapped parents
    between two consecutive sweeps, which would have handed their readers the
    default's knowledge on alternate sweeps. So the member whose RECORDED parent
    already lies outside the cycle is redrawn first: that is the edge the last
    repair drew, and redrawing it lands in the same place.

    Costs nothing when nothing is broken — one walk over a dict, no subprocess.
    """
    fixed = dict(parents)
    recorded = recorded_parents or {}
    repaired: list[str] = []
    # One answer per (branch, exclusion), because the RANKING's answer is the REPAIR's answer.
    # Asking twice bought nothing and cost a git walk — and this step measured 4 589 s, 64 % of a
    # cold pass, in 1 974 re-inferences over 865 branches (2026-09-16).
    asked: dict[tuple[str, frozenset[str]], str] = {}
    # Victims already given their recorded parent. A recorded parent can itself be stranded, and
    # without this the next round would hand back the same value for ever.
    took_recorded: set[str] = set()

    async def _ask(name: str, excluded: frozenset[str]) -> str:
        key = (name, excluded)
        if key not in asked:
            asked[key] = await reinfer(name, excluded)
        return asked[key]

    def _subtree(root: str) -> set[str]:
        """Every branch whose chain passes through ``root`` — including ``root``.

        Excluded from a re-inference together with the cycle: landing a branch on its own
        descendant closes a NEW loop, which the single-pass version then never looked at.
        """
        out = {root}
        for name in fixed:
            node, hops = name, 0
            while node and hops <= len(fixed):
                if node == root:
                    out.add(name)
                    break
                node = fixed.get(node, "")
                hops += 1
        return out

    def _unfinished() -> list[list[str]]:
        """Chains that end nowhere. A loop made ENTIRELY of facts is finished — the world being
        odd rather than the inference being wrong."""
        out: list[list[str]] = []
        for name in sorted(fixed):
            if name == default_branch:
                continue
            broken = _chain_is_broken(fixed, name, default_branch)
            if broken and not all(member in fixed_parents for member in broken):
                out.append(broken)
        return out

    # Rounds end when nothing MOVES, not when everything is finished.
    #
    # The two are different, and the difference is a live case: a chain can end in a name this map
    # does not hold — a parent recorded for a branch the sweep is no longer writing. The repair
    # redraws it once and then has nothing further to offer, so demanding "finished" would refuse
    # the whole repository over a state the repair cannot improve. What DOES deserve a refusal is
    # a repair that keeps moving edges round after round: that is an oscillation, and left alone
    # it burns the activity's whole budget and dies looking like slow work.
    for _round in range(_MAX_REPAIR_ROUNDS):
        moved_this_round = False
        # Deterministic order: the map is a dict and its iteration order is an
        # accident of insertion, while the repair must not be.
        for start in sorted(fixed):
            if start == default_branch:
                continue
            cycle = _chain_is_broken(fixed, start, default_branch)
            if not cycle:
                continue

            members = frozenset(cycle)
            redrawable = [name for name in cycle if name not in fixed_parents]
            if not redrawable:
                # Every edge here is a fact. Nothing to correct: report it and move
                # on rather than overwrite something Council was told.
                logger.warning(
                    "parent chain through %s never reaches %s, and every parent in "
                    "it is a recorded fact — leaving it alone",
                    ", ".join(sorted(cycle)), default_branch or "the default branch",
                )
                continue
            # Already settled by an earlier sweep: its recorded parent lies outside
            # this cycle, so redrawing it reproduces the same answer. Checked FIRST
            # because it is what keeps the repair idempotent — and TAKEN rather than
            # re-derived, because "re-inference reproduces it" is exactly why asking
            # again is waste.
            settled = sorted(
                name for name in redrawable
                if name in recorded and recorded[name] not in members
                and name not in took_recorded
            )
            # Provably backwards: this branch existed already and points at one that
            # did not. Prefer those; among them the age fact has already spoken, so
            # order by name only.
            backwards = sorted(
                name for name in redrawable
                if name in known_before and fixed.get(name, "") not in known_before
            )
            if settled:
                victim = settled[0]
                moved_this_round = moved_this_round or fixed[victim] != recorded[victim]
                fixed[victim] = recorded[victim]
                took_recorded.add(victim)
                if victim not in repaired:
                    repaired.append(victim)
                continue
            if backwards:
                victim = backwards[0]
            else:
                ranked: list[tuple[int, str]] = []
                for name in sorted(redrawable):
                    landing = await _ask(name, members | _subtree(name))
                    hops = await distance(name, landing) if landing else 0
                    ranked.append((hops, name))
                ranked.sort()
                victim = ranked[0][1]

            landing = await _ask(victim, members | _subtree(victim))
            moved_this_round = moved_this_round or fixed[victim] != landing
            fixed[victim] = landing
            if victim not in repaired:
                repaired.append(victim)

        if not moved_this_round or not _unfinished():
            break
    else:
        raise ParentRepairDidNotConvergeError(
            f"the parent repair was still moving edges after {_MAX_REPAIR_ROUNDS} rounds; "
            f"chains that end nowhere: "
            + "; ".join(", ".join(sorted(chain)) for chain in _unfinished()[:5]),
        )

    # The graph already holds most of these, and a warning that fires on every hourly pass is one
    # the reader learns to skip — and then misses the pass that mattered. Only a repair whose
    # answer DIFFERS from what is recorded is news.
    moved = [name for name in repaired if recorded.get(name, "") != fixed[name]]
    if moved:
        logger.warning(
            "repaired %d parent chain(s) that never reached %s: %s — a branch "
            "cut from another before its first commit makes the two adopt each "
            "other, which costs both the default's knowledge",
            len(moved), default_branch or "the default branch",
            ", ".join(moved),
        )
    return fixed, repaired


def _vanishable(rows: Sequence[Mapping[str, Any]], repo_id: str) -> KnownBranches:
    """Branches worth asking git about should they turn out to be gone.

    ``deleted`` branches are INCLUDED. Excluding them made the rescue in
    :func:`_merges_from_vanished` one-shot: a sweep landing between the deletion
    and the target's push marks the branch deleted, and from then on it would be
    invisible here — so the merge could never be noticed afterwards, however
    plainly git could prove it. Now every sweep gets another chance, and a branch
    that turns out to have been merged is re-marked ``merged``.

    ``merged`` branches are EXCLUDED, and that is the other half of the same
    thought: the rescue exists for a merge nobody recorded, and this one is
    recorded. Once ancestry started being asked of every live branch (D13),
    re-asking about them stopped being merely wasteful — an old branch really
    merged into the default is contained in every branch cut from the default
    afterwards, and the pass wrote that down as eight fresh merges into
    unrelated work, on every sweep.

    A merge request's line (``merge_request`` set, ADR-181) is EXCLUDED too: what became of a
    merge request is the forge's word (:func:`_merges_from_forge`), not a question for git — its
    head was fetched at ``--depth=1``, and a closed pull request's commits are in the target's
    history exactly as often as they were merged, which the forge already said.
    """
    kept = [
        row for row in rows
        if row.get("repo_id") == repo_id
        and row.get("name")
        and row.get("status") != BRANCH_STATUS_MERGED
        and not _carries_a_merge_request(row)
    ]
    return _known_branch_rows(kept)


def _known_branch_rows(kept: Sequence[Mapping[str, Any]]) -> KnownBranches:
    return KnownBranches(
        tips={str(r["name"]): str(r.get("tip_sha") or "") for r in kept},
        parents={str(r["name"]): str(r.get("parent") or "") for r in kept},
        deleted=frozenset(str(r["name"]) for r in kept if r.get("status") == BRANCH_STATUS_DELETED),
        inferred=frozenset(str(r["name"]) for r in kept if r.get("parent_inferred") is True),
        own_work={str(r["name"]): frozenset(str(s) for s in r.get("own_work") or () if s) for r in kept},
    )


def _carries_a_merge_request(row: Mapping[str, Any]) -> bool:
    """Is this graph row a merge request's line (ADR-181)? Unreadable reads as "an ordinary branch"."""
    try:
        return int(row.get("merge_request") or 0) > 0
    except (TypeError, ValueError):
        return False


def _beat(what: str) -> None:
    """Say the pass is alive, and say what it is on.

    Two things, and the second is what makes this worth a function. A silent activity is
    declared dead only when its own `start_to_close` expires, so an orchestrator restarted two
    minutes into a thirty-minute sweep costs twenty-eight minutes of nothing — with a beat, the
    same death is noticed within `heartbeat_timeout`. And the detail is the pass's only
    progress report: until it writes, nothing outside says which of a project's repositories
    it is chewing on, or whether a large one is moving at all.

    Guarded by `in_activity` rather than by a try/except, because the two callers that are NOT
    in an activity — the tests that drive `_sync_one` directly, and any future in-process
    caller — are a legitimate case, while an error from inside a real activity is not something
    to swallow quietly.
    """
    if activity.in_activity():
        activity.heartbeat(what)


@dataclass
class _WrittenRepository:
    """What the content phase needs of a repository whose branches the first phase wrote."""

    repo: RepoToSync
    repo_dir: Path
    refs: list[BranchRef]
    #: The parents the graph was just given: where a level of a stack is squashed.
    parent_of: dict[str, str]
    #: Every (source, target) the authoritative write carried. The content phase does not write
    #: them again — the forge's version names the real merge commit, and an edge written twice
    #: keeps whichever props came last, which would move a squash anchor onto the target's tip.
    written_pairs: set[tuple[str, str]]
    #: One answer per branch of this pass. The landing batch must name them ALL: graph-service
    #: drops every record a finished batch leaves out (``DROP_STALE_INFERENCE``).
    records: list[BranchInferenceRecord]
    shallow: bool
    #: Nothing moved since a pass that landed, so the content phase has nothing to ask.
    unchanged: bool
    patch_ids: PatchIds
    #: How many patch-ids the memory held when it was read; it is written back only if it grew.
    patch_ids_loaded: int
    inference_recipe: str = INFERENCE_RECIPE


def _patch_id_memory(project_id: str, repo_id: str) -> Path:
    """Where the sweep keeps one repository's patch-ids between passes (ADR-168).

    **What nothing does**: remove the file of a deleted project. The clones of a deleted project
    are not removed either; the file is bounded by the repository's history, about 80 bytes a
    commit. Keyed by the repository's id rather than its directory name, so a renamed directory
    keeps its memory and two repositories never share one.
    """
    return StagingArea(Path(settings.clones_dir), BRANCH_SWEEP_CACHE_AREA).path(
        project_id, repo_id, patch_id_file_name(),
    )


@contextlib.asynccontextmanager
async def _waiting_on(where: str) -> AsyncIterator[None]:
    """Beat while the block waits on graph-service, saying what it waits for and for how long.

    What it does not do: bound the wait or shorten it — the RPC's own deadline bounds it
    (``deadline_for_budget(SWEEP_BUDGET_S)`` on the stub). It covers the one silence the per-unit
    beats cannot: a unit whose length is ANOTHER service's load. Measured on the stand
    2026-09-25: with an analysis of the same project holding graph-service at 100 % CPU, huge-crm's
    2 599-branch write and big-crm's 946-branch write each waited minutes for their answer, and the
    pass before them — one write, 101 971 merges — was declared dead by the heartbeat window while
    graph-service was still working on it. A pass that is waiting is alive, and says so (the
    pattern the rest of the orchestrator's long RPCs already follow, e.g. ``dispatch_agent``).
    """
    started = monotonic()

    async def _keep_saying() -> None:
        while True:
            await asyncio.sleep(BEAT_WHILE_WAITING_S)
            _beat(f"{where} (waiting {int(monotonic() - started)} s for graph-service)")

    _beat(where)
    keeper = asyncio.create_task(_keep_saying())
    try:
        yield
    finally:
        keeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await keeper


def _announcing(where: str) -> Callable[[str], None]:
    """A progress callback that beats, saying *where* before whatever it is told."""

    def _say(what: str) -> None:
        _beat(f"{where}: {what}")

    return _say


async def _read_trunks(
    repo_dir: Path, refs: list[BranchRef], repo: RepoToSync,
) -> dict[str, set[str]]:
    """Every branch's first-parent chain — what tells a merge from descent. One read a branch,
    each announced: a repository's worth of them in one silence is what ADR-168 took apart."""
    trunks: dict[str, set[str]] = {}
    for position, ref in enumerate(refs):
        _beat(f"{repo.name or '.'}: reading trunks ({position + 1} of {len(refs)})")
        trunks[ref.name] = await first_parent_shas(repo_dir, ref.tip_sha)
    return trunks


def _mirror_verdict(repo: RepoToSync, repo_dir: Path) -> tuple[list[str], str]:
    """What the branch mirror can vouch for, in the shape the graph's sweep write takes (ADR-167).

    ``(unmirrored, "")`` when the clone carries the mirror's record: the forge heads its last pass
    did not fetch are not deletions, whatever the clone shows. ``([], reason)`` when there is no
    record to vouch with — a clone made before this release, or an unreadable record — and then
    no branch of this repository may be called gone. ``([], "")`` for a ``local`` repository:
    its heads ARE the truth, and nothing mirrors it (the same test ``refresh_branch_refs`` uses).

    **What this does NOT do**: say the record is current. It is what the last mirror pass
    measured; a branch deleted upstream since then still sits in the clone and stays active one
    pass longer — the safe direction.
    """
    if not repo.provider or repo.provider == "local":
        return [], ""
    state, reason = read_mirror_state(repo_dir)
    if state is None:
        return [], reason
    return list(state.absent), ""


def _merge_request_verdict(
    repo: RepoToSync, repo_dir: Path,
) -> tuple[MergeRequestState | None, str]:
    """What the merge-request mirror can vouch for (ADR-181), in the shape the sweep write takes.

    ``(state, "")`` when the clone carries the mirror's record; ``(None, reason)`` when a forge
    repository's clone has none — then no merge-request line of it may be called closed. ``(None,
    "")`` for a ``local`` repository: it has no merge requests, and nothing to vouch for.
    """
    if not repo.provider or repo.provider == "local":
        return None, ""
    state, reason = read_merge_request_state(repo_dir)
    return state, "" if state is not None else reason


def _merge_request_specs(
    lines: Sequence[BranchRef],
    state: MergeRequestState | None,
    *,
    branches: set[str],
    default_branch: str,
) -> list[BranchSpec]:
    """The merge requests opened from forks, as branches of the graph (ADR-181).

    **What this does NOT do.** It infers nothing: a line's parent is its merge request's target,
    the forge's own statement, read from the mirror's record — ``parent_inferred=false``. A line
    the record does not know (a record older than the line, or none), or whose target the clone
    does not hold, gets the default branch and says it is a guess; a parent edge to a branch the
    graph cannot match would be dropped by the writer and leave the line with none at all.
    """
    specs: list[BranchSpec] = []
    for ref in lines:
        known = state.lines.get(ref.name) if state is not None else None
        target = known.target_branch if known is not None else ""
        if target and target in branches and target != ref.name:
            parent, inferred = target, False
        else:
            parent, inferred = (default_branch, True) if default_branch in branches else ("", True)
        specs.append(BranchSpec(
            name=ref.name,
            tip_sha=ref.tip_sha,
            tip_committed_at=ref.tip_committed_at,
            status="active",
            parent=parent,
            parent_inferred=inferred,
            is_default=False,
            is_base=False,
            merge_request=ref.merge_request,
        ))
    return specs


async def _readmit_same_line_anchors(
    stub: GraphServiceStub,
    project_id: str,
    repo: RepoToSync,
    repo_dir: Path,
    refs: list[BranchRef],
    result: BranchSyncResult,
    *,
    shallow: bool,
) -> None:
    """Give back the knowledge a branch hid by passing through ``deleted`` on its own line.

    **What this does NOT do.** It never moves an anchor git cannot vouch for: one the graph calls
    unprovable (``pending`` — no commit yet — or ``dangling``), and one whose commit git cannot
    place (a shallow clone, an object this clone never had) stay hidden and are counted in
    ``anchors_undecided``. An anchor whose commit is NOT on the branch's current line stays hidden
    and uncounted: that is a reused name with another history, and hiding it is D7 working as
    designed. Nor does it prevent a false deletion — that is :func:`_mirror_verdict`'s job.

    A branch that comes back gets a new incarnation, and the visibility predicate admits only the
    current one's anchors — so every entry written on it before the gap vanished from every
    reader, its author included (production 2026-09-25: 20 entries of one project, on branches
    that all came back on the same line). Git settles each one: if the anchor's commit is an
    ancestor of the branch's tip, the entry was written on this line of work and belongs to it
    again (ADR-167).

    Runs before the heavy work of the pass, so a pass that later runs out of budget still repairs;
    a failure here costs the repair, never the branch write, and is named in ``errors``.
    """
    where = repo.name or "."
    _beat(f"{where}: looking for knowledge a false deletion hid")
    try:
        listing = await stub.list_stale_anchors(
            ListStaleAnchorsRequest(project_id=project_id, repo_id=repo.repo_id),
        )
    except Exception as exc:  # noqa: BLE001 — the repair must not cost the branch write
        result.errors.append(f"{where}: hidden knowledge anchors could not be listed: {exc}")
        logger.warning(
            "listing stale knowledge anchors failed for repo %s of project %s",
            where, project_id, exc_info=True,
        )
        return

    tips = {ref.name: ref.tip_sha for ref in refs}
    verdicts: dict[tuple[str, str], Ancestry] = {}
    proven: list[AnchorReadmission] = []
    undecided = 0
    other_line = 0
    for anchor in listing.anchors:
        if not anchor.provable:
            undecided += 1
            continue
        # The clone's ref first; the graph's recorded tip when the ref is gone — objects outlive
        # refs until gc, and a missing object answers "unknown", never "not on the line".
        tip = tips.get(anchor.branch) or anchor.branch_tip_sha
        key = (anchor.commit_sha, tip)
        if key not in verdicts:
            # One git question per distinct (commit, tip): the pass says it is alive before each.
            _beat(f"{where}: checking a hidden anchor on {anchor.branch} ({len(verdicts) + 1})")
            verdicts[key] = await commit_ancestry(
                repo_dir, anchor.commit_sha, tip, shallow=shallow,
            )
        verdict = verdicts[key]
        if verdict.verdict == ANCESTOR:
            proven.append(
                AnchorReadmission(
                    entry_fqn=anchor.entry_fqn,
                    branch=anchor.branch,
                    commit_sha=anchor.commit_sha,
                    from_incarnation=anchor.anchor_incarnation,
                    to_incarnation=anchor.branch_incarnation,
                ),
            )
        elif verdict.verdict == ANCESTRY_UNKNOWN:
            undecided += 1
        else:
            other_line += 1

    readmitted = 0
    changed = 0
    if proven:
        try:
            answer = await stub.readmit_anchors(
                ReadmitAnchorsRequest(
                    project_id=project_id, repo_id=repo.repo_id, anchors=proven,
                ),
            )
        except Exception as exc:  # noqa: BLE001 — the repair must not cost the branch write
            result.errors.append(
                f"{where}: {len(proven)} hidden knowledge anchor(s) proven on their line "
                f"were not re-admitted: {exc}",
            )
            logger.warning(
                "re-admitting knowledge anchors failed for repo %s of project %s",
                where, project_id, exc_info=True,
            )
            return
        readmitted = answer.readmitted
        changed = answer.changed_since_listed

    result.anchors_readmitted = (result.anchors_readmitted or 0) + readmitted
    result.anchors_undecided = (result.anchors_undecided or 0) + undecided
    if listing.anchors:
        logger.info(
            "knowledge anchors for %s: %d re-admitted, %d undecided, %d on another line "
            "(a reused name — stays archived), %d changed since listed",
            where, readmitted, undecided, other_line, changed,
        )


async def _stamp_merge_proof(
    specs: list[BranchSpec], refs: list[BranchRef], repo_dir: Path, default_branch: str,
    history: BranchHistory,
) -> None:
    """Each branch's merge verdict rides on its spec (`branch_witness.merge_proof`); empty when the
    default's chain could not be read, so the graph keeps the verdict it has.

    The verdict needs the DEFAULT's first-parent chain only, so a pass that read no trunks — a
    repository where nothing moved — reads that one: one git call a pass. Given only when git
    moves, the verdict would never appear on a quiet repository after the release that brings it,
    and a witness that arrives from a writer's tree between pushes would never settle it.
    """
    trunk = history.trunks.get(default_branch)
    if trunk is None:
        default = next((ref for ref in refs if ref.name == default_branch), None)
        trunk = await first_parent_shas(repo_dir, default.tip_sha) if default else set()
    judged = BranchHistory(trunks={default_branch: trunk}, own_work=history.own_work)
    verdicts = merge_proof(refs, default_branch, judged) or {}
    for spec in specs:
        spec.merge_proof = verdicts.get(spec.name, "")


def _say_index_unavailable(
    repo: RepoToSync, repo_dir: Path, index: ReachabilityIndex, result: BranchSyncResult,
) -> None:
    """A pass inferring parents without the reachability index says so: it suddenly takes the
    per-pair road for every branch, which is otherwise indistinguishable from a repository that
    simply grew."""
    result.errors.append(
        f"{repo.name or '.'}: branch parents were inferred without the reachability "
        f"index, one git question per pair — the answers are the same, the pass is "
        f"slower: {index.unavailable_reason}",
    )
    logger.warning("reachability index unavailable for %s: %s", repo_dir, index.unavailable_reason)


async def _observe_own_work(
    repo_dir: Path, refs: list[BranchRef], specs: list[BranchSpec], default_branch: str,
) -> None:
    """Stamp each branch strictly ahead of the default with the tip that proves it (ADR-061
    amendment 2026-10-28, :mod:`orchestrator_service.branch_witness`).

    One ``for-each-ref --contains`` for the whole repository, however many branches. Positive
    answers only: a truncated history can hide a branch from it, never put one in. The graph keeps
    the last sighting, so a later pass — the one right after a fast-forward, when git can no
    longer tell the merge from descent — still has it.
    """
    default = next((ref for ref in refs if ref.name == default_branch), None)
    if default is None or not default.tip_sha:
        return
    _beat(f"own work: which branches are ahead of {default_branch}")
    ahead = own_work_seen(refs, default_branch, await tips_containing(repo_dir, default.tip_sha))
    seen_at = datetime.now(UTC).isoformat()
    for spec in specs:
        if spec.name in ahead:
            spec.own_work_sha, spec.own_work_seen_at = ahead[spec.name], seen_at



def _answered_at(plan: InferencePlan, name: str, reason: str) -> int:
    if reason or not (name in plan.reuse or name in plan.narrowed or name in plan.full):
        return 0
    return plan.epoch



async def _check_history_is_current(repo_dir: Path, refs: list[BranchRef], index: ReachabilityIndex) -> None:
    if refs and index.boundary_shas != await shallow_boundaries(repo_dir):
        raise RuntimeError("clone depth changed while inferring parents")


async def _write_branches(
    stub: GraphServiceStub,
    project_id: str,
    repo: RepoToSync,
    known_parents: dict[str, str],
    result: BranchSyncResult,
    owner_user_id: str,
    *,
    infer_deadline: float | None = None,
) -> _WrittenRepository | None:
    """Phase one for one repository: infer, repair, and write its branches with every cheap merge.

    Returns what the content phase needs, or ``None`` when nothing was written — an unreadable
    clone, an inference the budget did not finish, or a write graph-service refused. Nothing here
    waits for the content-merge search: that is :func:`_settle_merges`, run after EVERY
    repository of the project has been through this (ADR-168).
    """
    repo_dir, unreadable = repo_tree(Path(settings.clones_dir), project_id, repo.name)
    _beat(f"{repo.name or '.'}: reading branches")
    report = await list_branches(repo_dir)
    # The merge requests opened from forks (ADR-181) are WRITTEN, and asked nothing else: every
    # history pass below — inference, the repair, trunks, the git and content merge passes, the
    # rescue — reads `refs`, the repository's own branches. A line's one commit is a shallow
    # boundary (the mirror fetches it at depth 1), which a history pass would read as a whole
    # tree of new work on every pass; its parent is a fact the forge states; and what became of
    # it is the forge's word too. See `_merge_request_specs`.
    refs = [ref for ref in report.refs if not ref.merge_request]
    lines = [ref for ref in report.refs if ref.merge_request]
    # `repo_tree` answers from the filesystem, `list_branches` from git. Either
    # can be the one that knows, and neither subsumes the other: a tree that
    # exists and holds a `.git` still fails when git refuses to read it.
    unreadable = unreadable or report.unreadable_reason
    if not refs and unreadable:
        # A report we could not PRODUCE must not travel as a report. graph-service
        # would refuse it anyway — and correctly, since an empty list would archive
        # every branch it knows — but its refusal can only describe the silence
        # ("empty branch report … refusing to mark them all deleted"), never the
        # cause, because the cause never left this process.
        #
        # That is exactly what AF-379 cost: 154 hourly passes on each of two
        # projects, six days, every one of them refused, and the reason
        # (`fatal: detected dubious ownership`) reaching nothing but a log line
        # nobody had a reason to open. The doer knows why; the doer says so.
        result.refused.append(
            f"{repo.name or '.'}: could not read the repository — {unreadable}",
        )
        logger.warning(
            "refusing to sweep %s: the repository could not be read (%s)",
            repo_dir, unreadable,
        )
        return None
    # What analysis reads is what the base graph describes. For a Council
    # clone that is the default branch; for a local repository — a symlink to
    # the user's live tree — it is wherever they are standing (ADR-061 B4.5).
    base_branch = await checked_out_branch(repo_dir)
    if base_branch and repo.default_branch and base_branch != repo.default_branch:
        # Said out loud, because everything downstream is measured from here and
        # the situation is invisible otherwise: overlays are diffed against this
        # branch, and a reader on the default branch is served an overlay rather
        # than the base graph. Legitimate for a local project (the user stands
        # where they stand), so it is a warning, not a refusal.
        logger.warning(
            "repo %s is checked out on %s, not its default branch %s — "
            "the base graph describes %s and overlays are measured from it",
            repo.name or ".", base_branch, repo.default_branch, base_branch,
        )
    if not refs:
        # Reached only when git ANSWERED and had nothing to report: a repository
        # with no commits yet, which ADR-046 gives a node on purpose. The
        # unreadable case returned above, so this sentence is now a fact rather
        # than the likelier of two guesses.
        logger.info(
            "no branches read from %s (empty repository — it has no commits yet)",
            repo_dir,
        )

    shallow = await is_shallow_clone(repo_dir)
    if refs:
        # FIRST, before inference and the merge passes: a pass that later runs out of budget
        # still gives back the knowledge a false deletion hid (ADR-167). It needs nothing of this
        # pass but the refs.
        # Every ref, the lines' included: an anchor on a merge request's line finds its tip here.
        await _readmit_same_line_anchors(
            stub, project_id, repo, repo_dir, report.refs, result, shallow=shallow,
        )

    # ONE graph read for every parent question this repository asks, the repair's included.
    # An index that could not be built costs the pass its pruning, not an answer, and it is
    # said in the journal: a pass that suddenly takes the per-pair road for every branch is
    # otherwise indistinguishable from a repository that simply grew.
    index = (
        await build_reachability_index(repo_dir, refs)
        if refs else ReachabilityIndex.unavailable("the repository has no branches")
    )
    await _check_history_is_current(repo_dir, refs, index)
    if refs and not index.available:
        _say_index_unavailable(repo, repo_dir, index, result)

    # What the LAST pass inferred, and under what conditions. An answer whose branch and whose
    # candidates all stood still is the same integer today — the merge-base is the same two
    # commits — so re-deriving it is pure cost. On huge-crm that cost is the whole activity budget,
    # and a pass that runs out leaves NO branch graph rather than a stale one (ADR-106).
    facts = {
        ref.name for ref in refs
        if known_parents.get(f"{repo.repo_id}/{ref.name}", "")
    }
    cache = BranchHistoryCache(stub, project_id, repo.repo_id, _waiting_on)
    recorded, previous = await cache.read()
    known = await _known_branches(stub, project_id, repo.repo_id)
    recipe = inference_recipe(index.reachable_boundaries, shallow=shallow)
    conditions = InferenceConditions(repo.default_branch, shallow, recipe, landed=False)
    plan = plan_for_history(refs, recorded, previous, conditions, facts)
    logger.info(
        "branch inference for %s: %d reused, %d re-ranked, %d inferred in full — %s",
        repo.name or ".", len(plan.reuse), len(plan.narrowed), len(plan.full), plan.reason,
    )

    by_name = {ref.name: ref for ref in refs}
    # Every parent question of this repository's pass, through the ranking the cycle repair uses.
    planned_pass = PlannedPass(
        repo_dir=repo_dir, plan=plan, recorded=recorded, refs=refs,
        default_branch=repo.default_branch, index=index, rank=rank_parent,
        landed_parents=known.inference_parents(), landed_tips=known.active_tips(),
    )

    async def _write(records: list[BranchInferenceRecord]) -> None:
        await cache.write(records, conditions)

    # The candidate set this pass ranks against, before its first answer: every tip no record
    # carries yet, with no answer attached. A pass killed at any point after this leaves the
    # whole set behind, so the branches it never reached do not read as new to the next pass —
    # which would otherwise re-rank everything this pass DID answer against them.
    snapshot = [
        BranchInferenceRecord(
            name=name, branch_tip=by_name[name].tip_sha, tip_since=plan.epoch,
        )
        for name in plan.snapshot
    ]
    for start in range(0, len(snapshot), _INFERENCE_BATCH):
        await _write(snapshot[start:start + _INFERENCE_BATCH])

    # Every answer of the pass, and the ones not yet in the cache. Two lists because they end
    # differently: the tail is written as the pass goes, while the landing batch has to name
    # EVERY branch — it used to carry only the tail since the last intermediate write, and
    # graph-service drops each record the finished batch does not name, so a pass large enough
    # to write in the middle would have landed by deleting most of its own work.
    answered: list[BranchInferenceRecord] = []
    unwritten: list[BranchInferenceRecord] = []
    written_at = monotonic()
    specs: list[BranchSpec] = []
    pending = 0
    winner_moved_ranked = winner_moved_walked = 0
    needs_inference = set(plan.full) | plan.narrowed.keys()
    for ref in refs:
        exact = known_parents.get(f"{repo.repo_id}/{ref.name}", "")
        # The PLAN decides, not a guess about it: a branch it did not plan needs no git at
        # all — the default branch has no parent by construction, and one whose parent is a
        # recorded fact was never inferred. Counting those as pending would report work the
        # pass was never going to do.
        needs_git = ref.name in needs_inference
        if needs_git and infer_deadline is not None and monotonic() >= infer_deadline:
            # The SOFT stop. What has been inferred is already in the cache, batch by batch,
            # so the next pass starts from it and reaches further; what has not is counted and
            # said. Continuing would not finish sooner — it would be killed by the activity's
            # own budget, and a killed activity reports nothing at all.
            pending += 1
            continue
        if needs_git:
            # Before the question, not after: if this one ranking is what outlasts the
            # heartbeat timeout, the details Temporal keeps name the branch it died on.
            _beat(f"{repo.name or '.'}: inferring {ref.name} ({len(specs) + 1} of {len(refs)})")
        guess = ParentGuess(exact, inferred=False) if exact else await planned_pass.answer(ref)
        if ref.name in plan.winner_moved:
            winner_moved_ranked += 1
            winner_moved_walked += guess.walked_in_full
        # Every branch gets a record, including the default and the ones whose parent is a FACT:
        # the refs snapshot of this pass IS the set of records, so a branch missing from it reads
        # as moved to every other branch on the next pass, and the cache saves nothing.
        record = BranchInferenceRecord(
            name=ref.name, branch_tip=ref.tip_sha,
            parent="" if exact else guess.parent, hops=guess.hops,
            # An ANSWER only where the plan asked for one: the default branch and a branch
            # whose parent is a fact carry their tip and nothing a later pass may reuse.
            answered_at=_answered_at(plan, ref.name, guess.reason),
            tip_since=plan.tip_since.get(ref.name, plan.epoch),
        )
        answered.append(record)
        unwritten.append(record)
        if (
            len(unwritten) >= _INFERENCE_BATCH
            or monotonic() - written_at >= _INFERENCE_WRITE_EVERY_S
        ):
            await _write(unwritten)
            unwritten = []
            written_at = monotonic()
        specs.append(
            BranchSpec(
                name=ref.name,
                tip_sha=ref.tip_sha,
                # What the automatic refresh uses to tell a branch somebody is
                # working on from one a mirror has carried untouched for years.
                tip_committed_at=ref.tip_committed_at,
                status="active",
                parent=guess.parent,
                parent_inferred=guess.inferred,
                parent_unknown=guess.reason,
                is_default=ref.name == repo.default_branch,
                is_base=ref.name == base_branch,
            ),
        )

    if winner_moved_ranked:
        # The cost a moved winner put on this pass, said apart from the plan line above: a pass
        # whose re-ranks mostly ended in the full walk is otherwise indistinguishable from a
        # cold one (defect 1ca04eee).
        logger.info(
            "branch inference for %s: %d branch(es) re-ranked a moved winner, %d of them "
            "needed the full walk",
            repo.name or ".", winner_moved_ranked, winner_moved_walked,
        )

    if pending:
        # The GRAPH is not written. The specs of the branches this pass did reach are correct,
        # but the ones it did not have no parent — and `sync_branches` writes what it is given,
        # so the graph would lose real parents and hand those branches the default branch's
        # knowledge instead of their own line's. A repository is written whole or not at all.
        # The CACHE is: the answers since the last write are exactly what the next pass needs.
        await _write(unwritten)
        result.branches_pending += pending
        result.converged = False
        logger.info(
            "branch sweep for %s: the inference budget ran out with %d branch(es) left — "
            "nothing written for this repository this pass; what WAS inferred is cached, so "
            "the next pass starts from it (ADR-107)",
            repo.name or ".", pending,
        )
        return None

    await _check_history_is_current(repo_dir, refs, index)

    # Every answer reaches the cache BEFORE the graph write: a refused or failed write must not
    # cost the next pass these answers. It lands nothing — `landed` is the content phase's to set.
    await _write(unwritten)
    # Every pass, the unchanged ones too: a branch already ahead when this release arrived has no
    # sighting yet, and the next thing to move may be the fast-forward that makes it unobservable.
    await _observe_own_work(repo_dir, refs, specs, repo.default_branch)

    # Branches Council knows but git no longer shows. Read BEFORE the sweep,
    # because the sweep is what marks them deleted.
    # What the mirror can vouch for (ADR-167). A branch it cannot call gone is not vanished: the
    # graph will not mark it deleted, and the rescue below must not judge it either — by a tip the
    # forge may since have moved past. One rule decides both sides (`deletions_to_defer`).
    unmirrored, deletions_deferred = _mirror_verdict(repo, repo_dir)
    # The merge-request mirror answers for its own lines (ADR-181): what it listed and could not
    # fetch is not closed, and without its record no line may be called closed at all.
    merge_requests, merge_requests_unvouched = _merge_request_verdict(repo, repo_dir)
    if merge_requests is not None:
        unmirrored = [*unmirrored, *merge_requests.absent]
    reported = {ref.name for ref in refs}
    waiting = deletions_to_defer(
        (name for name in known.tips if name not in reported),
        unmirrored=unmirrored, deletions_deferred=deletions_deferred,
    )
    rescuable = {name: tip for name, tip in known.tips.items() if name not in waiting}

    # Every pairwise answer above is right in isolation; the assembled MAP can
    # still loop. Two names on one commit — what `git checkout -b` leaves before
    # the first commit — are nought commits from each other and further from the
    # default, so each names the other and neither reaches the default. Repaired
    # here, where the whole map is in hand AND the previous sweep's branch set
    # is known (that is the fact that says which edge is backwards), and never
    # inside the ranking.
    await _repair_parent_chains(
        specs, repo_dir, refs, repo, set(known.tips), index=index,
        recorded_parents=known.cycle_parents({name: ref.tip_sha for name, ref in by_name.items()}, shallow=shallow),
    )
    # After the repair, which works over the branches' own map: nothing is ever cut from a line,
    # so no line can sit on a loop, and handing lines to the repair would only ask git about them.
    specs.extend(_merge_request_specs(
        lines, merge_requests,
        branches={ref.name for ref in refs}, default_branch=repo.default_branch,
    ))

    # Read once, used by both passes that have to tell a merge from descent: a property of the
    # refs, and walking each branch's trunk twice per sweep would pay twice for one answer. Read
    # only when one of them runs — on a quiet repository with nothing vanished, neither does.
    by_ref = {ref.name: ref for ref in refs}
    vanishing = any(tip and name not in by_ref for name, tip in rescuable.items())
    history = BranchHistory(
        trunks=await _read_trunks(repo_dir, refs, repo) if vanishing or not plan.unchanged_repository else {},
        own_work=known.own_work,
    )
    await _stamp_merge_proof(specs, refs, repo_dir, repo.default_branch, history)
    await judge_tip_moves(specs, known.tips, repo_dir, shallow=shallow, beat=_beat)
    # The git-merge pass is a pure function of the refs and the parent map, so on a repository
    # where nothing moved it re-derives edges the graph already holds. Skipped, and SAID: a pass
    # that suddenly stops asking git about merges is otherwise indistinguishable from one that
    # found none. The content pass is skipped on the same condition, in the next phase.
    #
    # Safe only because `landed` is set by the landing batch alone, sent after BOTH writes of
    # the pass and only when every content-merge check was decided, and cleared by every other
    # batch: a pass that ends anywhere before that leaves `landed` false, so the next one runs
    # these passes even when its records say nothing moved — records a killed pass has already
    # rewritten, for merges the graph never received.
    #
    # The FORGE pass and the VANISHED pass are never skipped: the first reads a source outside
    # this repository, and the second answers about branches that are no longer in the refs at
    # all — neither is a function of what the refs currently say.
    if plan.unchanged_repository:
        logger.info(
            "branch sweep for %s: nothing moved, so the git and content merge passes are "
            "skipped — their answers are a function of refs that did not change",
            repo.name or ".",
        )
    memory_path = _patch_id_memory(project_id, repo.repo_id)
    patch_ids = PatchIds.load(memory_path)
    patch_ids_loaded = len(patch_ids)
    from_git = (
        []
        if plan.unchanged_repository
        else await _merges_from_git(repo_dir, refs, repo.default_branch, history)
    )
    # The authoritative write, with every merge that is cheap to find. Content merges are NOT
    # here (ADR-168): finding them is the one search whose cost grows with shared history, and
    # while it sat in front of this write a pass that could not finish it wrote no branch at all.
    #
    # The forge's merges and the vanished branches' rescues travel IN it, whatever their number:
    # MARK_DELETED reads a vanished branch's merge edges to decide "merged" or "deleted" in the
    # same transaction, and a rescue written later would archive the knowledge it exists to keep.
    # Merges read from history follow in chunks — see MERGE_WRITE_CHUNK and GIT_MERGES_CAP.
    anchoring = _dedupe_merges(
        await _merges_from_forge(repo, owner_user_id),
        await _merges_from_vanished(
            repo_dir,
            seen=refs,
            known_tips=rescuable,
            parent_of=known.parents,
            default_branch=repo.default_branch,
            history=history,
            patch_ids=patch_ids,
        ),
    )
    anchored = {(merge.source, merge.target) for merge in anchoring}
    from_history = [
        merge for merge in _dedupe_merges(_within_the_cap(repo, from_git, result))
        if (merge.source, merge.target) not in anchored
    ]
    merges = [*anchoring, *from_history[:MERGE_WRITE_CHUNK]]
    async with _waiting_on(
        f"{repo.name or '.'}: writing {len(specs)} branch(es) and {len(merges)} merge(s)",
    ):
        resp = await stub.sync_branches(
            SyncBranchesRequest(
                project_id=project_id,
                repo_id=repo.repo_id,
                branches=specs,
                merges=merges,
                unmirrored=unmirrored,
                deletions_deferred=deletions_deferred,
                merge_request_lines_unvouched=merge_requests_unvouched,
            ),
        )
    if resp.refused:
        result.refused.append(f"{repo.name or '.'}: {resp.refused}")
        return None

    result.repos_synced += 1
    result.deletions_deferred = (result.deletions_deferred or 0) + resp.deletions_deferred
    result.branches_upserted += resp.branches_upserted
    result.branches_unchanged += resp.branches_unchanged
    result.edges_written += resp.edges_written
    result.marked_deleted += resp.marked_deleted
    result.cycles_after_write += resp.cycles_after_write
    result.parent_edges_cleared += resp.parent_edges_cleared
    result.stale_overlays.extend(
        StaleOverlaySpec(
            repo_id=stale.repo_id,
            branch=stale.branch,
            computed_from=stale.computed_from,
            tip=stale.tip,
            base_computed_from=stale.base_computed_from,
            base_tip=stale.base_tip,
            base_branch=stale.base_branch,
            reason=stale.reason,
        )
        for stale in resp.stale_overlays
    )
    # What the graph held back rather than reported. Counted here so the sweep's
    # own answer can say it: a work list of five with eighty-five unmentioned
    # reads as "five branches lag", which is the silent-cap failure this project
    # has already paid for twice.
    result.overlays_deferred += resp.overlays_deferred
    result.overlays_dormant += resp.overlays_dormant
    result.overlays_inactive += resp.overlays_inactive
    await place_anchor_points(stub, project_id, repo, result, Clone(repo_dir, shallow, _beat))
    later = from_history[MERGE_WRITE_CHUNK:]
    for start in range(0, len(later), MERGE_WRITE_CHUNK):
        async with _waiting_on(
            f"{repo.name or '.'}: writing merges read from history "
            f"({min(start + MERGE_WRITE_CHUNK, len(later))} of {len(later)} after the first "
            f"{MERGE_WRITE_CHUNK})",
        ):
            added = await stub.sync_branches(
                SyncBranchesRequest(
                    project_id=project_id,
                    repo_id=repo.repo_id,
                    merges=later[start:start + MERGE_WRITE_CHUNK],
                    additive=True,
                ),
            )
        if added.refused:
            # The branches are in the graph and some of its merges are not. Left out of phase
            # two, the repository does not land, so the next pass writes them again instead of
            # taking the fast path past them. A chunk that RAISES reaches the same place through
            # the caller's per-repository isolation.
            result.refused.append(f"{repo.name or '.'}: {added.refused}")
            return None
        result.edges_written += added.edges_written
    return _WrittenRepository(
        repo=repo,
        repo_dir=repo_dir,
        refs=refs,
        parent_of={spec.name: spec.parent for spec in specs},
        written_pairs={(merge.source, merge.target) for merge in [*anchoring, *from_history]},
        records=answered, shallow=shallow, inference_recipe=recipe,
        unchanged=plan.unchanged_repository,
        patch_ids=patch_ids, patch_ids_loaded=patch_ids_loaded,
    )


async def _settle_merges(
    stub: GraphServiceStub,
    project_id: str,
    written: _WrittenRepository,
    result: BranchSyncResult,
    *,
    merge_deadline: float | None = None,
) -> None:
    """Phase two for one repository: content merges added to what phase one wrote, then the landing.

    The landing — the finished batch that sets ``landed`` — is sent only when every content-merge
    check was decided. ``landed`` is what lets the next pass skip the merge passes when nothing
    moved, so a pass that left a check undecided must not claim it: the next one would skip
    exactly the question this one could not answer. What it did decide is written either way, as
    an ADDITIVE write of edges only — the branches are already in the graph.
    """
    repo = written.repo

    def _out_of_time() -> bool:
        return merge_deadline is not None and monotonic() >= merge_deadline

    found = (
        ContentMergePass()
        if written.unchanged
        else await _merges_from_content(
            written.repo_dir, written.refs, repo.default_branch, written.parent_of,
            patch_ids=written.patch_ids, should_stop=_out_of_time,
        )
    )
    if len(written.patch_ids) > written.patch_ids_loaded:
        # Whatever the phase decided or not, what it diffed is a fact about commits: the next
        # pass reads it instead of diffing again, which is what lets a phase too long for one
        # pass converge over several.
        written.patch_ids.save(_patch_id_memory(project_id, repo.repo_id))
    fresh = [
        merge for merge in found.merges
        if (merge.source, merge.target) not in written.written_pairs
    ]
    if fresh:
        async with _waiting_on(f"{repo.name or '.'}: writing {len(fresh)} content merge(s)"):
            resp = await stub.sync_branches(
                SyncBranchesRequest(
                    project_id=project_id,
                    repo_id=repo.repo_id,
                    merges=fresh,
                    additive=True,
                ),
            )
        if resp.refused:
            result.refused.append(f"{repo.name or '.'}: {resp.refused}")
            result.converged = False
            return
        result.edges_written += resp.edges_written
    result.content_merges_unchecked = (
        (result.content_merges_unchecked or 0) + len(found.unchecked)
    )
    if found.unchecked:
        result.converged = False
        logger.info(
            "branch sweep for %s: %d content-merge check(s) left for the next pass (%s%s) — the "
            "branches are written, the pass is not marked landed, and what was diffed is kept "
            "(ADR-168)",
            repo.name or ".", len(found.unchecked),
            ", ".join(f"{source} -> {target}" for source, target in found.unchecked[:5]),
            ", ..." if len(found.unchecked) > 5 else "",  # noqa: PLR2004 — the five named above
        )
        return
    # The pass LANDED: the graph holds its branches and every merge the passes could find. Only
    # now is it true that "the answers in the cache describe the graph", which is what the fast
    # path rests on.
    await BranchHistoryCache(stub, project_id, repo.repo_id, _waiting_on).write(
        written.records,
        InferenceConditions(repo.default_branch, written.shallow, written.inference_recipe, landed=True),
    )


@dataclass(frozen=True)
class _GitMergeFacts:
    """What :func:`_git_merge` judges every pair by — read once per pass, not per pair."""

    default_branch: str
    tip_of: Mapping[str, str]
    already_shipped: set[str]
    own_work: Mapping[str, frozenset[str]]


def _git_merge(source: str, target: str, trunk: set[str], facts: _GitMergeFacts) -> MergeSpec | None:
    """The merge, if any, that *source* reachable from *target* stands for (see ``_merges_from_git``)."""
    if source == target:
        return None
    # Descent, not a merge: a commit this target GREW OUT OF sits on its first-parent chain, while a
    # merge hangs its source off a second parent. Asked of the commit graph rather than of a name,
    # because the name only ever described one shape of descent — a branch pushed before its first
    # commit is not the default and is an ancestor of everything (D12). A fast-forward leaves the
    # same shape, and only the branch's own work, seen ahead of the default, tells it apart.
    if facts.tip_of.get(source, "") in trunk:
        if fast_forward_into_default(source, target, facts.default_branch, trunk, facts.own_work):
            return MergeSpec(source=source, target=target, kind=MERGE_KIND_FAST_FORWARD)
        return None
    # Already shipped: the target inherited this from the default rather than merging it. The
    # default itself is exempt — that is where the real merge landed (D15).
    if target != facts.default_branch and source in facts.already_shipped:
        return None
    # The name guard stays as a floor: a shallow clone truncates the chain above, and the commonest
    # bogus edge must still be refused.
    if facts.default_branch and source == facts.default_branch != target:
        return None
    return MergeSpec(source=source, target=target, kind=MERGE_KIND_MERGE)


async def _merges_from_git(
    repo_dir: Path,
    refs: list[BranchRef],
    default_branch: str = "",
    history: BranchHistory | None = None,
) -> list[MergeSpec]:
    """Ordinary merges, read straight out of history (B1.3.a).

    Every branch is a possible target: a stack of task branches merges into its
    parent long before anything reaches the default branch, and recording only
    merges into the default would leave the middle of the stack disconnected.

    Squash and rebase merges are NOT here and cannot be — they produce new
    commits, so the source's own commits never become ancestors and reachability
    cannot see them. Those come from the forge (B1.3) and, when there was no
    merge request at all, from content comparison (B3.2).

    Merge-request state is likewise not here: this pass sees that a merge
    happened, not which MR carried it, so ``merge_commit_sha`` stays empty. For a
    plain merge that is informational anyway — the commits are already ancestors.

    A branch's own ANCESTOR is dropped. ``main`` is reachable from every branch
    cut off it, so git reports "main is merged into feat/x" for all of them — and
    by reachability alone that cannot be told apart from a fast-forward merge.
    Keeping those edges would add one per branch (45 on the first real sweep) and
    state, on a screen a human reads to check Council against the repository,
    that main was merged into a feature branch. The relation they describe is
    already carried, in the right direction, by ``BRANCHED_FROM``.

    **The filter rests on facts, never on the inferred parent chain.** An earlier
    version walked the inferred parents — it took them as a PARAMETER, which is
    why this function no longer accepts one — and it failed in both directions on
    the first live run (2026-08-02, project ``git_test``): parents are INFERRED,
    and the inference flips exactly when branches merge into one another. After
    ``alice`` was merged into ``bob``, alice's inferred parent became bob and
    bob's became alice, so the guard passed ``master -> alice`` (inventing a
    merge that never happened) while suppressing ``alice -> bob`` (the merge that
    did). A guard against a fact must rest on a fact.

    Two filters, because descent arrives by two routes. Along the TRUNK: a
    commit the target grew out of sits on its first-parent chain (D12). Off the
    trunk: work merged into the DEFAULT earlier reaches every branch cut from it
    afterwards through the merge commit's second parent, which no trunk test can
    see — so a source already contained in the default is not a merge into
    anything but the default itself (D15).

    Descent between two NON-default branches can still be recorded as a merge
    when the ancestor never reached the default — nothing here tells that from a
    real merge. Accepted deliberately: the consequence is cosmetic, because a
    reader of ``feat/a`` sees ``feat/base``'s knowledge either way, so visibility
    is identical. The alternative — inferring it — is what demonstrably
    destroyed real merges.

    A FAST-FORWARD into the default leaves the source's tip on the default's trunk, the shape of
    descent. It is recorded (``fast-forward``) when ``history`` holds a commit the source was seen
    carrying ahead of the default and that commit is on the trunk now — a positive fact recorded
    before the merge, because after it git cannot tell the two apart (ADR-061 amendment
    2026-10-28, :mod:`orchestrator_service.branch_witness`).
    """
    names = [r.name for r in refs]
    history = history or BranchHistory()
    # Work that is already in the default reaches every branch cut from it by
    # descent — through the merge commit's SECOND parent, so the trunk test
    # below cannot see it and called each inheritance a fresh merge (D15). Asked
    # once, not per pair.
    default_ref = next((r for r in refs if r.name == default_branch), None)
    already_shipped = set(
        await contained_in(
            repo_dir,
            target=default_ref,
            candidates=[r for r in refs if r.name != default_branch],
            # One ancestry question per branch: announced each, or this is a silence as long
            # as the repository (ADR-168).
            on_progress=_announcing(f"git merges: already in {default_branch}"),
        )
        if default_ref
        else [],
    )
    facts = _GitMergeFacts(
        default_branch=default_branch, tip_of={r.name: r.tip_sha for r in refs},
        already_shipped=already_shipped, own_work=history.own_work,
    )
    merges: list[MergeSpec] = []
    for done, target in enumerate(refs):
        # The merge passes are the longest stretch of a cold pass — a `git cherry` per
        # candidate per target — so every target is announced: the silence between beats is
        # then one target's check, and the beat itself costs nothing (see SWEEP_HEARTBEAT).
        _beat(f"git merges: {done + 1} of {len(refs)} branches ({target.name})")
        trunk = history.trunks.get(target.name) or await first_parent_shas(
            repo_dir, target.tip_sha,
        )
        merges.extend(
            merge
            for source in await merged_into(repo_dir, target=target, candidates=names)
            if (merge := _git_merge(source, target.name, trunk, facts)) is not None
        )
    return merges


async def _merges_from_forge(
    repo: RepoToSync, owner_user_id: str,
) -> list[MergeSpec]:
    """Merges the forge knows about, WHOEVER opened the request (ADR-061 §6).

    This is the only source that sees a squash or rebase merge: those replace the
    source's commits with new ones, so git reachability cannot find them and
    ``merged_into`` correctly reports nothing. ``merge_commit_sha`` from here is
    what a dangling knowledge anchor is later moved onto (ADR-061 §8).

    A repository with no forge identity — the ``local`` provider — has no merge
    requests at all. Returning nothing for it is not a degradation: git history
    is the whole truth there.

    Never raises. The forge is a remote dependency and this pass is additive:
    losing it costs the squash-merge edges until the next sweep, while letting it
    fail the activity would also cost the git-side edges, which are right there
    and free.
    """
    if not repo.provider or not repo.provider_repo_id or not owner_user_id:
        return []

    stub, channel = create_stub(
        ForgeServiceStub, settings.forge_service_host,
        timeout=deadline_for_budget(SWEEP_BUDGET_S),
    )
    try:
        resp = await stub.list_merged_m_rs(
            ListMergedMRsRequest(
                user_id=owner_user_id,
                provider=repo.provider,
                provider_repo_id=repo.provider_repo_id,
            ),
        )
    except Exception:  # noqa: BLE001 — additive pass, see docstring
        logger.warning(
            "forge merge listing failed for %s/%s — git-side merges still apply",
            repo.provider, repo.provider_repo_id, exc_info=True,
        )
        return []
    finally:
        await close_channel_safely(channel)

    # By the LINE the merge request was reviewed on (ADR-181): a merge request from a fork names a
    # branch of ANOTHER repository as its source, and recorded by that name, #52892 — opened from
    # a fork's `main` — marked the target's own `main` as merged into its target.
    merges: list[MergeSpec] = []
    for mr in resp.mrs:
        source = listed_line(
            line=mr.line, source_branch=mr.source_branch, source_is_fork=mr.source_is_fork,
        )
        if source and mr.target_branch:
            merges.append(MergeSpec(
                source=source,
                target=mr.target_branch,
                merge_commit_sha=mr.merge_commit_sha,
                kind="squash" if mr.squash else "merge",
            ))
    return merges


@dataclass
class ContentMergePass:
    """What the content-merge pass found, and what it could not decide (ADR-168).

    ``unchecked`` is never folded into "not merged" — see ``git_branches.ContentMerges``, whose
    per-target answers this collects. The sweep lands a repository only when it is empty.
    """

    merges: list[MergeSpec] = field(default_factory=list)
    #: ``(source, target)`` checks left undecided: the phase ran out of time, or git could not
    #: diff a commit inside its allowance.
    unchecked: list[tuple[str, str]] = field(default_factory=list)


async def _merges_from_content(
    repo_dir: Path,
    refs: list[BranchRef],
    default_branch: str,
    parent_of: dict[str, str] | None = None,
    *,
    patch_ids: PatchIds | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> ContentMergePass:
    """Squashes and rebases done locally, with no merge request (ADR-061 §8).

    The third and last source, and the only one that sees a merge Council was
    never told about and git cannot prove by ancestry: a human squashes a branch
    into the default on their machine and pushes the result.

    Two kinds of target are asked about, and no others:

    * the DEFAULT branch — where a finished branch is squashed;
    * each branch's own PARENT — where a level of a STACK is squashed.

    The second was missing until 2026-08-02 and cost knowledge, not tidiness.
    Reproduced live on ``git_test``: ``feat/leaf`` was squash-merged into
    ``feat/mid`` and deleted, the ordinary "Squash commits" flow. Reachability
    could not see it (a squash replaces the commits), the forge knew nothing (no
    merge request), and this pass never asked about ``feat/mid`` because it is
    not the default. So the sweep marked leaf DELETED rather than merged, §12
    archived its knowledge, and the reader of ``feat/mid`` lost a decision about
    code they now own.

    Asking every branch about every other is still refused: content comparison
    costs a ``git cherry`` per pair, so all-against-all would be quadratic. One
    call per branch against its own parent is linear — the same order this pass
    already had.

    The merge commit recorded is the target's tip: the exact commit that carries
    the squashed work is not identifiable (that is why this pass exists at all),
    and the tip is the honest handle available. ``kind`` is ``squash`` because
    that is what the evidence supports — equivalent content, different commits.

    **Linear in targets, not in cost** — and that difference is ADR-168. The default branch is
    asked about EVERY branch, and each check once re-diffed history the branches share: 240 566
    commit diffs a pass on big-crm for 2 982 distinct commits, one target's check longer
    than the heartbeat window. Each commit is now diffed once, into ``patch_ids`` — the sweep's
    memory, kept between passes — and every candidate and every chunk of diffs is announced.
    ``should_stop`` ends the pass early; what it did not reach comes back ``unchecked``.
    """
    by_name = {r.name: r for r in refs}
    # target name -> the branches to test against it.
    targets: dict[str, list[BranchRef]] = {}
    if default_branch and default_branch in by_name:
        targets[default_branch] = list(refs)
    for child, parent in (parent_of or {}).items():
        if not parent or parent == child or parent not in by_name:
            continue
        source = by_name.get(child)
        if source is None:
            continue
        targets.setdefault(parent, []).append(source)

    memory = patch_ids if patch_ids is not None else PatchIds()
    found = ContentMergePass()
    for done, (target_name, candidates) in enumerate(targets.items()):
        where = f"content merges: {done + 1} of {len(targets)} targets ({target_name})"
        _beat(where)
        target = by_name[target_name]
        verdict = await content_merged_into(
            repo_dir, target=target, candidates=candidates, patch_ids=memory,
            on_progress=_announcing(where), should_stop=should_stop,
        )
        found.unchecked.extend((source, target_name) for source in verdict.unchecked)
        for source in verdict.merged:
            if source == target_name:
                continue
            found.merges.append(
                MergeSpec(
                    source=source,
                    target=target_name,
                    merge_commit_sha=target.tip_sha,
                    kind=MERGE_KIND_SQUASH,
                ),
            )
    return found


def _ancestry_merges(
    branch: BranchRef,
    seen: list[BranchRef],
    holders: set[str],
    default_branch: str,
    history: BranchHistory,
) -> list[MergeSpec]:
    """The live branches that took a vanished *branch* by ancestry — *holders* are the live tips
    whose history holds its recorded tip (see ``_merges_from_vanished``)."""
    # Work already in the default reaches every branch cut from it by inheritance, through the
    # merge commit's SECOND parent — off-trunk, so the guard below cannot see it. Same rule as the
    # reachability pass (D15), needed here too because a branch merged and deleted in ONE action is
    # resolved by THIS pass and has no ``merged`` mark yet.
    default_tip = next((t.tip_sha for t in seen if t.name == default_branch), None)
    shipped = default_tip is not None and default_tip in holders
    merges: list[MergeSpec] = []
    for target in seen:
        if target.name == branch.name or (shipped and target.name != default_branch):
            continue
        # A live branch standing on the vanished one's EXACT tip is the same work under another
        # name — which is all a rename is, neither forge having one (D14). The topology guard below
        # cannot be consulted here: a commit is trivially on its own chain, so it would call every
        # rename descent and archive the branch's knowledge. The default branch is excluded, and
        # that exclusion is D12's lesson: its tip coincides with every branch pushed before its
        # first commit, and §12 archives those on purpose.
        renamed = target.tip_sha and target.tip_sha == branch.tip_sha and target.name != default_branch
        trunk = history.trunks.get(target.name, set())
        if renamed or (branch.tip_sha not in trunk and target.tip_sha in holders):
            kind = MERGE_KIND_MERGE
        # The target grew out of this commit; it did not receive it. Same rule as the reachability
        # pass, and without it this one would re-open D12 from the other side — unless the branch
        # was seen carrying work of its own ahead of the default: then it was fast-forwarded in.
        elif branch.tip_sha in trunk and fast_forward_into_default(
            branch.name, target.name, default_branch, trunk, history.own_work,
        ):
            kind = MERGE_KIND_FAST_FORWARD
        else:
            continue
        merges.append(MergeSpec(
            source=branch.name, target=target.name, merge_commit_sha=target.tip_sha, kind=kind,
        ))
    return merges


async def _merges_from_vanished(
    repo_dir: Path,
    *,
    seen: list[BranchRef],
    known_tips: dict[str, str],
    parent_of: dict[str, str],
    default_branch: str,
    history: BranchHistory | None = None,
    patch_ids: PatchIds | None = None,
) -> list[MergeSpec]:
    """Merges of branches git can no longer show, by their RECORDED tip.

    The other passes can only speak about branches still present in the clone.
    That leaves the commonest shape of all uncovered: GitLab's "Squash and merge"
    plus "Delete source branch" is ONE action, so by the next sweep the branch is
    gone — no ancestry (a squash replaced the commits), no merge request in some
    flows, and nothing left to compare content against. The sweep then finds no
    ``MERGED_INTO`` edge and §12 archives the branch's knowledge although the work
    is sitting in the target (reproduced live 2026-08-02 on ``git_test``).

    The information was never missing: Council recorded the branch's tip on its
    own ``:Branch`` node. Git still answers for a commit whose ref is gone —
    ``--prune`` removes refs, not objects, and the object survives until
    ``git gc``.

    Asymmetric by construction: if the object HAS been collected, ``git cherry``
    fails, the branch yields nothing and is archived exactly as before. This pass
    can rescue a merge, never invent one.

    The two questions get different reach, because they cost differently.
    ANCESTRY is asked of every live branch — a branch merged into a SIBLING is
    otherwise archived with its knowledge, and nothing else would ever notice
    (D13) — and costs ONE ``for-each-ref --contains`` per vanished branch
    (:func:`tips_containing`). It used to be one ``merge-base --is-ancestor`` per
    PAIR: 12.5 s a vanished branch on the stand's 939-ref mirror of big-crm,
    and since ADR-168 this pass stands in front of the branch write, so its cost
    is the write's latency. CONTENT computes patch-ids over history, so it stays
    on the vanished branch's recorded parent and the default, which is where
    squashes land — with the pass's patch-id memory, shared with the content phase.

    Ancestry carries the D12 topology guard with it: a branch cut FROM the
    vanished one also has its tip as an ancestor, and calling that a merge would
    publish a deleted branch's knowledge to work that merely descends from it.
    The guard yields, for the default only, to the branch's own work seen ahead of
    it (``history.own_work``): fast-forwarded and deleted in one action is the
    commonest end of a branch merged without a merge request.

    **The rescue can take one sweep longer than the deletion.** Observed live: a
    branch squashed and deleted in a single action was archived by the sweep that
    noticed it gone, and re-marked ``merged`` by the next one. That is why
    ``_known_branches`` deliberately keeps ``deleted`` branches in the known set —
    without it the first sweep's verdict would be final. The window is real but
    self-closing: the knowledge is archived until the following sweep, never
    permanently.
    """
    by_name = {r.name: r for r in seen}
    vanished = [
        BranchRef(name=name, tip_sha=tip)
        for name, tip in known_tips.items()
        if name not in by_name and tip
    ]
    if not vanished:
        return []

    memory = patch_ids if patch_ids is not None else PatchIds()
    merges: list[MergeSpec] = []
    for position, branch in enumerate(vanished):
        where = f"vanished branches: {position + 1} of {len(vanished)} ({branch.name})"
        _beat(where)
        # Ancestry is asked of EVERY live branch, all at once: which of them hold the
        # vanished tip. It answers exactly, so the economy that shapes the content
        # question below buys nothing here — while paying for it lost a merge into a
        # SIBLING outright (D13). A git that cannot answer reads as "none", the
        # direction that can miss a merge and never invent one.
        holders = await tips_containing(repo_dir, branch.tip_sha) or set()
        found = _ancestry_merges(branch, seen, holders, default_branch, history or BranchHistory())
        if found:
            merges.extend(found)
            continue

        # Content equivalence — the squash case. ``git cherry`` computes
        # patch-ids over history, so this one stays narrow: the branch's
        # recorded parent and the default, which is where people squash.
        targets: list[str] = []
        parent = parent_of.get(branch.name, "")
        if parent and parent in by_name:
            targets.append(parent)
        if default_branch and default_branch in by_name:
            targets.append(default_branch)
        for target_name in dict.fromkeys(targets):
            target = by_name[target_name]
            against = f"{where} against {target_name}"
            _beat(against)
            # Patch-ids first: they identify the branch's own commits, so when
            # they answer, they answer about this branch specifically. Tree
            # containment is the wider net that catches what a squash of SEVERAL
            # commits leaves behind — which is most branches (D16).
            by_patch = await content_merged_into(
                repo_dir, target=target, candidates=[branch], patch_ids=memory,
                on_progress=_announcing(against),
            )
            _beat(f"{against}: tree containment")
            if branch.name in by_patch.merged or branch.name in await content_contained_in(
                repo_dir, target=target, candidates=[branch],
            ):
                merges.append(
                    MergeSpec(
                        source=branch.name,
                        target=target_name,
                        merge_commit_sha=target.tip_sha,
                        kind=MERGE_KIND_SQUASH,
                    ),
                )
                break
    return merges


def _within_the_cap(
    repo: RepoToSync, merges: list[MergeSpec], result: BranchSyncResult,
) -> list[MergeSpec]:
    """The merges read from history this pass may write — all of them, up to GIT_MERGES_CAP.

    Past the cap, only those INTO THE DEFAULT branch: at most one per branch, and the ones D15
    judges, so what stays written is the part of the set that means what it says. The rest is
    withheld and SAID — in the pass's errors, which reach the journal and the Review page —
    because a silent cap is how a repository comes to look fully merged-up when it is not.
    """
    if len(merges) <= GIT_MERGES_CAP:
        return merges
    kept = [merge for merge in merges if merge.target == repo.default_branch]
    sentence = (
        f"{repo.name or '.'}: {len(merges) - len(kept)} of {len(merges)} merges read from "
        f"history were not written, only the {len(kept)} into {repo.default_branch}: past "
        f"{GIT_MERGES_CAP} pairs most of them were carried along inside other merges — a line "
        "merged into a branch brings with it every branch that line ever took — rather than "
        "merged themselves (ADR-168)"
    )
    logger.warning("branch sweep: %s", sentence)
    result.errors.append(sentence)
    return kept


def _dedupe_merges(*passes: list[MergeSpec]) -> list[MergeSpec]:
    """One edge per (source, target), earlier passes winning.

    An ordinary merge performed through a merge request shows up in more than one
    pass. Recording it twice is harmless — the edge writer merges — but the
    passes disagree about what they know, and the order encodes that: the forge
    knows the real merge commit, git history knows only that it happened, and
    content comparison knows only that the work is there somehow. Keeping the
    best-informed version is what makes later re-anchoring possible.
    """
    seen: set[tuple[str, str]] = set()
    out: list[MergeSpec] = []
    for spec in [s for group in passes for s in group]:
        key = (spec.source, spec.target)
        if key in seen:
            continue
        seen.add(key)
        out.append(spec)
    return out


async def _known_parents_from_tasks(
    project_id: str, repos: list[RepoToSync],
) -> dict[str, str]:
    """Exact parents recorded by workspace tasks (ADR-061 §7).

    A task created with "create a new branch" was told which branch to cut from,
    and that answer is stored per repository in ``Task.repo_state``
    (``{repo_name: {base_commit, base_branch}}``, ADR-046). It is the one place
    in the system where the parent is a FACT rather than a merge-base guess, so
    it must beat the inference — throwing it away would leave the graph guessing
    about the branches it has the most certain information for.

    Never raises: a state-service blip costs precision (parents fall back to
    inference and are flagged) but must not cost the sweep.
    """
    by_name = {r.name: r.repo_id for r in repos if r.repo_id}
    if not by_name:
        return {}

    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(SWEEP_BUDGET_S),
    )
    try:
        # A system sweep has no tenant of its own, so it states the WIDE lens
        # explicitly (ADR-065). Leaving ``scope`` unset would be refused, and
        # expressing "every company" by omission is what made a lost tenant
        # indistinguishable from a deliberate cross-tenant pass in the first
        # place. The listing is already narrowed to this project's own tasks.
        resp = await stub.list_tasks(
            ListTasksRequest(project_id=project_id, scope=scope_every_company()),
        )
        tasks = list(resp.tasks)
    except Exception:  # noqa: BLE001 — precision, not correctness
        logger.warning(
            "could not read tasks for %s — parents fall back to inference",
            project_id, exc_info=True,
        )
        return {}
    finally:
        await close_channel_safely(channel)

    # Oldest first, so a later task on the same branch overwrites an earlier
    # one: a branch re-created from a different base is the newest truth, and a
    # stable rule beats whichever row the database happened to return first.
    tasks.sort(key=lambda t: getattr(t, "created_at", 0) or 0)

    parents: dict[str, str] = {}
    for task in tasks:
        if not task.branch:
            continue
        try:
            repo_state = json.loads(task.repo_state_json or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(repo_state, dict):
            continue
        for repo_name, state in repo_state.items():
            repo_id = by_name.get(str(repo_name))
            if not repo_id or not isinstance(state, dict):
                continue
            base = str(state.get("base_branch") or "")
            # Equal to the task's own branch means the task worked ON that
            # branch rather than cutting a new one from it — there is no
            # parent-child relation to record.
            if base and base != task.branch:
                parents[f"{repo_id}/{task.branch}"] = base
    return parents


@activity.defn
async def register_task_branch(
    project_id: str,
    repo_id: str,
    branch: str,
    base_branch: str,
) -> bool:
    """Put a workspace task's branch into the graph the moment it is created.

    The repository sweep cannot do this. A task's branch is created inside the VM
    stand; Council's own clone does not have it and will not until someone
    pushes, so waiting for the next sweep would leave the branch — and every
    entry an agent writes on it — unaddressable for as long as the work lasts.

    What IS known here is better than what the sweep could infer anyway: the task
    was told which branch to cut from, so the parent is a fact
    (``parent_inferred=false``) rather than a merge-base guess (ADR-061 §7).

    ``tip_sha`` is left empty on purpose. The branch has no commits yet, and
    inventing one — the base's tip, say — would claim the branch already contains
    code it does not.

    Additive: this caller speaks for one branch and must not be read as a
    statement about the repository's whole branch set.

    Returns whether the write happened. Never raises: a task must not fail to
    start because the graph was briefly unreachable.
    """
    if not repo_id or not branch or branch == base_branch:
        return False

    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        await stub.sync_branches(
            SyncBranchesRequest(
                project_id=project_id,
                repo_id=repo_id,
                branches=[
                    BranchSpec(
                        name=branch,
                        tip_sha="",
                        status="active",
                        parent=base_branch,
                        parent_inferred=False,
                    ),
                ],
                merges=[],
                additive=True,
            ),
        )
    except Exception:  # noqa: BLE001 — see docstring
        logger.warning(
            "could not register branch %s of task repo %s", branch, repo_id,
            exc_info=True,
        )
        return False
    else:
        return True
    finally:
        await close_channel_safely(channel)


@dataclass
class OverlayPlan:
    """What one branch's overlay recompute must do."""

    repo_id: str
    branch: str
    #: What the branch differs from its BASE by — the overlay's whole content,
    #: and what the prune must preserve.
    keep: list[str] = field(default_factory=list)
    #: What changed since the watermark — only the scope to re-analyse.
    rescan: list[str] = field(default_factory=list)
    #: The commit this plan was built from. The export uses THIS rather than
    #: re-reading the ref, so the tree that gets analysed and the commit that
    #: gets stamped are the same one. Re-reading would let a push landing
    #: between plan and export stamp a commit whose changes were never scanned.
    tip: str = ""
    #: The BASE this plan measured against, and its commit. Stamped with the
    #: overlay so the next sweep can see a base that MOVED — without it the
    #: planner read the base tip live and wrote it nowhere, and an overlay whose
    #: base had moved looked current forever (AF-66, the defect ADR-064 named as
    #: open).
    base_branch: str = ""
    base_tip: str = ""
    #: Where ``keep`` and ``rescan`` really are: a plan crosses Temporal, and a branch's
    #: difference does not fit there (``BranchOverlayInput.paths_file``). The two lists above are
    #: empty in every plan written since; a plan recorded before still carries them inline.
    paths_file: str = ""


@dataclass
class OverlaySkip:
    """A stale overlay the planner could not plan, and WHY.

    The reason is prose for a person reading the journal, not a code: every one of these is a
    fact about this project's git or graph, and a reader who has to look up an enum learns
    nothing the sentence would not have told them.
    """

    repo_id: str
    branch: str
    reason: str


@dataclass
class OverlayPlanning:
    """What one pass can rebuild, and what it declined — never one without the other.

    The sweep reports `N of M`. With plans alone, M is the ORDERED set, which contains
    branches that can never be rebuilt (the base branch is the permanent case: its difference
    from itself is empty, and it cannot leave the stale set by being rebuilt). That reads as a
    rebuild failing every hour for ever.
    """

    plans: list[OverlayPlan] = field(default_factory=list)
    skipped: list[OverlaySkip] = field(default_factory=list)


@activity.defn
async def plan_overlay_recompute(
    project_id: str,
    repos: list[RepoToSync],
    stale: list[StaleOverlaySpec],
) -> list[OverlayPlan]:
    """Work out, per stale branch, what to re-analyse and what to keep.

    **Two different diffs, and conflating them corrupts the overlay** (see
    ``ai_council_shared.git_branches.changes.changed_paths``):

    * ``keep`` — the branch against its BASE. The overlay's whole content.
    * ``rescan`` — the branch against its own watermark. Only the new work.

    Using ``rescan`` as the keep-set would delete everything the branch changed
    before this push: the overlay would shrink to the last commit and silently
    forget the rest of the branch's work.

    A branch with no watermark was never analysed, so ``rescan`` is the whole
    difference — a first pass is a full one, and pretending otherwise would
    build an overlay of one commit and call it the branch.

    A branch that IS the base branch is skipped: its difference from itself is
    empty, and the base graph already describes it.
    """
    return (await plan_overlay_recompute_v2(project_id, repos, stale)).plans


@activity.defn
async def plan_overlay_recompute_v2(
    project_id: str,
    repos: list[RepoToSync],
    stale: list[StaleOverlaySpec],
) -> OverlayPlanning:
    """:func:`plan_overlay_recompute`, plus the orders it DECLINED and why (ADR-107).

    A separate activity rather than a wider return type on the old one, and the reason is
    replay: Temporal decodes a recorded activity RESULT against the annotation of the function
    that produced it. Widening `list[OverlayPlan]` to a dataclass would make every in-flight
    history whose planner had already answered fail to decode — and a workflow that cannot
    decode a result does not fail, it retries its task about once a minute for ever.

    The old name stays, registered and delegating here, for exactly those histories.
    """
    by_id = {r.repo_id: r for r in repos if r.repo_id}
    out = OverlayPlanning()

    for entry in stale:
        repo = by_id.get(entry.repo_id)
        if repo is None or not entry.branch:
            # The graph holds a stale row for something this sweep was not given. Usually a
            # repository removed from the project between the sweep and the plan; always a
            # rebuild that cannot happen, and until ADR-107 a silent one.
            out.skipped.append(OverlaySkip(
                repo_id=entry.repo_id, branch=entry.branch,
                reason=(
                    "no such repository in this sweep — it was removed from the project, or "
                    "the stale row outlived it"
                    if entry.branch else "the stale row carries no branch name"
                ),
            ))
            continue
        repo_dir, _ = repo_tree(Path(settings.clones_dir), project_id, repo.name)
        refs = {r.name: r for r in (await list_branches(repo_dir)).refs}
        head = refs.get(entry.branch)
        # Measured against what the BASE GRAPH describes — whatever is checked
        # out — not against the repository's default branch (ADR-061 B4.5). The
        # two differ for a local project, where the repository is a symlink to
        # the user's own tree; diffing against the default there would give the
        # checked-out branch an overlay of its difference from a base it already
        # IS, and leave the real default with no overlay at all.
        base_name = await checked_out_branch(repo_dir) or repo.default_branch
        base = refs.get(base_name)
        if head is None or base is None:
            missing = entry.branch if head is None else base_name
            out.skipped.append(OverlaySkip(
                repo_id=entry.repo_id, branch=entry.branch,
                reason=(
                    f"no git ref for {missing!r} any more — deleted between the sweep reading "
                    "the graph and the planner reading git"
                ),
            ))
            continue
        if head.name == base.name:
            out.skipped.append(OverlaySkip(
                repo_id=entry.repo_id, branch=entry.branch,
                reason=(
                    "it IS the base branch: its difference from itself is empty and the base "
                    "graph already describes it — a permanent skip, not a failed rebuild"
                ),
            ))
            continue

        out.plans.append(await _plan_one(project_id, repo, entry, head, base))

    if out.skipped:
        logger.info(
            "overlay planning for %s: %d of %d stale overlays cannot be rebuilt — %s",
            project_id, len(out.skipped), len(stale),
            "; ".join(f"{s.branch}: {s.reason}" for s in out.skipped),
        )
    return out


async def _plan_one(
    project_id: str, repo: RepoToSync, entry: StaleOverlaySpec, head: BranchRef, base: BranchRef,
) -> OverlayPlan:
    """One branch's plan: both diffs measured, the lists written beside its export."""
    repo_dir, _ = repo_tree(Path(settings.clones_dir), project_id, repo.name)
    keep = await changed_paths(repo_dir, base=base.tip_sha, head=head.tip_sha)
    rescan = await _rescan_set(repo_dir, entry=entry, head=head, base=base, keep=keep)
    paths_file = _paths_file(project_id, entry.repo_id, entry.branch)
    write_overlay_paths(
        paths_file,
        # Both lists cross into the overlay's coordinate system here,
        # where the nodes already live (see `project_relative`).
        keep=project_relative(keep, repo.name),
        rescan=project_relative(rescan, repo.name),
    )
    return OverlayPlan(
        repo_id=entry.repo_id,
        branch=entry.branch,
        tip=head.tip_sha,
        base_branch=base.name,
        base_tip=base.tip_sha,
        paths_file=str(paths_file),
    )


async def _rescan_set(
    repo_dir: Path,
    *,
    entry: StaleOverlaySpec,
    head: BranchRef,
    base: BranchRef,
    keep: list[str],
) -> list[str]:
    """What has to be re-analysed, given that BOTH ends of the difference can move.

    The overlay holds the branch's difference from its base. A file's membership of that
    difference changes when the branch's copy changes **or when the base's copy changes**, so
    the rescan set is the union of the two moves:

    * ``watermark → head`` — what the branch did since the last recompute;
    * ``recorded base → base now`` — what the base did since the last recompute.

    Only the first of those existed, and the omission was silent in the worst way: a branch that
    did not move at all got ``rescan=[]`` while ``keep`` had already changed underneath it, so
    the prune retained files that no analysis had ever written into the overlay. The branch then
    reported a difference nobody had computed.

    Three cases fall back to a FULL pass rather than to an empty one:

    * no watermark — the overlay was never built, so the first pass is full by definition;
    * an overlay built under another recipe (`RECIPE_CHANGED`) — the commits did not move, the way
      the overlay is built did, and only a pass over its whole difference rewrites the files no
      commit touched (KR-17: stub marks an older writer left on real nodes);
    * an unrecorded or unreachable base (a pre-AF-66 overlay, a force-pushed base) — git cannot
      diff from a commit it does not have, and ``changed_paths`` answers ``[]`` on failure. Read
      as "nothing changed" that empty is a lie in the expensive direction; read as "we do not
      know" it costs one full recompute and is correct.
    """
    if _rescans_in_full(entry):
        return list(keep)

    rescan = set(await changed_paths(
        repo_dir, base=entry.computed_from, head=head.tip_sha,
    ))

    recorded_base = entry.base_computed_from
    if recorded_base and recorded_base != base.tip_sha:
        moved = await changed_paths(repo_dir, base=recorded_base, head=base.tip_sha)
        if not moved:
            # The bases differ and git reported no files between them: the old commit is gone
            # from the clone (force-push, pruned history). Not evidence of "no change".
            logger.warning(
                "overlay rescan for %s falls back to a full pass: base moved %s → %s "
                "but the diff came back empty",
                entry.branch, recorded_base[:7], base.tip_sha[:7],
            )
            return list(keep)
        rescan |= set(moved)
    elif not recorded_base:
        # An overlay stamped before the base point was recorded. We cannot tell whether the base
        # moved, and the answer that costs one recompute is the safe one.
        logger.info(
            "overlay for %s carries no base watermark — rescanning its whole difference",
            entry.branch,
        )
        return list(keep)

    return sorted(rescan)


def _rescans_in_full(entry: StaleOverlaySpec) -> bool:
    """Never built, or built under another recipe: nothing git says about the commits covers it."""
    return not entry.computed_from or entry.reason == RECIPE_CHANGED


#: Exported branch trees, staged BESIDE the clones so a cleanup can never walk
#: into a live one. The containment that enforces it lives in the shared
#: :class:`StagingArea` rather than being hand-rolled here — three activities
#: had written the same guard, and it is an ``rmtree`` target on the volume that
#: holds every project's clone.
def _overlay_area() -> StagingArea:
    # Read at call time, not at import: settings are patched in tests, and a
    # module-level area would freeze the volume path of whichever import won.
    return StagingArea(settings.clones_dir, BRANCH_OVERLAY_AREA)


_GIB = 2**30
_MIB = 2**20


def _size(n: int) -> str:
    return f"{n / _GIB:.1f} GiB" if n >= _GIB else f"{n / _MIB:.0f} MiB"


def overlay_no_room(
    branch: str, *, available: int, tree: int | None, reserve: int,
) -> ApplicationError:
    """The refusal a person reads on the branch sweep's row when an export would fill the disk.

    Non-retryable: the disk does not empty itself between two attempts, and a second attempt
    writes the same tree again. The pass records it per branch and goes on with the others. No
    error `type`: nothing branches on it, and Temporal prints it before the sentence a person reads.
    """
    takes = _size(tree) if tree is not None else "a size git could not report"
    return ApplicationError(
        f"not enough free disk to export branch {branch}: {_size(available)} free under "
        f"{settings.clones_dir}, the tree takes {takes} and {_size(reserve)} must stay free "
        "for the databases (AI_COUNCIL_BRANCH_OVERLAY_MIN_FREE_GIB)",
        non_retryable=True,
    )


async def _refuse_without_room(repo_dir: Path, plan: OverlayPlan) -> None:
    """Raise `overlay_no_room` when exporting *plan*'s tree would leave less than the reserve.

    WHAT THIS DOES NOT DO. It reserves nothing: a clone or a database may take the space between
    this reading and the export. The size is the tree's blobs as git reports them; the files take
    at least that, plus filesystem overhead. A size git cannot report counts as zero, so the
    reserve alone is then required. A filesystem that cannot be measured does not stop the
    export — not knowing is not having no room, and the level alerts on the same reading
    (`ClonesFilesystemLow`) say when the disk is low.

    2026-10-07, production: the hourly sweep held up to ~1.9 GiB of working copies for 10-15
    minutes on a disk with a few GiB left, the day after that disk had filled and stopped Neo4j.
    """
    reserve = int(settings.branch_overlay_min_free_gib * _GIB)
    try:
        space = disk_space.measure(settings.clones_dir)
    except OSError:
        logger.warning(
            "cannot measure free space under %s; exporting %s without the room check",
            settings.clones_dir, plan.branch, exc_info=True,
        )
        return
    tree = await tree_size(repo_dir, plan.tip)
    if space.available < reserve + (tree or 0):
        raise overlay_no_room(plan.branch, available=space.available, tree=tree, reserve=reserve)


def _export_dir(project_id: str, repo_id: str, branch: str) -> Path:
    """Where one branch's exported tree lives on the shared volume.

    The branch name is slugified because it is a path segment and branch names
    legitimately contain ``/`` (``feat/x``) — left alone it would silently
    create a nested directory and the cleanup would not find it again.
    """
    return _overlay_area().path(project_id, repo_id, slug_segment(branch))


def _paths_file(project_id: str, repo_id: str, branch: str) -> Path:
    """Where one branch's plan leaves its path lists: beside its export, never inside it.

    Inside, the file would be analysed as part of the branch's tree, and the export's own
    ``rmtree`` would take it before the worker reads it.
    """
    export = _export_dir(project_id, repo_id, branch)
    return export.with_name(export.name + OVERLAY_PATHS_SUFFIX)


@activity.defn
async def export_branch_tree(
    project_id: str, repos: list[RepoToSync], plan: OverlayPlan,
) -> str:
    """Materialise a branch's tree on the shared volume; return its path.

    The orchestrator does this rather than the analysis worker because it holds
    the clone and mounts ``/clones`` read-write — the worker mounts it read-only.

    ``export_tree`` uses ``git archive``, which reads the object store: the
    branch does NOT have to be checked out, and the working copy is untouched.
    That matters because analysis reads the same clone continuously, and a
    ``git checkout`` here would race it for the working tree.

    Returns an empty string when there is nothing to export, so the caller can
    skip the recompute rather than hand the worker a path to an empty directory
    — which would look like a branch that deleted every file.
    """
    repo = next((r for r in repos if r.repo_id == plan.repo_id), None)
    if repo is None:
        logger.warning(
            "no repository %s in project %s — skipping overlay export",
            plan.repo_id, project_id,
        )
        return ""

    repo_dir, _ = repo_tree(Path(settings.clones_dir), project_id, repo.name)
    if not plan.tip:
        logger.warning("no commit planned for branch %s — nothing to export", plan.branch)
        return ""

    dest = _export_dir(project_id, plan.repo_id, plan.branch)
    # A leftover from an interrupted run would blend into this one, and the
    # analysis would describe a tree that never existed on the branch.
    shutil.rmtree(dest, ignore_errors=True)
    # Before a single file is written: the disk this lands on is the databases' disk.
    await _refuse_without_room(repo_dir, plan)
    # Under the repository's OWN NAME, and the returned path is the container
    # (D2). The base graph is analysed from the project root, where each
    # repository is a subdirectory, so a base file is `app/src/x.py`. Exporting
    # the repository tree flat and pointing the analysis at it produced
    # `src/x.py` for the same file — one segment short, measured at 95%
    # alignment after removing exactly that segment, and the layered read strips
    # only the SCOPE prefix so the two never matched.
    #
    # The worker is unchanged: it still aims at what this returns. What moved is
    # the shape of the tree underneath, because the walk ROOT is what decides a
    # path's segments — no rewrite anywhere reproduces this.
    #
    # An empty name is the pre-ADR-046 layout where the repository IS the
    # project root and the base carries no segment either, so prefixing there
    # would create the same mismatch pointing the other way. Same condition the
    # agent's snapshot tar already uses: `f"{name}/{rel}" if name else rel`.
    target = dest / repo.name if repo.name else dest
    target.mkdir(parents=True, exist_ok=True)
    if not await export_tree(repo_dir, plan.tip, target):
        shutil.rmtree(dest, ignore_errors=True)
        # No recompute follows, so no cleanup will: the plan's lists go with the export.
        _overlay_area().remove(_paths_file(project_id, plan.repo_id, plan.branch))
        return ""
    return str(dest)


@activity.defn
async def cleanup_branch_export(export_path: str) -> None:
    """Remove an exported tree and its plan's paths file (best-effort, bounded to the area).

    Bounded like ``cleanup_task_snapshot``: a bad path string must never let a
    cleanup delete a live clone. Runs from the workflow's ``finally`` so an
    export never outlives the recompute that asked for it.

    A plan whose pass ended before its export (the workflow failed between them) leaves its
    paths file; the next plan for that branch overwrites it.
    """
    area = _overlay_area()
    area.remove(export_path)
    if export_path.strip():
        area.remove(export_path + OVERLAY_PATHS_SUFFIX)
