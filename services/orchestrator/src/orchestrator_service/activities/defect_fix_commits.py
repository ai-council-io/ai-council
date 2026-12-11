"""Which commits on the reader's line say they fix one of the named defects (ADR-234 decision 5, DF-7.5).

The link between a defect and the commit that fixed it is COMPUTED here, from git, on every read: nothing is
written into the knowledge entry and nothing is stored anywhere else. A commit that says ``Fixes <short id>`` is
its author's claim, so the answer only PROPOSES closing — `update_defect(fixed)` still needs evidence.

## What it reads, per repository of the project

The reader's line, as the knowledge reads take it (ADR-233): the reader's BRANCH when Council's clone has it; else
the reader's BASE (``merge-base HEAD <default branch>``, measured by the hook) when the clone holds that commit — a
branch nobody pushed is not in the clone, and its base is the last commit of it Council can see; else the
repository's default branch. ``*`` reads every branch. Each repository says which of these it searched, so a
fix commit that is only on an unpushed branch is reported as not searched, never as absent.

## What it does not see

- Commits that are not in Council's clone: an unpushed branch past its base, and history a shallow clone cut off.
  A shallow clone is reported as such, and an empty answer from it is not "no commit fixes this".
- A defect named without the phrase `ai_council_shared.defect_fix_commits.FIX_PHRASE` reads.
- Whether the named commit really fixed anything: that is what the evidence on `fixed` is for.
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ai_council_shared.defect_fix_commits import (
    FIX_COMMITS_ACTIVITY_SECONDS,
    FIX_COMMITS_GIT_SECONDS,
    FIX_COMMITS_MAX,
    FIX_SUBJECT_MAX,
    GIT_GREP,
    defects_named_fixed,
)
from ai_council_shared.git_branches.clones import repo_tree
from ai_council_shared.git_branches.refs import list_branches
from ai_council_shared.git_branches.runner import is_shallow_clone, rev_parse, spawn_git
from ai_council_shared.grpc_client import deadline_for_budget
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout
from temporalio import activity

from orchestrator_service.activities.sync_branches import RepoToSync, _resolve_repos
from orchestrator_service.config import settings

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence

logger = logging.getLogger(__name__)

#: The reader asked for every branch rather than its own line.
EVERY_BRANCH = "*"

#: The reader's base is a commit sha measured by its hook; anything else (a ref name, a value that git would read as an
#: option) is not handed to git.
_SHA = re.compile(r"[0-9a-f]{7,40}")

_RECORD = "\x1e"
_FIELD = "\x1f"


@dataclass(frozen=True)
class LineRevision:
    """What one repository's search reads: the revisions handed to ``git log``, and how to say it to a person.
    ``revs`` empty means nothing could be searched, and ``reason`` says why."""

    revs: tuple[str, ...] = ()
    searched: str = ""
    reason: str = ""


@dataclass(frozen=True)
class FixCommit:
    """One commit whose message says it fixes at least one of the defects asked about."""

    repo_id: str
    sha: str
    subject: str
    defect_ids: list[str]


@dataclass
class RepoScan:
    """What was searched in one repository, and why not when it was not."""

    repo_id: str
    repo_name: str
    searched: str = ""
    shallow: bool = False
    reason: str = ""
    commits: list[FixCommit] = field(default_factory=list)


@activity.defn
async def find_defect_fix_commits(
    project_id: str, branch: str, base: str, defect_ids: list[str],
) -> dict[str, Any]:
    """Every commit on the reader's line, in every repository of the project, whose message says it fixes one of
    ``defect_ids``.

    A plain dict rather than a dataclass, for the reason `resolve_review_bases` gives: a result type whose module the
    workflow does not import fails to resolve inside Temporal's sandbox, silently. Never raises on what git or the
    clone answered — each repository carries its own reason — and a project that is gone is the answer's
    ``problem``.
    """
    wanted = {i.strip().lower() for i in defect_ids if i.strip()}
    # `_resolve_repos` rather than the `resolve_repos_to_sync` activity: it takes the deadline of the caller's budget.
    repos = await _resolve_repos(project_id, "", deadline=deadline_for_budget(FIX_COMMITS_ACTIVITY_SECONDS))
    scans = [await scan_repository(project_id, repo, branch, base, wanted) for repo in repos.repos] if wanted else []
    commits = [asdict(c) for s in scans for c in s.commits]
    return {
        "problem": repos.problem,
        "repositories": [{k: v for k, v in asdict(s).items() if k != "commits"} for s in scans],
        "commits": commits[:FIX_COMMITS_MAX],
        "cut": len(commits) > FIX_COMMITS_MAX,
    }


async def scan_repository(
    project_id: str, repo: RepoToSync, branch: str, base: str, wanted: Collection[str],
) -> RepoScan:
    """One repository: where its clone is, which revision stands for the reader's line there, and the search."""
    scan = RepoScan(repo_id=repo.repo_id, repo_name=repo.name)
    repo_dir, unreadable = repo_tree(Path(settings.clones_dir), project_id, repo.name)
    if unreadable:
        scan.reason = f"Council's clone of {repo.name} cannot be read: {unreadable}"
        return scan
    line = await line_revision(repo_dir, branch, base, repo.default_branch)
    scan.searched, scan.reason = line.searched, line.reason
    if not line.revs:
        return scan
    scan.shallow = await is_shallow_clone(repo_dir)
    commits, why = await commits_fixing(repo_dir, line.revs, wanted)
    scan.reason = why
    scan.commits = [FixCommit(repo.repo_id, sha, subject, ids) for sha, subject, ids in commits]
    return scan


async def line_revision(repo_dir: Path, branch: str, base: str, default_branch: str) -> LineRevision:
    """The revision that stands for the reader's line in this clone (see the module docstring for the order)."""
    if branch == EVERY_BRANCH:
        return LineRevision(("--all",), "every branch")
    report = await list_branches(repo_dir)
    if report.unreadable_reason:
        return LineRevision(reason=f"git could not list the branches: {report.unreadable_reason}")
    tips = {ref.name: ref.tip_sha for ref in report.refs}
    if branch and branch in tips:
        return LineRevision((tips[branch],), f"branch {branch}")
    missing = f"branch {branch} is not in Council's clone" if branch else "no branch was measured for the reader"
    if _SHA.fullmatch(base):
        sha, _why = await rev_parse(repo_dir, base)
        if sha:
            return LineRevision((sha,), f"your base {base[:12]} ({missing})")
    if default_branch in tips:
        return LineRevision((tips[default_branch],), f"the default branch {default_branch} ({missing})")
    return LineRevision(reason=f"{missing}, and neither is the default branch {default_branch}")


async def commits_fixing(
    repo_dir: Path, revs: Sequence[str], wanted: Collection[str],
) -> tuple[list[tuple[str, str, list[str]]], str]:
    """``(sha, subject, ids)`` for each commit reachable from ``revs`` whose message says it fixes one of ``wanted``,
    newest first — or nothing and why git could not say."""
    proc = await spawn_git(
        "-C", str(repo_dir), "log", "--no-color", "-E", "-i", f"--grep={GIT_GREP}",
        f"--format=%H{_FIELD}%s{_FIELD}%B{_RECORD}", *revs, "--",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    async with reaped(proc):
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=bounded_timeout(FIX_COMMITS_GIT_SECONDS))
        except TimeoutError:
            return [], f"git log did not finish in {FIX_COMMITS_GIT_SECONDS} s"
    if proc.returncode:
        said = err.decode("utf-8", "replace").strip() or f"exit {proc.returncode}"
        return [], f"git log failed: {said}"
    return parse_log(out.decode("utf-8", "replace"), wanted), ""


def parse_log(out: str, wanted: Collection[str]) -> list[tuple[str, str, list[str]]]:
    """The records ``commits_fixing`` asked git for, kept when their message names one of ``wanted``."""
    found: list[tuple[str, str, list[str]]] = []
    for record in out.split(_RECORD):
        parts = record.strip("\n").split(_FIELD, 2)
        if len(parts) != 3:
            continue
        sha, subject, message = parts
        subject = subject[:FIX_SUBJECT_MAX]
        ids = sorted(defects_named_fixed(message) & set(wanted))
        if ids:
            found.append((sha, subject, ids))
    return found
