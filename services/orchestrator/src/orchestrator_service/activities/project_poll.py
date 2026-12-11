"""Temporal activities for ``project_main_poll`` sweep (T1.8.b, ADR-024).

Three activities, each intentionally small so the sweep workflow can compose
them with per-call retry policies:

* :func:`list_forge_projects_for_poll` — fetch the project roster from
  state-service, filter down to forge-origin rows with a resolvable owner.
* :func:`poll_project_commits` — ask forge-service for commits strictly newer
  than the stored watermark.
* :func:`set_project_watermark` — advance the watermark in state-service.

Error model mirrors the APOC export activities (P0.3.c/d):

* State-service ``ListProjects`` and ``SetProjectLastPolledSha`` propagate
  their gRPC errors to the workflow — they are the durable source of truth
  for the sweep, and a transient failure should be retried rather than
  silently dropped.
* Forge-service ``PollSince`` failures **degrade to "no new commits"** per
  project. A forge outage (GitLab 5xx, GitHub rate-limit) must not poison
  the sweep or advance the watermark — next sweep retries from the same
  baseline.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.forge.v1 import (
    ForgeServiceStub,
    PollSinceRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    Project,
    RecordRepositoryPollOutcomeRequest,
    SetProjectLastBatchShaRequest,
    SetProjectLastPolledShaRequest,
    SetRepositoryLastBatchShaRequest,
    SetRepositoryLastPolledShaRequest,
    StateServiceStub,
)
from ai_council_shared.forge_providers import FORGE_PROVIDER_KEYS
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.activities.prepare_project_root import RepoToPrepare
from orchestrator_service.config import settings
from orchestrator_service.project_listing import every_project

if TYPE_CHECKING:  # pragma: no cover - annotation only
    from ai_council_proto.ai_council.forge.v1 import ForgeCommit

logger = logging.getLogger(__name__)

#: The settings section that holds a project off the scheduled passes (owner decision 2026-10-28).
SCHEDULED_ANALYSIS_SETTING = "scheduled_analysis"


def scheduled_analysis_enabled(settings_json: str) -> bool:
    """Whether the scheduled passes — the nightly full analysis, the hourly branch sweep and the
    commit poll, whose push-triggered analysis runs a branch pass of its own — may rewrite this
    project, as its row's ``settings.scheduled_analysis.enabled`` says.

    Absent means the installation's default: every project is analysed. Only an explicit "off" pauses
    it, in either spelling the row may hold: ``PATCH /projects/{id}/settings`` stores whatever JSON it
    is handed, and a ``"false"`` read as on would be a freeze its writer believes is in force.
    """
    section = (json.loads(settings_json) if settings_json else {}).get(SCHEDULED_ANALYSIS_SETTING)
    enabled = section.get("enabled") if isinstance(section, dict) else None
    return enabled is None or str(enabled).lower() != "false"


def _map_repos(p: object) -> list[RepoToPrepare]:
    """Map a state-service ``Project`` proto's repositories (ADR-046)."""
    return [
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
        for r in getattr(p, "repositories", ())
    ]


# The shared forge list itself (ADR-213): a forge added there is polled here too.
_FORGE_PROVIDERS = FORGE_PROVIDER_KEYS


@dataclass
class RepoToPoll:
    """One forge repository of a project, as seen by the commit-poll sweep."""

    repository_id: str
    name: str
    provider: str
    provider_repo_id: str
    branch: str
    last_polled_sha: str
    # True for the project's FIRST repository (creation order). During the
    # ADR-046 transition its watermark is mirrored into the legacy
    # ``projects.last_polled_sha`` column so not-yet-migrated readers
    # (nightly dedup until M3.2, UI) keep seeing a moving value.
    is_first: bool = False


def _map_repos_to_poll(
    p: object, *, now: datetime | None = None,
) -> tuple[list[RepoToPoll], int]:
    """Pollable (forge) repositories of a project proto (ADR-046, M3.1).

    Returns the repositories DUE now and how many were held back by their commit-poll
    backoff (migration 063). A repository the forge refuses — deleted, renamed, access
    revoked — is asked less and less often instead of every sweep forever: 288 refusals
    a day against one repository, measured on production 2026-09-14.

    ``poll_next_at`` absent (``seconds=0``, or the field missing on an older proto)
    means DUE. That is the reading every row predating the migration gets, and getting
    it backwards would stop polling the whole install rather than one repository.

    ``is_first`` is derived from the UNFILTERED order on purpose. It decides whose
    watermark is mirrored into the legacy project column, so taking it from the
    filtered list would hand that role to the second repository on any sweep where the
    first is backing off — a silent rewrite of a different project's field.
    """
    at = now or datetime.now(UTC)
    out: list[RepoToPoll] = []
    held_back = 0
    for i, r in enumerate(getattr(p, "repositories", ())):
        if (r.provider or "local") not in _FORGE_PROVIDERS:
            continue
        if not r.provider_repo_id:
            continue
        due_at = getattr(getattr(r, "poll_next_at", None), "seconds", 0)
        if due_at and datetime.fromtimestamp(due_at, UTC) > at:
            held_back += 1
            continue
        out.append(RepoToPoll(
            repository_id=r.id,
            name=r.name,
            provider=r.provider,
            provider_repo_id=r.provider_repo_id,
            branch=r.default_branch or "main",
            last_polled_sha=r.last_polled_sha or "",
            is_first=(i == 0),
        ))
    return out, held_back


@dataclass
class ForgeProjectToPoll:
    """Minimal view of a project used by the poll sweep.

    Stripped of non-polling concerns (``languages``, ``repository_url``)
    so the Temporal history payload per sweep stays small. ``canonical_url``
    is included since T2.5.d — the sweep triggers ``AnalyzeProjectWorkflow``
    children which clone Council-side using the canonical URL, and forcing
    the child to re-fetch the project would add an avoidable RPC.
    """

    project_id: str
    owner_id: str
    provider: str
    provider_project_id: str
    default_branch: str
    last_polled_sha: str
    canonical_url: str = ""
    # Nightly-batch watermark (T11.3.b). Empty = "never batched". NOTE: the
    # nightly sweep analyses every project unconditionally today — this field
    # feeds observability (the "Metrics as of X" banner via the project row),
    # not a skip decision. Per-repo batch stamps live on ``repositories``
    # (ADR-046, M3.2).
    last_batch_sha: str = ""
    # ADR-041 phase 7.3: tenant the project belongs to, carried onto the child
    # ``AnalyzeProjectInput`` so sweep-initiated analyses are company-attributed
    # like servicer-initiated ones. Empty for owner-less / legacy rows.
    company_id: str = ""
    # ADR-046 (M2.2): the project's repository set, carried onto the child
    # ``AnalyzeProjectInput.repos`` so sweep-triggered analyses build the
    # multi-repo root like servicer-triggered ones.
    repos: list[RepoToPrepare] = field(default_factory=list)
    # ADR-046 (M3.1): the project's POLLABLE forge repositories with their
    # per-repo watermarks. The sweep iterates these; the legacy scalar
    # fields above describe the mirrored first repository only.
    repos_to_poll: list[RepoToPoll] = field(default_factory=list)
    # Human project name — rendered into the generated intro files (M4.2).
    project_name: str = ""
    # How many of the project's pollable repositories the listing held back this
    # sweep because their commit-poll backoff has not expired (migration 063).
    # Reported rather than merely acted on: a project whose repositories are ALL
    # backing off produces the same counters as a project nobody pushed to, which
    # is the conflation `unreachable_reason` was added to end one layer up.
    repos_backed_off: int = 0
    # False when the project's row switches its scheduled passes off (``scheduled_analysis_enabled``):
    # the sweep then neither asks the forge nor moves the watermark, so switching it back on turns
    # everything that landed meanwhile into one move. A history recorded before the field decodes it
    # as True, the behaviour that history was made with.
    scheduled_analysis: bool = True


@dataclass
class ProjectToAnalyze:
    """Full-analysis view of a project used by the nightly sweep.

    Unlike :class:`ForgeProjectToPoll` (commit-poll only — forge-origin rows,
    stripped of ``path``/``languages``), this carries everything
    ``AnalyzeProjectInput`` needs for BOTH local and forge projects, so the
    nightly sweep can re-run the full pipeline over the whole roster without a
    per-project re-fetch. Local rows analyse in place from ``path``; forge rows
    clone Council-side from the forge identity.
    """

    project_id: str
    provider: str
    path: str
    languages: list[str]
    canonical_url: str
    default_branch: str
    owner_id: str
    provider_project_id: str
    last_polled_sha: str
    company_id: str
    # ADR-046 (M2.2): repository set for the multi-repo root (see
    # ``ForgeProjectToPoll.repos``).
    repos: list[RepoToPrepare] = field(default_factory=list)
    # Human project name — rendered into the generated intro files (M4.2).
    project_name: str = ""
    # False when the project's row switches its scheduled passes off (``scheduled_analysis_enabled``).
    # The roster still lists it, so each sweep can name what it left alone; a history recorded before
    # the field decodes it as True, the behaviour that history was made with.
    scheduled_analysis: bool = True


@dataclass
class PollResult:
    """Outcome of one ``PollSince`` call for a single project."""

    project_id: str
    # SHA of the newest commit returned by forge-service. Empty string means
    # "forge returned nothing to advance to" — either the branch is empty,
    # the adapter shrugged (transient failure swallowed), or there are
    # genuinely no new commits.
    new_head_sha: str = ""
    # True iff forge returned ≥1 commit. Used by the sweep to decide whether
    # to trigger ``AnalyzeProjectWorkflow``. Distinct from ``new_head_sha``
    # so the workflow can tell apart "first observation, baseline only" from
    # "subsequent poll with new commits".
    has_new_commits: bool = False
    # Why the forge could not be ASKED, when it could not be. Empty means the
    # call succeeded, so "no new commits" is a fact about the branch.
    #
    # Swallowing the failure is deliberate and stays (one dead token must not
    # pause the sweep for every other project), but swallowing it SILENTLY made
    # an unreachable forge and a quiet branch the same value — and the sweep
    # then skipped both with one `continue`. A project whose owner's OAuth
    # token expired (GitLab rotates its refresh token on every use, ADR-024 §3)
    # stopped being re-analysed on push, permanently, while the sweep reported
    # a clean run.
    #
    # Same shape as `branch_sync_run`'s AF-255, where "nothing to sweep" and
    # "the pass failed" shared one channel and 196 of ~200 error rows were the
    # first. The remedy there is the remedy here: two facts, two channels.
    unreachable_reason: str = ""


@activity.defn
async def list_forge_projects_for_poll() -> list[ForgeProjectToPoll]:
    """Return forge-origin projects eligible for commit polling.

    Filters out:

    * Projects with no pollable forge repository — a repository that is not a
      forge one, or has no ``provider_repo_id`` to address it by, is not asked.
    * Rows with no ``owner_id``. GitLab OAuth tokens are per-user (ADR-024 §3)
      and the sweep polls under the project owner's token only: there is no
      admin fallback, which would cross company boundaries.

    A project whose scheduled analysis is switched off stays in the roster with
    ``scheduled_analysis=False``, so the sweep can name what it left alone.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        projects = await every_project(stub, include_deleting=False)
    finally:
        await close_channel_safely(channel)

    out: list[ForgeProjectToPoll] = []
    for p in projects:
        # ADR-046 (M3.1): eligibility is repo-driven — a project qualifies
        # when it has ≥1 pollable FORGE repository (fixes the gap where a
        # provider='local' project holding forge repos was never polled).
        repos_to_poll, backed_off = _map_repos_to_poll(p)
        if not repos_to_poll and not backed_off:
            continue
        if not repos_to_poll:
            # Every repository is waiting out its backoff. The project STAYS in
            # the roster, carrying an empty `repos_to_poll`: dropping it would
            # make the sweep's count of held-back repositories silently partial,
            # and a project that is entirely backing off would read as a project
            # with no forge repositories at all. The workflow skips it on the
            # empty list — and no in-flight history can contain such a row,
            # because the listing never produced one before, so that branch is
            # unreachable on replay (ADR-047 rule 1, the input-gated pattern).
            logger.info(
                "Project %s has no repository due for polling "
                "(%d waiting out a forge backoff)", p.id, backed_off,
            )
        # Owner-token model: sweeps poll under the project owner's token only —
        # no admin fallback (would cross company boundaries).
        if not p.owner_id:
            logger.debug(
                "Skipping poll for project %s: no owner identity", p.id,
            )
            continue
        out.append(_forge_project_to_poll(p, repos_to_poll, backed_off))
    return out


def _forge_project_to_poll(
    p: Project, repos_to_poll: list[RepoToPoll], backed_off: int,
) -> ForgeProjectToPoll:
    """The poll sweep's view of one state-service ``Project`` that has an owner."""
    return ForgeProjectToPoll(
        project_id=p.id,
        owner_id=p.owner_id,
        provider=p.provider,
        provider_project_id=p.provider_project_id,
        # Fall back to ``main`` if the row somehow has a blank
        # default_branch — Temporal schedule retries will still make
        # progress and an admin can fix the row without the sweep
        # grinding to a halt in the meantime.
        default_branch=p.default_branch or "main",
        last_polled_sha=p.last_polled_sha or "",
        canonical_url=p.canonical_url or "",
        last_batch_sha=p.last_batch_sha or "",
        company_id=p.company_id or "",
        repos=_map_repos(p),
        repos_to_poll=repos_to_poll,
        project_name=p.name or "",
        repos_backed_off=backed_off,
        scheduled_analysis=scheduled_analysis_enabled(p.settings_json),
    )


@activity.defn
async def list_all_projects_for_analysis() -> list[ProjectToAnalyze]:
    """Return EVERY project (forge + local) for the nightly full-analysis sweep.

    No forge filter and no owner-resolution: the nightly sweep re-analyses the
    whole roster, and a forge row missing an owner/identity fails in its own
    child analysis (isolated) rather than being silently dropped here. Projects
    created after the schedule was set up are picked up automatically — the list
    is fetched fresh on every fire.

    ``path`` mirrors ``servicer.start_analysis``'s source selection
    (``local_clone_path or repository_url``), so a local project analyses in
    place and a forge project (empty local path) clones Council-side.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        projects = await every_project(stub, include_deleting=False)
    finally:
        await close_channel_safely(channel)

    return [
        ProjectToAnalyze(
            project_id=p.id,
            provider=p.provider or "local",
            path=p.path or "",
            languages=[lang.lower() for lang in p.languages],
            canonical_url=p.canonical_url or "",
            # Fall back to ``main`` if the row has a blank default_branch so the
            # forge clone step has a branch to check out.
            default_branch=p.default_branch or "main",
            owner_id=p.owner_id or "",
            provider_project_id=p.provider_project_id or "",
            last_polled_sha=p.last_polled_sha or "",
            company_id=p.company_id or "",
            repos=_map_repos(p),
            project_name=p.name or "",
            scheduled_analysis=scheduled_analysis_enabled(p.settings_json),
        )
        for p in projects
    ]


@activity.defn
async def poll_project_commits(project: ForgeProjectToPoll) -> PollResult:
    """Ask forge-service for commits strictly newer than the watermark.

    Forge contract (ADR-024 §5, knowledge base): empty
    ``since_sha`` yields the tip commit only — the baseline path. Non-empty
    yields the ordered list of new commits (oldest first; the newest is the
    last element).

    Failures are swallowed: a forge outage MUST NOT pause the sweep or
    corrupt the watermark. The next sweep retries from the same baseline.
    """
    stub, channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    try:
        try:
            resp = await stub.poll_since(
                PollSinceRequest(
                    user_id=project.owner_id,
                    provider=project.provider,
                    provider_repo_id=project.provider_project_id,
                    branch=project.default_branch,
                    since_sha=project.last_polled_sha,
                ),
            )
        except Exception as exc:
            # Typical cases: forge rate-limit, expired OAuth token (ADR-024
            # §3 GitLab rotates on every refresh), forge-service down. None
            # of these should fail the sweep — they would cascade to every
            # project and pile up Temporal retries.
            logger.warning(
                "Forge poll failed for project %s (%s/%s): %s",
                project.project_id,
                project.provider,
                project.provider_project_id,
                exc,
            )
            return PollResult(
                project_id=project.project_id,
                unreachable_reason=str(exc) or type(exc).__name__,
            )
    finally:
        await close_channel_safely(channel)

    commits: list[ForgeCommit] = list(resp.commits)
    if not commits:
        return PollResult(project_id=project.project_id)

    # Forge adapters return commits oldest-first; the head of the branch is
    # the last entry. The baseline case (since_sha="") also lands here — the
    # response has exactly one element (tip), so the same ``[-1]`` pick
    # gives the right answer without a special-case.
    return PollResult(
        project_id=project.project_id,
        new_head_sha=commits[-1].sha,
        has_new_commits=True,
    )


@activity.defn
async def poll_repository_commits(
    owner_id: str, project_id: str, repo: RepoToPoll,
) -> PollResult:
    """Per-repository ``PollSince`` (ADR-046, M3.1).

    Same forge contract and failure-swallowing as ``poll_project_commits``
    (which it supersedes; the legacy activity stays registered for in-flight
    workflow histories until M8.1). ``PollResult.project_id`` carries the
    PROJECT id — the caller correlates the repo itself.
    """
    stub, channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    try:
        try:
            resp = await stub.poll_since(
                PollSinceRequest(
                    user_id=owner_id,
                    provider=repo.provider,
                    provider_repo_id=repo.provider_repo_id,
                    branch=repo.branch,
                    since_sha=repo.last_polled_sha,
                ),
            )
        except Exception as exc:
            logger.warning(
                "Forge poll failed for repo %s of project %s (%s/%s): %s",
                repo.name, project_id, repo.provider, repo.provider_repo_id, exc,
            )
            reason = str(exc) or type(exc).__name__
            await _record_poll_outcome(repo.repository_id, reached=False, reason=reason)
            return PollResult(project_id=project_id, unreachable_reason=reason)
    finally:
        await close_channel_safely(channel)

    # REACHED, whatever it said. Most successful polls find nothing, and reading
    # that as a failure would back every healthy repository off to a daily poll
    # within the hour — the counter answers "can we reach it", not "was there news".
    await _record_poll_outcome(repo.repository_id, reached=True)

    commits: list[ForgeCommit] = list(resp.commits)
    if not commits:
        return PollResult(project_id=project_id)
    return PollResult(
        project_id=project_id,
        new_head_sha=commits[-1].sha,
        has_new_commits=True,
    )


async def _record_poll_outcome(
    repository_id: str, *, reached: bool, reason: str = "",
) -> None:
    """Tell the state service whether the forge answered, so it can set the backoff.

    Best-effort by design, and that is the whole reason it is a separate function
    rather than three lines inline: the poll's ANSWER is what the sweep needs, while
    the backoff is bookkeeping. A state-service hiccup must not turn a successful poll
    into a lost commit, so a failure here is logged and swallowed — the repository
    simply keeps whatever backoff it already had.

    The delay itself is not computed here. The state service derives it from the
    repository's own failure count, because the same value is read back by the query
    that selects pollable rows; a second implementation on this side would be free to
    disagree with the one that decides the skip.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        await stub.record_repository_poll_outcome(
            RecordRepositoryPollOutcomeRequest(
                repository_id=repository_id, reached=reached, reason=reason,
            ),
        )
    except Exception:
        logger.warning(
            "Could not record the poll outcome for repository %s — its backoff is "
            "unchanged, so the next sweep will behave as the last one did",
            repository_id, exc_info=True,
        )
    finally:
        await close_channel_safely(channel)


@activity.defn
async def set_repository_watermark(repository_id: str, sha: str) -> bool:
    """Advance a repository's commit-poll watermark (ADR-046, M3.1).

    ``False`` covers the benign race where the repository was removed
    between listing and the write — the sweep logs and moves on.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.set_repository_last_polled_sha(
            SetRepositoryLastPolledShaRequest(repository_id=repository_id, sha=sha),
        )
    finally:
        await close_channel_safely(channel)
    return bool(resp.updated)


@activity.defn
async def set_project_watermark(project_id: str, sha: str) -> bool:
    """Advance the watermark in state-service (T1.8.a).

    Returns ``True`` when a row was updated. ``False`` covers the benign
    race where the project was deleted between listing and watermark
    write — the sweep logs and moves on.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.set_project_last_polled_sha(
            SetProjectLastPolledShaRequest(project_id=project_id, sha=sha),
        )
    finally:
        await close_channel_safely(channel)
    return bool(resp.updated)


@activity.defn
async def set_repository_batch_sha(repository_id: str, sha: str) -> bool:
    """Advance a repository's nightly-batch watermark (ADR-046, M3.2).

    Stamped by ``AnalyzeProjectWorkflow`` after a COMPLETE batch/full run
    with the repo's ACTUAL analysed head (from the prepare step). ``False``
    covers the benign repo-removed-mid-run race.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.set_repository_last_batch_sha(
            SetRepositoryLastBatchShaRequest(repository_id=repository_id, sha=sha),
        )
    finally:
        await close_channel_safely(channel)
    return bool(resp.updated)


@activity.defn
async def set_project_last_batch_sha(project_id: str, sha: str) -> bool:
    """Advance the nightly-batch dedup watermark in state-service (T11.3.b).

    Called by ``AnalyzeProjectWorkflow`` AFTER a successful batch/full run with
    the analysed head SHA (write-after-success high-watermark). ``False`` covers
    the benign race where the project was deleted mid-run — the workflow's
    best-effort stamp logs and moves on.
    """
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.set_project_last_batch_sha(
            SetProjectLastBatchShaRequest(project_id=project_id, sha=sha),
        )
    finally:
        await close_channel_safely(channel)
    return bool(resp.updated)
