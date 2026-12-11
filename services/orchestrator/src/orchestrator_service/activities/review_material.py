"""The one place `ensure_material` can actually run, and why it is this one.

**Measured before the module was written, not after** (2026-09-02, live install)::

    orchestrator       git=yes   /clones=rw     <- the only service that can
    mcp-server         git=no    /clones=none
    api-gateway        git=no    /clones=none
    agent-job-worker   host runtime, no container

The obvious home is beside `accept_material` in mcp-server, which is what
consumes the answer. That container has neither git nor the volume, so the
capability would have been written, shipped and green in every test while
failing on its first real call — the shape the reachability convention names.

**It had no caller until 2026-09-02, and the sentence saying so is kept rather
than deleted.** It read: *"It has no caller. The full road is MCP tool ->
api-gateway -> an orchestrator RPC -> this activity, three services, and only the
last hop is here."* That was true when written and is false now:
`ReviewGroupsWorkflow._equip_for_sight` calls this activity to build the checkout
the reviewer stands in, so the branch road reaches it without any of the three
hops that sentence described.

The withdrawal is kept because its expiry is the lesson. A docstring claim about
a CURRENT state has no falsifying event to hang a retraction on — nothing runs at
the moment a caller starts existing — so it can only be retracted by a reader, and
a reader who believes it stops looking. This module's own history is the evidence:
the sentence survived every test run, because no test can notice that a claim
about the world stopped being true.

**What is still true:** the I5 road (a developer's local review, MCP tool ->
api-gateway -> an orchestrator RPC) has no RPC, so `accept_material`'s
`resolvable_shas` still has no producer on THAT road.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from ai_council_shared.agent_budgets import review_run_budget_seconds
from ai_council_shared.forge_providers import FORGE_PROVIDERS
from ai_council_shared.git_http import is_transient_remote_error
from ai_council_shared.review_checkout import (
    REVIEW_CHECKOUT_TIMEOUT_SECONDS,
    reclaim_expired_checkouts,
    release_checkout,
    stand_up_checkout,
)
from ai_council_shared.review_material import (
    REVIEW_MATERIAL_TIMEOUT_SECONDS,
    GitCredential,
    MaterialAccess,
    ensure_material,
)
from ai_council_shared.staging import (
    KNOWLEDGE_REVIEW_AREA,
    REVIEW_CHECKOUT_AREA,
    REVIEW_MATERIAL_AREA,
    REVIEW_RULES_AREA,
    StagingArea,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.activities.clone_repo import merge_request_fork
from orchestrator_service.activities.forge_credentials import mint_forge_credential
from orchestrator_service.config import settings
from orchestrator_service.failure_messages import review_checkout_refusal

logger = logging.getLogger(__name__)


@activity.defn
async def resolve_review_bases(
    project_id: str,
    repo_id: str,
    remote: str,
    wanted: list[str],
    owner_id: str = "",
    provider: str = "",
    provider_repo_id: str = "",
    fork_of: list[str] | None = None,
) -> dict[str, Any]:
    """Which of *wanted* Council can resolve in the review's own clone.

    With ``fork_of=[base_tip, head]`` it also names where the branch left its base
    (``fork_sha``, ``merged_at``) or why it cannot (``fork_reason``) — the one place that can,
    because the answer may need the clone dug deeper, and digging needs the credential minted
    here (ADR-169). Without it the answer carries none of those keys, exactly as before.

    This is the producer `accept_material`'s ``resolvable_shas`` never had, and
    without it that refusal reported OUR missing clone as the developer's bad
    sha — correct and useless.

    The path is composed inside `ensure_material` from the area, so no argument
    here can name the analysis clone. `project_id` and `repo_id` are SEGMENTS,
    not a directory.

    ## What it does NOT do: hand the credential back

    It mints one and spends it in this process. Every argument and every result
    of an activity is written to workflow history as plain JSON — this
    deployment registers no payload codec, and the `ai-council` namespace keeps
    histories for 72 h — so a credential returned from here, or accepted as an
    argument, is a credential written down. The analyze and task-lifecycle roads
    accept that cost because their consumer is a different process; this one has
    no reason to.

    It also does not raise for anything a person can act on. Both reasons stay
    values on the result: a review's product is a review, and losing the run
    over a settled fetch failure costs more than reporting what could not be
    reached.

    ## What it DOES raise for, and why that is not a contradiction

    A TRANSIENT failure — the forge blinking, a reset connection — is not an
    answer, it is the absence of one. Temporal's retry only fires on a raised
    exception, so returning it as data would silently delete the retry that the
    analyze road performs for the identical failure (`analyze_project.py:1474`,
    where a transient credential error makes the whole attempt worth repeating
    because re-minting fixes both halves). Raising hands the decision to
    `_MATERIAL_RETRY`, which re-runs this activity — mint included — and
    `ensure_material` reuses the existing root rather than re-cloning.

    The raised message is the finished refusal, so a reader after three
    exhausted attempts sees the same sentence as one whose failure was settled
    from the start.

    Returns a plain dict rather than a dataclass: it crosses the Temporal
    boundary, and the queue-boundary contract for a payload with fields belongs
    with the payload that has them (`analysis_contract`).
    """
    creds, credential_reason = await _clone_credential(
        owner_id=owner_id,
        provider=provider,
        provider_repo_id=provider_repo_id,
        canonical_url=remote,
    )
    access = MaterialAccess(creds=creds, head_remote=await _fork_holding(project_id, provider, remote, wanted))
    outcome = await ensure_material(
        _material_area(), project_id, repo_id, remote=remote, wanted=wanted, access=access,
        fork_of=(fork_of[0], fork_of[1]) if fork_of and len(fork_of) == 2 else None,
    )
    logger.info(
        "review material for %s/%s: resolved %d of %d authenticated=%s%s",
        project_id, repo_id, len(outcome.resolvable), len(wanted),
        "yes" if creds else "no",
        f" — {outcome.unreadable_reason}" if outcome.unreadable_reason else "",
    )
    if outcome.unreadable_reason and _worth_asking_again(
        outcome.unreadable_reason, credential_reason,
    ):
        raise ApplicationError(review_checkout_refusal(
            reason=outcome.unreadable_reason,
            credential_error=credential_reason,
        ))
    answer: dict[str, Any] = {
        "resolvable": sorted(outcome.resolvable),
        "unresolved_reason": outcome.unresolved_reason,
        "unreadable_reason": outcome.unreadable_reason,
        # Its OWN key, never folded into `unreadable_reason`. They are two facts
        # with two owners — one says git refused, the other says why it had to
        # ask anonymously — and a reader who cannot separate them is sent to
        # re-authorise a grant that may be perfectly healthy.
        "credential_reason": credential_reason,
        "deepened": outcome.deepened,
    }
    if fork_of:
        fork = outcome.fork
        answer["fork_sha"] = fork.sha if fork else ""
        answer["merged_at"] = fork.merged_at if fork else ""
        answer["fork_reason"] = fork.reason if fork else ""
    return answer


async def _fork_holding(project_id: str, provider: str, remote: str, wanted: list[str]) -> str:
    """The fork one of *wanted* lives in, by the merge-request mirror's record, or ``""`` (ADR-213).

    Only for a forge that keeps no ref for a merge request's head in the target (Bitbucket): there
    the review clone can never fetch the head from *remote*. The mirror fetched it into the
    analysis clone of the same repository and recorded the fork. That clone is found among the
    project's clones by its configured origin, because this activity is given the repository's
    address, not its directory. Symbolic links are skipped: a local repository's clone is a link
    to a working tree, and a local repository has no forks.
    """
    spec = FORGE_PROVIDERS.get(provider)
    if spec is None or spec.head_ref_format:
        return ""
    root = Path(settings.clones_dir) / project_id
    candidates = [root, *(child for child in _children(root) if not child.is_symlink())]
    for clone in (path for path in candidates if (path / ".git").exists()):
        for sha in wanted:
            if fork := await merge_request_fork(clone, sha, of_remote=remote):
                return fork
    return ""


def _children(root: Path) -> list[Path]:
    try:
        return sorted(child for child in root.iterdir() if child.is_dir())
    except OSError:
        return []


async def _clone_credential(
    *, owner_id: str, provider: str, provider_repo_id: str, canonical_url: str,
) -> tuple[GitCredential | None, str]:
    """A credential for this repository, or the reason there is none.

    Minted as the project OWNER and only the owner — the division ADR-024 §3
    already makes for analysis, because a requester fallback would read a
    repository under grants that belong to another company's member.

    ``canonical_url`` is passed so forge-service can refuse to mint a token of
    one GitLab instance for a repository hosted on another (ADR-062
    ``expected_host``). Omitting it would disable that guard with no sign.

    An unset provider means a local repository — the same reading
    `resolve_repos_to_sync`, `resolve_analyze_input` and
    `resolve_review_identity` take — and a path on this disk has no network
    identity to mint.
    """
    if (provider or "local") == "local":
        return None, ""
    result = await mint_forge_credential(
        owner_id, provider, provider_repo_id, canonical_url,
    )
    if result.error:
        # Not fatal on its own: a PUBLIC forge repository fetches fine without
        # a credential, and refusing here would break every one of them. The
        # reason is carried instead, so that if the anonymous fetch then hits a
        # private remote, the refusal names the mint rather than letting git's
        # `could not read Username` stand as the cause.
        return None, result.error
    return GitCredential(username=result.username, token=result.token), ""


def _worth_asking_again(unreadable_reason: str, credential_reason: str) -> bool:
    """Whether repeating this attempt could plausibly change the answer.

    **The credential answer outranks git's**, and that is the whole rule. When
    the mint failed we know why the fetch went out anonymously, and git's
    complaint is a CONSEQUENCE of that — so a settled credential failure (a
    grant nobody connected) makes the attempt not worth repeating even though
    git said `could not read Username`, which is classified transient.

    This is deliberately narrower than the analyze road's `is_transient(clone)
    or is_transient(creds)` (`analyze_project.py:1474`), which retries a dead
    grant three times to reach the same sentence. The difference is affordable
    only here: analyze mints in the workflow and fetches in another activity,
    while this activity holds both answers at once and can tell a cause from its
    consequence.
    """
    if credential_reason:
        return is_transient_remote_error(credential_reason)
    return is_transient_remote_error(unreadable_reason)


def _material_area() -> StagingArea:
    """The review material area on this deployment's volume.

    Read at CALL time, never at import: settings are patched in tests, and a
    module-level area would freeze the volume path of whichever import won.
    One helper rather than the expression twice — the two callers are a producer
    and a DELETER over the same directory, and two spellings of one root is how
    a sweep ends up walking somewhere its producer never wrote.
    """
    return StagingArea(settings.clones_dir, REVIEW_MATERIAL_AREA)


def _checkout_area() -> StagingArea:
    """The area the reviewers' trees live in — same reasons as `_material_area`,
    and the same pair: `stand_up_review_checkout` writes, the sweep reclaims."""
    return StagingArea(settings.clones_dir, REVIEW_CHECKOUT_AREA)


@activity.defn
async def stand_up_review_checkout(
    project_id: str, repo_id: str, sha: str, name: str, hold_seconds: float,
) -> dict[str, str]:
    """The tree run *name*'s reviewer stands in, at *sha* — or why there is none.

    Written from the review clone `resolve_review_bases` has just made sure holds
    *sha*, so this crosses no network and mints nothing; see
    `ai_council_shared.review_checkout` for the layout, the hold and why the tree
    has no ``.git`` and no symbolic links.

    Here, not on the host worker that READS the tree, because the material root is
    created by this container as root and the host worker runs as an ordinary user:
    measured 2026-09-22, ``drwxr-xr-x root root`` on every root — the worker can
    read it and cannot write a byte beside it.

    Never raises for a reason a person can act on: the reason travels as data under
    ``reason`` (EMPTY means the tree stands), the same errors-as-data shape as
    `resolve_review_bases`, and the workflow refuses the run with it.
    """
    reason = await stand_up_checkout(
        _material_area(), _checkout_area(), project_id, repo_id,
        sha=sha, name=name, hold_seconds=hold_seconds,
    )
    if reason:
        logger.warning(
            "reviewer checkout of %s/%s at %s for %s refused: %s",
            project_id, repo_id, sha[:12], name, reason,
        )
    return {"reason": reason}


@activity.defn
async def release_review_checkout(project_id: str, repo_id: str, name: str) -> bool:
    """Remove run *name*'s tree now, for a run that is done with it (`release_checkout`).

    ``False`` means the address was refused and nothing was touched — logged, not raised: the
    tree then ends with its hold, as it would have without this call.
    """
    released = release_checkout(_checkout_area(), project_id, repo_id, name)
    if not released:
        logger.warning(
            "reviewer checkout %s/%s/%s was not released: not one run's tree", project_id,
            repo_id, name,
        )
    return released


#: What a workflow must give `stand_up_review_checkout` as ``start_to_close_timeout``:
#: the checkout's own cap and a margin above it, so the git command's timeout — which
#: names the command — fires before Temporal's, which names nothing.
REVIEW_CHECKOUT_START_TO_CLOSE_SECONDS = REVIEW_CHECKOUT_TIMEOUT_SECONDS + 30


#: How long a run the max-age floor is required to cover, in model CALLS.
#:
#: The sweep has no oracle for "a reviewer is standing in this root right now":
#: the reviewer is an `agent-job-worker` HOST process while this runs inside the
#: orchestrator container, so no process table is shared, and the run's own
#: writes (its MCP config, `_write_mcp_config`) go to the system temp dir rather
#: than into the root. What stands in for that oracle is arithmetic — a run
#: cannot outlive its own budget, so a max age above the budget cannot reach a
#: root a run is using.
#:
#: The number is a BOUND, not an impossibility: `review_run_budget_seconds` is
#: unbounded in the call count, so a review needing more than this many model calls
#: (at least this many files — a call carries one or more) would outlive the floor.
#: Stated here rather than in a report because it is the one thing a reader deciding
#: to lower the setting needs to know. It was counted in groups until the run ceiling
#: began counting waves of calls (2026-09-23); with the ceiling counting every call in
#: sequence, a 1200 s call budget put this floor at 28 days, above the shipped 14.
_CALLS_COVERED = 2000


def _min_safe_max_age() -> float:
    """The shortest max age that cannot reach material a live run is using.

    Derived from the run budget rather than restated as a literal. Two literals
    are two caps and they drift — and here the drift is silent in the dangerous
    direction: a budget raised without this number raises how long a run holds
    its material, and nothing would say the sweep can now reach it.
    """
    return review_run_budget_seconds(_CALLS_COVERED)


def _effective_max_age() -> float:
    """The configured max age, raised to the floor when it sits below it.

    Clamped rather than refused: an operator who lowers this wants disk back,
    and honouring the request as far as it is safe serves that intent, while
    refusing to sweep at all would leave the volume growing with no sign. The
    clamp is logged every time it fires — a setting silently overridden is a
    setting nobody can debug.
    """
    configured = float(settings.review_material_stale_max_age_seconds)
    floor = _min_safe_max_age()
    if configured < floor:
        logger.warning(
            "review material max age %.0fs is shorter than the longest review "
            "run (%.0fs, %d model calls) — sweeping at the longer value instead, "
            "because a shorter one would delete material out from under a "
            "reviewer that is still using it",
            configured, floor, _CALLS_COVERED,
        )
        return floor
    return configured


def _last_written(root: Path) -> float | None:
    """When git last WROTE in this material root, or ``None`` if unreadable.

    **`.git`, never the root itself**, and that is the whole instrument.
    Measured live 2026-09-09 against a real `git init` + `fetch`::

                                root         .git         FETCH_HEAD
        after init              1788909930   1788909930   ABSENT
        after fetch --depth 1   1788909930   1788909931   1788909931
        after fetch --deepen    1788909930   1788909933   1788909933
        after a READ (cat-file) 1788909930   1788909933   1788909933

    `ensure_material` does `git init` + `fetch` and checks nothing out, so the
    root holds `.git` and nothing else and its own mtime is frozen at creation
    for the rest of its life. A sweep reading it would delete a root fetched
    into hourly, exactly ``max_age`` after that root was first made — and would
    pass any test whose fixture created the directory and its `.git` together.

    The root is the FALLBACK, not the reading, and it covers exactly one state:
    a root whose `git init` never succeeded. Nothing will ever refresh that, so
    keyed on `.git` alone it would live forever.
    """
    for candidate in (root / ".git", root):
        try:
            return candidate.stat().st_mtime
        except OSError:
            # Raced with another sweep, or a broken symlink. Try the fallback;
            # if that fails too the caller skips this root rather than guessing.
            continue
    return None


@activity.defn
async def sweep_stale_review_material() -> int:
    """Reclaim review material nothing has fetched into for a long time.

    **This is a cache eviction, not orphan cleanup**, and the distinction is the
    design. `ensure_material` REUSES a root across runs and attempts on purpose
    — a fresh clone per attempt pays for the whole history again — and the
    reviewer's posture is `disposable=False` because a sibling group of the same
    wave has its cwd there. So there is no `finally` that could remove a root,
    and a per-run cleanup would be a defect rather than an omission. What makes
    a root garbage is that nobody has reviewed that repository in a long time,
    which only a periodic age pass can see.

    Owned by the orchestrator because it is the only service with both git and
    `/clones` mounted read-write — measured, not assumed (the module docstring
    carries the table).

    **What it does NOT do.** It does not consult the state store: a root whose
    project was deleted this morning is reclaimed by age like any other, not
    promptly. It does not observe a live run — see `_CALLS_COVERED` for what
    stands in. And it holds a single oracle where the destructive-action
    convention asks for two, which is proportionate only because of what is
    here: the material is derived from the remote and from nothing else, so a
    wrong deletion costs a re-fetch, and a run whose root is removed mid-flight
    fails and is re-runnable. No finding, verdict or person's text lives here.

    Returns the number of roots AND reviewer checkouts removed (surfaced as sweep
    telemetry). The checkouts are reclaimed by their own clock — a hold each run sets
    for itself (`ai_council_shared.review_checkout`) — rather than by this pass's
    max age: a tree is a whole commit written out, and keeping it for weeks after its
    run ended would cost a checkout per reviewed head.

    Layout swept: ``<clones_dir>/review-material/<project_id>/<repo_id>`` and
    ``<clones_dir>/review-checkouts/<project_id>/<repo_id>/<run>``.
    """
    area = _material_area()
    staging_root = area.root.resolve()
    max_age = _effective_max_age()
    now = time.time()
    # The rule bodies and the knowledge review's bodies first and on their own: a blind review
    # stages rules and fetches no material, and a knowledge review run that died before dropping
    # its bodies left them whatever was fetched, so an install can hold either without the other.
    rules = _reclaim_stale_rule_bodies(max_age=max_age, now=now)
    rules += _reclaim_stale_knowledge_review_runs(max_age=max_age, now=now)
    if not staging_root.is_dir():
        # Nothing has ever been fetched on this install — and no checkout can exist
        # without the material it is written from.
        return rules

    removed = 0
    for repo_dir in sorted(staging_root.glob("*/*")):
        # Defence in depth: a symlinked project dir must never let this delete
        # outside the area, and one level up is every project's analysis clone.
        # `remove` re-checks it; this call is what keeps a refused path out of
        # the age arithmetic, so it is never even aged.
        contained = area.contain(repo_dir)
        if contained is None:
            continue
        touched = _last_written(contained)
        if touched is None or now - touched <= max_age:
            continue
        if area.remove(contained):
            removed += 1

    _prune_empty_project_dirs(staging_root)

    if removed:
        logger.info(
            "review material sweep removed %d stale root(s) from %s "
            "(nothing fetched into them for %.0fs)",
            removed, staging_root, max_age,
        )
    reclaimed = reclaim_expired_checkouts(_checkout_area(), now=now)
    if reclaimed:
        logger.info(
            "review material sweep reclaimed %d reviewer checkout(s) past their hold",
            reclaimed,
        )
    return rules + removed + reclaimed


def _reclaim_stale_rule_bodies(*, max_age: float, now: float) -> int:
    """Remove staged rule bodies no dispatch has named for longer than *max_age*.

    `stage_review_rules` touches every body it keeps, so a body's mtime is its last USE;
    an edited rule leaves the old body under its old name, and age is the only thing that
    can tell it is done. The same max age and floor as the material, for the same reason:
    a body a live run still names was staged by one of that run's dispatches, and no run
    outlives the floor (`_CALLS_COVERED`). Derived from the graph and nothing else, so a
    wrong removal costs a re-stage on the next dispatch.
    """
    area = StagingArea(Path(settings.clones_dir), REVIEW_RULES_AREA)
    root = area.root
    if not root.is_dir():
        return 0
    removed = 0
    for body in root.glob("*.md"):
        contained = area.contain(body)
        if contained is None or not contained.is_file():
            continue
        try:
            age = now - contained.stat().st_mtime
        except OSError:
            continue
        if age > max_age and area.remove(contained):
            removed += 1
    if removed:
        logger.info(
            "review material sweep removed %d staged rule body(ies) unused for %.0fs",
            removed, max_age,
        )
    return removed


def _reclaim_stale_knowledge_review_runs(*, max_age: float, now: float) -> int:
    """Remove the bodies of knowledge review runs that ended without dropping them.

    A run drops its own directory when it ends (``drop_knowledge_review_material``); one that
    died first — a failed workflow task, a terminated run — leaves it. A run's directory is
    written once, at its staging, so its newest mtime is its START, and no review run lives
    anywhere near the floor (`_CALLS_COVERED`). Derived from the graph and nothing else, so a
    wrong removal costs a re-stage on the next run of those requests.

    Layout swept: ``<clones_dir>/knowledge-review/<project_id>/<run_id>``.
    """
    area = StagingArea(Path(settings.clones_dir), KNOWLEDGE_REVIEW_AREA)
    root = area.root
    if not root.is_dir():
        return 0
    removed = 0
    for run_dir in sorted(root.glob("*/*")):
        contained = area.contain(run_dir)
        if contained is None or not contained.is_dir():
            continue
        touched = _last_written(contained)
        if touched is not None and now - touched > max_age and area.remove(contained):
            removed += 1
    _prune_empty_project_dirs(root)
    if removed:
        logger.info(
            "review material sweep removed %d knowledge review run(s) left behind for %.0fs",
            removed, max_age,
        )
    return removed


def _prune_empty_project_dirs(staging_root: Path) -> None:
    """Drop per-project dirs left holding nothing.

    A symlinked entry is skipped rather than pruned: `rmdir` on a symlink to an
    empty directory raises `NotADirectoryError`, which would turn a tidying step
    into the sweep's reported failure.
    """
    for project_dir in staging_root.iterdir():
        if project_dir.is_symlink() or not project_dir.is_dir():
            continue
        try:
            if not any(project_dir.iterdir()):
                project_dir.rmdir()
        except OSError:
            # Raced with a run that is staging into it right now.
            continue


#: What a workflow must give this activity as `start_to_close_timeout`.
#:
#: The SAME object the fetch itself is bounded by, never a second literal — a
#: Temporal cap shorter than the work it wraps kills the fetch mid-deepen and
#: reports a timeout that names Temporal rather than the network. The margin
#: mirrors `deadline_for_budget`'s reasoning: the inner bound must fire first,
#: so the caller gets the specific reason instead of a bare cancellation.
RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS = REVIEW_MATERIAL_TIMEOUT_SECONDS + 30
