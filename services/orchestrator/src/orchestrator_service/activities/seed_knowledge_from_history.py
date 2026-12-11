"""Seed the knowledge base from merged-MR history at onboarding (AM-11.3).

The backward half of AM-11: a project connected today should not have an empty knowledge base
tomorrow. The forward trigger (AM-11.2) only captures work that merges from now on, which for a
repository with years of history leaves almost everything on the table.

## The sweep only enumerates

The extractor decides what is worth capturing (AM-11.1, and its refusal of a diff with no
rationale is what keeps this from flooding the review queue). The work-reference slot makes a
re-run safe (AM-11.3). Neither is re-implemented here — this walks the history and delegates,
which is the whole reason one extractor serves both callers.

## Bounded, and honest about the bound

A repository can have thousands of merged MRs. An unbounded seed would spend the onboarding
budget on ancient history and hand a reviewer a queue nobody opens. So there is a window and a
cap, and the report says what was left out: a silent truncation reads as "covered everything"
when it did not.

## Every MR is independent

One malformed description, one forge hiccup, must not abandon the remaining history. Failures
are counted per unit and reported, never raised.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ai_council_shared.forge_providers import FORGE_PROVIDER_KEYS
from ai_council_shared.git_branches.clones import repo_tree
from ai_council_shared.git_branches.runner import SAFE_DIRECTORY_FLAGS
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout
from ai_council_shared.work_extractor import commit_work_ref, mr_work_ref
from temporalio import activity

__all__ = ["MAX_SEED_MRS", "SEED_WINDOW_DAYS", "SeedInput", "seed_knowledge_from_history"]

logger = logging.getLogger(__name__)

#: How many merged MRs one onboarding seed will look at. Enough that a real repository stops
#: looking empty, small enough that the review queue stays a queue someone opens.
MAX_SEED_MRS = 100

#: How far back to ask the forge for merged MRs. A year of history is where the decisions that
#: still bind live; older ones describe code that has usually been rewritten since.
SEED_WINDOW_DAYS = 365

#: Whether this run REACHED the forge and enumerated its history — the only thing that
#: separates "there is nothing to seed here" from "we could not look". Both come back as a
#: report with zeros and a reason, so `reason` cannot tell them apart, and the caller that
#: tried classifying on it marked 21 repositories `failed` every day for eleven days over
#: empty histories (measured 2026-08-27: 209 of 231 journalled failures).
#:
#: A report that does NOT carry this key reads as "did not reach the forge", deliberately:
#: the cost of a wrong `failed` is one extra sweep, and the cost of a wrong `succeeded` is
#: the repository leaving the eligibility JOIN forever.
HISTORY_READ = "history_read"

#: Whether the cap cut this run's history short. A FLAG, and the name now says so.
#:
#: The listing asks for `cap + 1` (see `_list_merged_mrs`) precisely so the report can say that
#: something was left out without paying for a full enumeration. That makes the SIZE of the
#: remainder unmeasurable here: one row past the cap is all this path can ever see. The field
#: this replaced was called `skipped_over_cap` and was bounded to {0, 1} for any history on
#: earth, so an operator reading the journal could not tell one dropped merge request from two
#: hundred -- `huge-crm` journalled `skipped_over_cap=1` against 5 705 merges outside the window
#: (measured 2026-08-27 over the whole journal: 251 runs, 41 repositories, max = 1; audit AF-71,
#: `knowledge/note/ebdd6303`). Project MUST
#: `a-metric-that-cannot-be-computed-says-so-and-never-reports-zero`: a quantity that cannot be
#: computed says so instead of printing a number.
#:
#: A report that does NOT carry this key means the run never enumerated the history, so the
#: question has no answer -- the third state a count cannot express and a `0` silently asserts
#: away. Same shape and same reason as `HISTORY_READ` above.
HISTORY_TRUNCATED = "history_truncated"


@dataclass(frozen=True)
class SeedInput:
    """Which repository to seed, and whose forge credentials to use.

    One repository, deliberately: a project is a container of 0..N of them (ADR-046), and the
    fan-out belongs to the workflow, which can then isolate a failing repository and journal
    each one on its own. Making this activity project-wide would put the cap on the project
    rather than the repository, so a busy first repository would starve the second.
    """

    project_id: str
    user_id: str
    provider: str
    provider_repo_id: str
    #: The `repositories` row this seed covers — carried for the journal, which keys
    #: eligibility on it. Empty only in tests of the pure sweep, which never journals.
    repository_id: str = ""
    #: The DIRECTORY that row's tree lives in — `<clones_dir>/<project_id>/<repo_name>`, the
    #: one layout rule every provider follows (`repo_tree`). Carried because the run covers
    #: ONE repository and the local read had no way to say which: it walked the project's
    #: whole clone root and took the first sibling that answered, which is an answer to a
    #: question nobody asked. Empty is the pre-ADR-046 single-repo layout, where the clone
    #: sits AT the project root — and also what an older workflow sends, which degrades to
    #: exactly the previous behaviour rather than to silence.
    repo_name: str = ""
    #: Overrides for the module bounds; 0 means "take the default". Present so an operator
    #: can widen a single run without a redeploy, and so the workflow can say in one place
    #: what every repository of a project is walked with.
    window_days: int = 0
    max_mrs: int = 0


class _Mr(Protocol):
    """The MR fields the seed reads."""

    provider_mr_id: str
    title: str
    description: str
    merge_commit_sha: str
    web_url: str


def _work_ref(mr: _Mr) -> str:
    """A stable slot for this unit of work.

    A unit that KNOWS its own identity says so and is taken at its word; a merge request does
    not, so its slot is DERIVED from the forge's answer. The two kinds must not share a
    namespace — see ``commit_work_ref`` for why a commit filed as ``mr:<sha>`` is wrong in the
    slot and wrong in the link.

    See ``mr_work_ref``: the two producers used to disagree on the fallback
    form, which made the same merge request look like two different units of
    work depending on which path captured it (AF-122).
    """
    own = str(getattr(mr, "work_ref", "") or "")
    if own:
        return own
    return mr_work_ref(
        getattr(mr, "web_url", ""), getattr(mr, "provider_mr_id", ""),
    )


def _cap(inp: SeedInput) -> int:
    """How many merged MRs this run looks at. Zero means "take the default"."""
    return inp.max_mrs if inp.max_mrs > 0 else MAX_SEED_MRS


#: How long a single ``git show`` may take before the seeder stops waiting for it.
#:
#: Reading one commit's name list out of a local clone is milliseconds; a repository that
#: cannot answer in ten seconds is not slow, it is broken (a lock left by a killed fetch, a
#: filesystem gone away). Waiting longer would trade a missing file list for a stalled seed.
_GIT_SHOW_TIMEOUT_S = 10.0


async def _files_from_local_clone(
    project_id: str, repo_name: str, commit_sha: str,
) -> list[str] | None:
    """Files a merge commit touched, read from the clone on disk, or ``None``.

    The comment this replaces said history gives no file list because "a months-old working
    stand is long gone". Half of that is true and half was never checked: the forge API
    carries no diff, but the clones ARE on disk, with history. Measured 2026-08-23 —
    41 repositories under ``<clones_dir>/<project_id>/<repo>/.git``, exactly the 41 forge
    repositories the install has, and ``git show --first-parent --name-only`` answers on them.
    Sessions 0d and f2 measured the consequence: **380 of the 500 anchorless entries in this
    install are recoverable this way**, which is more than every fix made to the write paths
    put together.

    ``--first-parent`` is not a preference. Without it a merge commit's name list comes back
    EMPTY, because git diffs against every parent and reports only what differs from all of
    them — so the naive form would silently seed exactly the state this function exists to
    prevent.

    Opportunistic by design, and that is what makes it safe to add: no clone, no such commit,
    a git that will not answer — every one returns ``None`` and the caller keeps today's
    behaviour of an honest ``files_known=False``. It can add anchors, never remove them.
    """
    if not commit_sha:
        return None

    from orchestrator_service.config import settings  # noqa: PLC0415

    tree, unreadable = repo_tree(Path(settings.clones_dir), project_id, repo_name)
    if not unreadable:
        # The named repository IS a git root. Ask it and nobody else: a seed run covers one
        # `repositories` row, so consulting its siblings answers a question nobody asked and
        # can answer it WRONG. Measured on this install's own history — matching a unit of
        # work across repositories by anything weaker than the repository itself hit the
        # wrong one 6 times in 50 and was ambiguous in 27 (`knowledge/note/9e2886b5`).
        return await _git_show_names(tree, commit_sha)

    if not tree.is_dir():
        # Nothing cloned there, or the name is unusable. Both are "no answer", and neither
        # is repaired by looking somewhere else.
        return None

    # The tree exists and is not itself a repository. That is the `provider='local'` layout:
    # the row's path is a symlink into `projects_dir`, and what the operator registered as
    # one repository is a directory CONTAINING several (measured on `northwind-dwh`: three git
    # roots — `airflow`, `devenv`, `db-setup` — under one `repositories` row, 347 files of
    # which analysis parsed and prefixed with the container's name).
    #
    # WHAT THIS DOES NOT DO: it descends exactly ONE level. A repository nested deeper is not
    # found, deliberately — `detect_repo_dirs` decides for the whole product that "a vendored
    # nested repo deeper in a tree is not a project repository", and a seeder that disagreed
    # with the scan about what a repository is would attribute commits to trees the graph
    # does not know.
    for candidate in sorted(tree.iterdir()):
        # `.git` may be a FILE — a worktree's `gitdir:` pointer — so existence is the test,
        # exactly as `tree_unreadable_reason` puts it. The `is_dir()` this replaces made a
        # linked worktree invisible.
        if not (candidate / ".git").exists():
            continue
        files = await _git_show_names(candidate, commit_sha)
        if files:
            return files
    return None


async def _git_show_names(repo: Path, commit_sha: str) -> list[str] | None:
    """``git show --first-parent --name-only`` in one clone, or ``None`` if it did not answer."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", *SAFE_DIRECTORY_FLAGS,
            "-C", str(repo), "show", "--first-parent", "--name-only",
            "--format=", commit_sha,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        # `reaped` and not a bare kill: git show spawns a pager-less child of its own, and a
        # SIGKILL to the parent would orphan it onto container PID 1 (see the reaping
        # convention — 436 zombie git processes were measured under one orchestrator).
        async with reaped(proc):
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=bounded_timeout(_GIT_SHOW_TIMEOUT_S),
            )
    except TimeoutError:
        # Only this wait's OWN deadline is an answer ("git had none for this commit"). A
        # CancelledError is Temporal cancelling the activity, and it must propagate: swallowed
        # here it consumed the cancellation and the caller went on to the next repository.
        return None
    if proc.returncode != 0:
        return None
    names = [line.strip() for line in stdout.decode("utf-8", "replace").splitlines()]
    return [n for n in names if n] or None


#: How long the commit listing may take. A `git log` over every ref of a large repository is
#: seconds, not milliseconds — `huge-crm` carries 6 000 merges — so this is deliberately far above
#: `_GIT_SHOW_TIMEOUT_S`. It is still a bound: a repository that cannot enumerate its own history
#: in two minutes is broken, and waiting longer trades a missing seed for a stalled one.
_GIT_LOG_TIMEOUT_S = 120.0

#: Field and record separators for `git log --format`. Chosen because a commit message can
#: contain any printable character INCLUDING newlines and tabs: splitting on a newline would cut
#: a multi-paragraph description into fragments and file each fragment as its own unit of work.
_FIELD_SEP = "\x1f"
_RECORD_SEP = "\x1e"


class LocalHistoryUnreadableError(RuntimeError):
    """The clone could not be enumerated — which is NOT an empty history.

    The distinction is the whole point, and this project has already paid for losing it: a run
    that never reached the forge reported the same zeros as a repository with nothing to seed,
    and 21 repositories were re-walked daily for eleven days on that ambiguity (AF-72). The
    caller turns a raise into ``HISTORY_READ: False`` and an empty list into
    ``HISTORY_READ: True``, so the two must arrive by different routes or nothing downstream
    can tell them apart.
    """


@dataclass(frozen=True)
class _LocalCommit:
    """One commit, shaped as a unit of history the seed already knows how to read.

    Satisfies `_Mr` deliberately, so the sweep's arithmetic — the cap, the truncation flag,
    per-unit failure isolation — is the SAME code for both kinds of history rather than a second
    implementation that drifts from it. What it adds is ``work_ref``: a commit knows its own
    identity, where a merge request has to have one derived for it (see `_work_ref`).

    ``web_url`` is empty and stays empty: a repository with no forge has no page to link to, and
    inventing one would put an unfollowable link in front of a reader (`is_followable_ref`).
    """

    provider_mr_id: str
    title: str
    description: str
    merge_commit_sha: str
    web_url: str
    work_ref: str
    #: Commit timestamp, seconds. Carried because units from SEVERAL git roots are merged into
    #: one listing and the cap must take the newest ACROSS roots, not per root.
    committed_at: int


def _git_roots(tree: Path) -> list[Path]:
    """The git repositories under one ``repositories`` row.

    Same descent as `_files_from_local_clone` and for the same reason: a ``provider='local'``
    row's tree is a symlink into ``projects_dir``, and what an operator registered as one
    repository is often a directory CONTAINING several (measured on `northwind-dwh`: `airflow`,
    `devenv`, `db-setup`).

    ONE level down, and the limit is the product's rather than this function's: `detect_repo_dirs`
    decides for the whole system that a repository nested deeper is not a project repository.
    """
    if (tree / ".git").exists():
        return [tree]
    if not tree.is_dir():
        return []
    return [c for c in sorted(tree.iterdir()) if (c / ".git").exists()]


async def _git_log_units(repo: Path, since_epoch: int, limit: int) -> list[_LocalCommit]:
    """Commits of one repository inside the window, or raise if git would not answer."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "git", *SAFE_DIRECTORY_FLAGS,
            "-C", str(repo), "log", "--all",
            f"--since=@{since_epoch}", f"--max-count={limit}",
            f"--format=%H{_FIELD_SEP}%ct{_FIELD_SEP}%B{_RECORD_SEP}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as exc:
        # A missing binary is a fact about the IMAGE, not about the repository. Merging those
        # two is what let `git_coupling` report "nothing co-changes" for its entire life.
        raise LocalHistoryUnreadableError(f"could not run git in {repo}: {exc}") from exc
    try:
        async with reaped(proc):
            stdout, _ = await asyncio.wait_for(
                proc.communicate(), timeout=bounded_timeout(_GIT_LOG_TIMEOUT_S),
            )
    except TimeoutError as exc:
        # Not CancelledError: a cancelled activity is not an unreadable history, and turning one
        # into the other reported Temporal's cancellation as a git failure with the wrong cause.
        raise LocalHistoryUnreadableError(f"git log timed out in {repo}") from exc
    if proc.returncode != 0:
        # Includes the empty repository (`git log` exits 128 with no commits). That IS an answer,
        # but not one this call can tell apart from a broken repository, so it travels as "could
        # not enumerate" rather than as "nothing there".
        raise LocalHistoryUnreadableError(f"git log failed in {repo} (rc={proc.returncode})")

    units: list[_LocalCommit] = []
    for record in stdout.decode("utf-8", "replace").split(_RECORD_SEP):
        if not record.strip():
            continue
        parts = record.strip("\n").split(_FIELD_SEP, 2)
        if len(parts) != 3:
            continue
        sha, stamp, message = parts
        lines = message.strip().split("\n")
        title = lines[0].strip()
        body = "\n".join(lines[1:]).strip()
        if not sha or not title:
            continue
        units.append(_LocalCommit(
            provider_mr_id=sha,
            title=title,
            # The title when there is no body: the extractor judges `description`, and a commit
            # whose whole rationale is its subject line must be handed that subject line rather
            # than an empty string it would refuse without ever reading the words.
            description=body or title,
            merge_commit_sha=sha,
            web_url="",
            work_ref=commit_work_ref(repo.name, sha),
            committed_at=int(stamp) if stamp.isdigit() else 0,
        ))
    return units


async def list_local_commits(inp: SeedInput) -> list[_LocalCommit]:
    """Recent commits of a repository that has no forge, newest first.

    The unit of history without a forge is the COMMIT, not the merge. Measured on this install's
    `northwind-dwh` (three git roots under one row, 365-day window): 320 commits, of which 288 pass
    the extractor's rationale gate and several carry ticket references. So this path has a
    consumer before it has an implementation — which is the question the project's own rule says
    to answer by measurement rather than by argument.

    Restricting to merges would have been the obvious symmetry with the forge path and is wrong
    here: 67 of those 320 are merges, and a repository worked without merge requests keeps its
    reasoning in ordinary commit messages.

    Raises `LocalHistoryUnreadableError` rather than returning ``[]`` when nothing could be
    enumerated — see that class.
    """
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from orchestrator_service.config import settings  # noqa: PLC0415

    tree, unreadable = repo_tree(Path(settings.clones_dir), inp.project_id, inp.repo_name)
    if unreadable and not tree.is_dir():
        raise LocalHistoryUnreadableError(unreadable)
    roots = _git_roots(tree)
    if not roots:
        raise LocalHistoryUnreadableError(f"no git repository under {tree}")

    window = inp.window_days if inp.window_days > 0 else SEED_WINDOW_DAYS
    since = int((datetime.now(tz=UTC) - timedelta(days=window)).timestamp())
    # `cap + 1` for the reason the forge listing asks for it: the report can then say something
    # was left out without paying to enumerate the remainder (`HISTORY_TRUNCATED`).
    limit = _cap(inp) + 1

    collected: list[_LocalCommit] = []
    for root in roots:
        collected.extend(await _git_log_units(root, since, limit))
    # Newest first ACROSS roots: the cap must take the most recent work of the repository as a
    # whole, not the most recent of whichever root happened to be walked first.
    collected.sort(key=lambda u: u.committed_at, reverse=True)
    return collected[:limit]


async def seed_knowledge_from_history(
    inp: SeedInput,
    list_mrs: Callable[[SeedInput], Sequence[_Mr]] | Callable[[SeedInput], Any],
    capture: Callable[[SeedInput, _Mr], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Walk the recent merged MRs and offer each one for capture. Never raises.

    ``list_mrs`` and ``capture`` are injected so the sweep's arithmetic — the cap, the skip
    count, the per-unit failure isolation — is testable without a forge or a graph.

    ``capture`` takes the two typed objects rather than a spread of scalars: the step needs
    the forge coordinates (to fetch the review notes) as well as the merge request, and ten
    positional strings is the shape in which one of them eventually goes missing.
    """
    units = history_units_for(inp)
    try:
        history = list_mrs(inp)
        if hasattr(history, "__await__"):
            history = await history  # type: ignore[misc]
        mrs = list(history or [])
    except Exception as exc:
        logger.warning(
            "Knowledge seed skipped for project %s: could not list %s: %s",
            inp.project_id, units, exc,
        )
        # No HISTORY_TRUNCATED key: this run enumerated nothing, so "did the cap cut the
        # history short?" has no answer. A `False` here would be the run asserting complete
        # coverage on the strength of a listing it never received.
        return {
            "captured": 0, "failed": 0,
            HISTORY_READ: False,
            "reason": f"could not list {units}: {exc}",
        }

    if not mrs:
        # The listing answered — the forge on one road, the clone on the other — and the
        # answer was "nothing". This repository IS covered, and the reason below is
        # informative rather than a fault; see HISTORY_READ.
        return {
            "captured": 0, "failed": 0,
            HISTORY_READ: True,
            HISTORY_TRUNCATED: False,
            "reason": f"the repository has no {units} in the seed window",
        }

    cap = _cap(inp)
    # `>` and not `>=`: the listing asked for `cap + 1`, so a run that got exactly `cap` rows saw
    # the whole history. One extra row is the only evidence of truncation this path can obtain,
    # and it is evidence of the FACT, never of the size.
    truncated = len(mrs) > cap
    captured = 0
    already = 0
    repaired_entries = 0
    repaired_links = 0
    failed = 0
    for mr in mrs[:cap]:
        try:
            result = await capture(inp, mr)
        except Exception as exc:
            # Per-unit isolation: one bad MR must not cost the rest of the history.
            logger.warning(
                "Knowledge seed failed on %s for project %s: %s",
                _work_ref(mr), inp.project_id, exc,
            )
            failed += 1
            continue
        if result.get("captured"):
            captured += 1
        elif result.get("already_captured"):
            already += 1
            repaired_links += int(result.get("anchored_now") or 0)
            if result.get("anchored_now"):
                repaired_entries += 1

    report = {
        HISTORY_READ: True,
        "captured": captured,
        # Separate from `captured` on purpose: a re-run writes nothing, and reporting its
        # skips as captures would make the second run indistinguishable from the first.
        "already_captured": already,
        # Of the skipped ones, how many were not skipped at all but REPAIRED — an anchorless
        # draft given anchors from the clone. Reported separately because "already captured"
        # and "already captured, and now finally deliverable" are different news.
        "repaired_entries": repaired_entries,
        "repaired_links": repaired_links,
        "failed": failed,
        # Named rather than implied: whoever reads this must be able to tell a complete sweep
        # from a truncated one. A flag, because how MUCH was left out cannot be measured from a
        # listing that deliberately asked for one row past the cap -- see HISTORY_TRUNCATED.
        HISTORY_TRUNCATED: truncated,
    }
    logger.info("Knowledge seed for project %s: %s", inp.project_id, report)
    return report


# ---------------------------------------------------------------------------
# The real forge listing and the activity Temporal registers
# ---------------------------------------------------------------------------


async def _list_merged_mrs(inp: SeedInput) -> list[Any]:
    """Recent merged MRs for this repository, newest first as the forge returns them."""
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from ai_council_proto.ai_council.common.v1 import Timestamp  # noqa: PLC0415
    from ai_council_proto.ai_council.forge.v1 import (  # noqa: PLC0415
        ForgeServiceStub,
        ListMergedMRsRequest,
    )
    from ai_council_shared.grpc_client import (  # noqa: PLC0415
        close_channel_safely,
        create_stub,
    )

    from orchestrator_service.config import settings  # noqa: PLC0415

    # A `Timestamp` message, not an ISO string — pyright caught the difference.
    window = inp.window_days if inp.window_days > 0 else SEED_WINDOW_DAYS
    cutoff = datetime.now(tz=UTC) - timedelta(days=window)
    since = Timestamp(seconds=int(cutoff.timestamp()), nanos=0)
    stub, channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    try:
        # `list_merged_m_rs`, not `list_merged_mrs`: betterproto splits CamelCase at EVERY
        # capital, so `ListMergedMRs` becomes `list_merged_m_rs`. A documented gotcha in this
        # repo, and pyright is what catches it — the attribute error would otherwise surface
        # only when the activity first ran against a real forge.
        resp = await stub.list_merged_m_rs(
            ListMergedMRsRequest(
                user_id=inp.user_id,
                provider=inp.provider,
                provider_repo_id=inp.provider_repo_id,
                since=since,
                # Ask for one more than the cap so the report can say honestly that
                # something was left out, rather than guessing from a full page.
                limit=_cap(inp) + 1,
            ),
        )
    finally:
        await close_channel_safely(channel)
    return list(resp.mrs or [])


async def _list_mr_notes(inp: SeedInput, provider_mr_id: str) -> list[str]:
    """The review discussion on one merge request. Best-effort, never raises.

    The seed shipped without this and it nearly made the feature pointless. The forward
    trigger fetches notes because **review discussion is rationale, and often the only
    rationale** — plenty of merges carry a one-line description with the actual reasoning in
    the comments. Seeding without them meant the gate saw a title and a stub description, so
    a year of real history yielded two drafts.

    One extra forge round-trip per merge request, inside the same thirty-minute budget. That
    is the price of the seed firing at all.
    """
    from ai_council_proto.ai_council.forge.v1 import (  # noqa: PLC0415
        ForgeServiceStub,
        ListMrNotesRequest,
    )
    from ai_council_shared.grpc_client import (  # noqa: PLC0415
        close_channel_safely,
        create_stub,
    )

    from orchestrator_service.config import settings  # noqa: PLC0415

    if not provider_mr_id:
        return []
    stub, channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    try:
        resp = await stub.list_mr_notes(
            ListMrNotesRequest(
                user_id=inp.user_id,
                provider=inp.provider,
                provider_repo_id=inp.provider_repo_id,
                provider_mr_id=provider_mr_id,
            ),
        )
    except Exception as exc:
        # A weaker draft, not a failed capture — the same contract the diff fetch has.
        logger.info(
            "No MR notes for %s on project %s (%s)",
            provider_mr_id, inp.project_id, exc,
        )
        return []
    finally:
        await close_channel_safely(channel)
    return [
        body for n in (resp.notes or [])
        if (body := str(getattr(n, "body", "") or "").strip())
    ]


async def _capture_one(inp: SeedInput, mr: _Mr) -> dict[str, Any]:
    """Write one seeded draft, delegating the gate to the shared extractor.

    Two typed objects rather than a spread of scalars: this step needs the forge coordinates
    as well as the merge request, and a renamed field must be a type error rather than a
    silently missing argument.
    """
    from ai_council_shared.work_extractor import (  # noqa: PLC0415
        WorkUnit,
        build_draft_proposal,
        extract_ticket_refs,
    )

    from orchestrator_service.activities.capture_task_knowledge import (  # noqa: PLC0415
        _write_provisional_entry,
    )
    from orchestrator_service.activities.ticket_lookup import (  # noqa: PLC0415
        resolve_ticket_material,
    )

    title = str(getattr(mr, "title", "") or "")
    description = str(getattr(mr, "description", "") or "")
    work_ref = _work_ref(mr)
    provider_mr_id = str(getattr(mr, "provider_mr_id", "") or "")

    merge_sha = str(getattr(mr, "merge_commit_sha", "") or "")
    seeded_files = await _files_from_local_clone(
        inp.project_id, inp.repo_name, merge_sha,
    )

    discussion = await _list_mr_notes(inp, provider_mr_id)
    # AF-4: the extractor's declared "linked tickets" input, finally filled. Resolved against
    # the project's own synced projection, so a reference nothing answers to contributes
    # nothing — see `ticket_lookup` on why the bare reference must not count.
    resolved = await resolve_ticket_material(
        inp.project_id, extract_ticket_refs(title, description),
    )

    unit = WorkUnit(
        source="seed",
        identifier=work_ref,
        title=title,
        description=description,
        # The forge API carries no diff, but the clone on disk does — see
        # `_files_from_local_clone`. When it answers, the seeded entry gets real anchors
        # instead of none; when it cannot, `files_known=False` still says "nobody could tell
        # me", which is different from "the change touched nothing". Without that distinction
        # the gate refused every seeded unit and the whole seed was a permanent no-op.
        changed_files=seeded_files or [],
        files_known=bool(seeded_files),
        commit_sha=merge_sha,
        discussion=discussion,
        tickets=list(resolved.material),
    )
    proposal = build_draft_proposal(unit)
    if proposal is None:
        return {"captured": False}
    written = await _write_provisional_entry(
        project_id=inp.project_id,
        title=proposal["title"],
        content=(
            f"{proposal['rationale']}\n\n"
            f"Seeded from {proposal['work_ref']} at commit {proposal['commit_sha']}."
        ),
        provisional=True,
        provenance_source="seed",
        cited_files=proposal["cited_files"],
        work_ref=proposal["work_ref"],
        ticket_refs=resolved.external_ids,
    )
    if written.get("already_captured"):
        # `anchored_now` travels. A taken slot no longer means "nothing happened": if the
        # draft was anchorless and the clone answered, it has just been given anchors and
        # linked. Dropping the number here would leave a person who pressed the recovery
        # button reading "already captured" for ten entries that were repaired under it —
        # the same defect as a computed signal nobody renders, one hop up. (Found by 0d,
        # who ran the seam and saw the response say nothing.)
        return {
            "captured": False,
            "already_captured": True,
            "anchored_now": int(written.get("anchored_now") or 0),
        }
    return {"captured": True}


#: Providers whose merge requests this product can enumerate.
#:
#: There is a SECOND half of this question, and it lives in another service:
#: `StateRepository.list_repositories_to_seed` decides which rows the sweep is handed at all.
#: They are not one definition — a service may not import another's code — so they are
#: cross-referenced instead, and the pair has a failure mode worth naming: if the selection
#: admits a row this predicate then routes to a listing that cannot answer, the journal fills
#: with refusals; if the selection withholds a row this predicate could have walked, the
#: repository is simply never seeded and nothing anywhere says so. The second is the quiet one.
FORGE_PROVIDERS = FORGE_PROVIDER_KEYS


def can_list_merge_requests(inp: SeedInput) -> bool:
    """Whether this repository's history is reachable as merge requests.

    Both halves are required and neither implies the other: a row can name a forge provider and
    still carry no `provider_repo_id` (a local repository whose origin was matched to an
    installation but never resolved to a numeric id), and a row with an id but no forge provider
    is a `local://` row that once had one.
    """
    return inp.provider in FORGE_PROVIDERS and bool(inp.provider_repo_id)


def history_lister_for(inp: SeedInput) -> Callable[[SeedInput], Any]:
    """The listing that can actually enumerate THIS repository's history.

    Not a preference and not a fallback ladder: the two listers answer the same question about
    different worlds, and picking the wrong one produces a confident empty answer rather than an
    error. A forge repository walked as a local clone would be seeded from whatever branch tips
    the clone happens to hold; a local repository asked for merge requests gets a refusal from
    forge-service that reads, in the journal, exactly like a repository with no history.
    """
    if can_list_merge_requests(inp):
        return _list_merged_mrs
    return list_local_commits


def history_units_for(inp: SeedInput) -> str:
    """What THIS repository's history is made of, in the words the journal must use.

    It exists because the walk below is road-neutral — its listing is injected — so it cannot
    ask what it enumerated, and a hard-coded noun there is a claim about a road nobody took.
    Measured on the first live fire of the commit road (2026-08-27): eight `provider='local'`
    runs journalled `could not list merged MRs: no directory at /clones/…`, naming a forge that
    was never contacted.

    Derived from `can_list_merge_requests` — the SAME predicate `history_lister_for` reads, not
    a second copy of the decision — so the noun and the listing cannot disagree about a row.
    """
    return "merged merge requests" if can_list_merge_requests(inp) else "commits"


@activity.defn
async def seed_knowledge_from_history_activity(inp: SeedInput) -> dict[str, Any]:
    """Activity wrapper binding the real listing and write to the pure sweep.

    Which listing is a property of the REPOSITORY, not of the caller — see `history_lister_for`.
    """
    return await seed_knowledge_from_history(
        inp, list_mrs=history_lister_for(inp), capture=_capture_one,
    )
