"""The tree a sighted reviewer stands in: one commit, written out plainly, held for one run.

**What this does NOT do**, first, because every one of these is a choice a reader
could otherwise take for an omission:

* It is not a git worktree and holds no ``.git``. Nothing needs one: the reviewer's
  tools are Read, Grep and Glob (`agent_job_contract.REVIEW_ALLOWED_TOOLS`) and
  none of them runs git. The DIFF is still read out of the review clone
  (`review_material`) by the worker — this tree exists only to be READ.
* It is not shared between runs. Each run gets its own tree, named after the run.
  Two runs at one commit pay for two checkouts (about a second for this repository,
  measured below) instead of sharing one, because sharing needs a lock or a
  reference count, and a mistake in either removes a tree a reviewer is standing in.
* It does not apply a caller's diff. On the pre-commit road (source I5) the tree is
  the commit the diff APPLIES TO, and the prompt says the change is not in it.
* It writes no symbolic links. A reviewed repository can hold a link to anything,
  and the reviewer runs on the HOST: a link to ``~/.ssh/id_ed25519`` in a merge
  request would otherwise be read into the model's context on request of the diff
  it is judging. ``core.symlinks=false`` writes each link as a small file holding
  its target's path, which keeps what the link SAYS and drops what it reaches.
* It does not observe a live reviewer. What protects a tree in use is a HOLD sized
  by the run that asked for it (`review_run_budget_seconds`), the same arithmetic
  that stands in for a liveness oracle in the material sweep. A run that KNOWS it is
  done may release its own tree at once (`release_checkout`) — the knowledge review
  does, since each of its runs stands a whole commit up for minutes of reading; the
  code review keeps its tree across the executions of one run and lets the hold end it.

## Why it exists

Measured 2026-09-22 on the live stand, every review material root (5 of 5): ``.git``
and nothing else, because `ensure_material` fetches and checks nothing out. The
sighted reviewer's cwd was that root, and its prompt said "the function, the class
and the module it lives in are on disk beside you". A live review the same day
raised a finding about a key a reader "plausibly" drops — one Grep of the reader
would have settled it, and there was nothing to grep.

## Layout

    <clones>/review-checkouts/<project>/<repo>/<name>/                 the tree
    <clones>/review-checkouts/<project>/<repo>/<name>.hold             mtime = held until
    <clones>/review-checkouts/<project>/<repo>/.incoming-<name>[.index] being written

A SIBLING area of the material, never inside a material root: that root is a git
repository whose ``.git`` is the clock its sweep reads, and a tree inside it would
sit in its working copy.

## The order that makes a reclaim safe without a lock

The hold is written BEFORE the tree is renamed into place and removed AFTER the
tree is deleted. So at every instant a tree exists only while its hold does, and
"a tree with no hold" can only mean a run that is gone — the reclaim removes it on
sight. The tree appears by one ``rename`` of a finished staging copy, so a reader
never meets half a tree.

## Measured, with the probe

2026-09-22, inside the orchestrator container, this repository at ``b0675998``::

    GIT_INDEX_FILE=<abs>/x.index git -C <material root> read-tree <sha>
    GIT_INDEX_FILE=<abs>/x.index git -C <material root> checkout-index -a -f --prefix=<abs>/x/
    -> 1 s wall clock, 3 925 files, material root still holds only .git

The index path must be ABSOLUTE: git resolves a relative ``GIT_INDEX_FILE`` against
its ``-C`` directory, and the first run of that probe wrote ``.index`` into the
material root. And ``--prefix`` must never be empty: the same probe, its temp
directory unset by a failed ``mktemp``, wrote the whole checkout into ``/`` of the
container. Both are why every path here is composed from the areas, contained, and
resolved before git sees it.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from pathlib import Path
from typing import Final

from ai_council_shared.git_branches.runner import spawn_git
from ai_council_shared.staging import StagingArea
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout

logger = logging.getLogger(__name__)

#: The cap on each of the two git commands that write a tree. Local disk and no
#: network, so far below the fetch budget: the measured case is one second, and a
#: repository a hundred times larger still fits with room to spare.
#:
#: PUBLIC because the Temporal activity that runs this derives its own
#: ``start_to_close`` from it — two literals are two caps, and they drift.
REVIEW_CHECKOUT_TIMEOUT_SECONDS: Final[float] = 180.0

#: How many segments address ONE run's tree under the area: ``<project>/<repo>/<name>``,
#: the layout above. A shorter address names a directory holding every run's tree of the
#: repository, a longer one a directory inside a tree — both exist, both stay inside the
#: area, and neither is where a reviewer may stand. The worker refuses any other depth.
CHECKOUT_DEPTH: Final[int] = 3

#: The file beside a tree whose mtime is the moment its hold ends.
HOLD_SUFFIX: Final[str] = ".hold"

#: What a tree is called while it is being written, and its private index.
#: Leading dot on purpose: a run's own name may not start with one, so no request
#: can address a staging copy as if it were a tree.
INCOMING_PREFIX: Final[str] = ".incoming-"

_INDEX_SUFFIX: Final[str] = ".index"

#: A commit, spelled as git spells a full object id (sha1 or sha256). Refused in
#: any other shape BEFORE git sees it: `read-tree` takes options, and a caller's
#: base sha reaches here on the pre-commit road — ``--index-output=<path>`` is a
#: write anywhere the orchestrator can write, not a commit.
_COMMIT: Final = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")

#: One path segment: a run id, a project id, a repository id. No separators, no
#: climb, and no leading dot (reserved for the staging copies above).
_SEGMENT: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def stale_writer_horizon_seconds() -> float:
    """How old a staging copy must be before no writer can still be filling it.

    Two commands, each capped at the timeout — a copy older than both together has
    no live writer, because the activity writing it ended when its commands did.
    """
    return 2 * REVIEW_CHECKOUT_TIMEOUT_SECONDS


async def stand_up_checkout(
    material: StagingArea,
    checkouts: StagingArea,
    project_id: str,
    repo_id: str,
    *,
    sha: str,
    name: str,
    hold_seconds: float,
    now: float | None = None,
) -> str:
    """Write *sha* out as the tree run *name* stands in. Returns a REASON, or ``""``.

    Never raises: this sits in front of a review, and every failure is a sentence
    the run reports rather than an exception that would lose it. An EMPTY reason
    means the tree stands and is held until ``now + hold_seconds`` at the least.

    Idempotent for one run: a retry that finds its tree keeps it — re-writing would
    pull files out from under a reviewer already reading them — and only ever
    lengthens its hold.

    Expired trees of the same repository are reclaimed on the way in. A busy
    repository is reviewed far more often than the hourly sweep runs, and each run
    writes a whole tree, so the run that adds one removes the ones whose runs are
    over: disk is bounded by LIVE runs rather than by the sweep's schedule.
    """
    refusal = _request_refusal(
        project_id, repo_id, sha=sha, name=name, hold_seconds=hold_seconds,
    )
    if refusal:
        return refusal
    clock = time.time() if now is None else now

    repo_dir = material.contain(material.path(project_id, repo_id))
    if repo_dir is None or not (repo_dir / ".git").is_dir():
        return (
            f"there is no review clone of this repository at "
            f"{material.path(project_id, repo_id)} to write the reviewer's tree from"
        )
    home = checkouts.contain(checkouts.path(project_id, repo_id))
    if home is None:
        return (
            f"the reviewer's checkout directory for {project_id}/{repo_id} resolves "
            f"outside {checkouts.root}"
        )

    tree = home / name
    hold = home / f"{name}{HOLD_SUFFIX}"
    until = clock + hold_seconds
    _reclaim_home(checkouts, home, now=clock, keep=name)

    if tree.is_dir():
        _hold_until(hold, until)
        return ""

    incoming = home / f"{INCOMING_PREFIX}{name}"
    index = home / f"{INCOMING_PREFIX}{name}{_INDEX_SUFFIX}"
    # A previous attempt of THIS run left these behind; nothing else can own a
    # name built from this run's id.
    checkouts.remove(incoming)
    checkouts.remove(index)
    try:
        incoming.mkdir(parents=True)
    except OSError as exc:
        return f"could not create the reviewer's checkout under {home}: {exc}"
    _hold_until(hold, until)

    reason = await _write_tree(repo_dir, sha=sha, into=incoming, index=index)
    index.unlink(missing_ok=True)
    if reason:
        checkouts.remove(incoming)
        hold.unlink(missing_ok=True)
        return reason

    try:
        incoming.rename(tree)
    except OSError as exc:
        checkouts.remove(incoming)
        if tree.is_dir():
            # Another attempt of this run finished first; its tree is the same
            # commit, so this one's copy is simply redundant.
            return ""
        hold.unlink(missing_ok=True)
        return f"could not move the reviewer's checkout into place at {tree}: {exc}"
    logger.info(
        "review checkout %s stands at %s, held for %.0fs", tree, sha[:12], hold_seconds,
    )
    return ""


def reclaim_expired_checkouts(checkouts: StagingArea, *, now: float | None = None) -> int:
    """Remove every tree whose hold has ended, across the whole area. Returns the count.

    What the hourly material sweep calls, for the repositories nobody reviews any
    more; a busy repository is kept tidy by `stand_up_checkout` itself. Empty
    per-repository and per-project directories are pruned after.
    """
    clock = time.time() if now is None else now
    root = checkouts.root
    if not root.is_dir():
        return 0
    removed = 0
    for home in sorted(root.glob("*/*")):
        if home.is_symlink() or not home.is_dir():
            continue
        contained = checkouts.contain(home)
        if contained is None:
            continue
        removed += _reclaim_home(checkouts, contained, now=clock)
    _prune_empty(root)
    return removed


def release_checkout(checkouts: StagingArea, project_id: str, repo_id: str, name: str) -> bool:
    """Remove run *name*'s tree and then its hold, now. ``False`` means REFUSED.

    For a run that is done with its tree: the hold exists to protect a reader nobody can
    observe, and the run that asked for the tree is the one party that knows its reader has
    finished. Tree first, hold after — the order every reclaim rests on, so a tree never
    stands without its hold. A tree that is not there is success, as in `StagingArea.remove`.
    Refused, touching nothing: an address that is not ONE run's tree — a segment that is
    empty, climbs, or starts with the dot reserved for staging copies.
    """
    if not all(_SEGMENT.fullmatch(segment or "") for segment in (project_id, repo_id, name)):
        return False
    tree = checkouts.contain(checkouts.path(project_id, repo_id, name))
    if tree is None or not checkouts.remove(tree):
        return False
    (tree.parent / f"{name}{HOLD_SUFFIX}").unlink(missing_ok=True)
    return True


def _request_refusal(
    project_id: str, repo_id: str, *, sha: str, name: str, hold_seconds: float,
) -> str:
    """Why this request cannot be honoured as asked, or ``""``. Decided before
    anything is written, so a refusal leaves the volume exactly as it found it."""
    for label, segment in (
        ("project id", project_id), ("repository id", repo_id), ("run name", name),
    ):
        if not _SEGMENT.fullmatch(segment):
            return (
                f"the reviewer's checkout was asked for with the {label} {segment!r}, "
                f"which is not one plain path segment"
            )
    if not _COMMIT.fullmatch(sha):
        return (
            f"the reviewer's checkout was asked for at {sha!r}, which is not a commit "
            f"id — a checkout is written from a commit, never from a name or an option"
        )
    if hold_seconds <= 0:
        return (
            f"the reviewer's checkout was asked to be held for {hold_seconds}s, so it "
            f"would be reclaimable before anyone could read it"
        )
    return ""


async def _write_tree(repo_dir: Path, *, sha: str, into: Path, index: Path) -> str:
    """``read-tree`` into a PRIVATE index, then ``checkout-index`` into *into*.

    A private index because the clone's own is shared by every run reading that
    repository; the two commands never touch it, and neither writes anything else
    under the clone. Both paths are absolute by construction (they come from a
    resolved area), which is what keeps git from resolving them against the clone.
    """
    if not into.is_absolute() or not index.is_absolute():
        return f"refusing to write a checkout through a relative path ({into}, {index})"
    env = dict(os.environ)
    env["GIT_INDEX_FILE"] = str(index)
    rc, stderr = await _git(repo_dir, "read-tree", sha, env=env)
    if rc != 0:
        return f"git could not read commit {sha} in the review clone: {stderr}"
    rc, stderr = await _git(
        repo_dir, "checkout-index", "--all", "--force", f"--prefix={into}{os.sep}",
        env=env,
    )
    if rc != 0:
        return f"git could not write commit {sha} out for the reviewer: {stderr}"
    return ""


async def _git(repo_dir: Path, *args: str, env: dict[str, str]) -> tuple[int, str]:
    """One git command on the checkout budget. Returns ``(rc, stderr)``.

    Through `spawn_git`, the single site every Council-side git process starts
    from, so the safe-directory flags travel without this module having to know
    them. ``core.symlinks=false`` rides every command: see the module docstring.
    """
    try:
        proc = await spawn_git(
            "-C", str(repo_dir), "-c", "core.symlinks=false", *args,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            env=env,
        )
    except OSError as exc:
        return 127, f"git is not runnable: {exc}"
    budget = bounded_timeout(REVIEW_CHECKOUT_TIMEOUT_SECONDS)
    async with reaped(proc):
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=budget)
        except TimeoutError:
            return 124, f"git {args[0] if args else ''} timed out after {budget:.0f}s"
    return proc.returncode or 0, stderr.decode("utf-8", "replace").strip()


def _hold_until(hold: Path, until: float) -> None:
    """Make *hold* end no earlier than *until* — a hold is only ever lengthened."""
    current = _mtime(hold)
    if current is not None and current >= until:
        return
    hold.touch()
    os.utime(hold, (until, until))


def _mtime(path: Path) -> float | None:
    try:
        return path.lstat().st_mtime
    except OSError:
        return None


def _reclaim_home(
    checkouts: StagingArea, home: Path, *, now: float, keep: str = "",
) -> int:
    """Reclaim one repository's expired trees and dead staging copies. Returns the
    number of TREES removed.

    Tree first, hold after — the order the module docstring rests on. ``keep`` is
    the run standing up right now: its own tree and staging copy are never judged
    here, whatever the clock says.
    """
    try:
        entries = sorted(home.iterdir())
    except OSError:
        return 0
    own = {keep, f"{INCOMING_PREFIX}{keep}", f"{INCOMING_PREFIX}{keep}{_INDEX_SUFFIX}"}
    held: dict[str, float | None] = {
        entry.name[: -len(HOLD_SUFFIX)]: _mtime(entry)
        for entry in entries
        if entry.name.endswith(HOLD_SUFFIX) and not entry.name.startswith(INCOMING_PREFIX)
    }
    dead_writer = now - stale_writer_horizon_seconds()
    removed = 0
    for entry in entries:
        if keep and entry.name in own:
            continue
        if entry.name.startswith(INCOMING_PREFIX):
            written = _mtime(entry)
            if written is not None and written < dead_writer:
                checkouts.remove(entry)
            continue
        if entry.name.endswith(HOLD_SUFFIX):
            continue
        if entry.is_symlink() or not entry.is_dir():
            continue
        until = held.get(entry.name)
        if until is not None and until >= now:
            continue
        if checkouts.remove(entry):
            removed += 1
        (home / f"{entry.name}{HOLD_SUFFIX}").unlink(missing_ok=True)
    # A hold whose tree is gone and whose time is up: a crash between the two
    # deletions above, or a failed write that could not clean up after itself.
    for tree_name, until in held.items():
        if (keep and tree_name == keep) or (home / tree_name).exists():
            continue
        if until is None or until < now:
            (home / f"{tree_name}{HOLD_SUFFIX}").unlink(missing_ok=True)
    return removed


def _prune_empty(root: Path) -> None:
    """Drop per-repository and per-project directories left holding nothing.

    ``rmdir`` refuses a non-empty directory, so a run that is writing into one
    right now keeps it — the race costs nothing but the attempt, and the writer
    re-creates its parents (`mkdir(parents=True)`).
    """
    for project in sorted(root.iterdir()):
        if project.is_symlink() or not project.is_dir():
            continue
        for home in sorted(project.iterdir()):
            if home.is_symlink() or not home.is_dir():
                continue
            try:
                home.rmdir()
            except OSError:
                continue
        try:
            project.rmdir()
        except OSError:
            continue


__all__ = [
    "HOLD_SUFFIX",
    "INCOMING_PREFIX",
    "REVIEW_CHECKOUT_TIMEOUT_SECONDS",
    "reclaim_expired_checkouts",
    "stale_writer_horizon_seconds",
    "stand_up_checkout",
]
