"""Which local commits are not yet on the remote, and what they touched.

Two questions the workspace asks about a task branch, both answered here so
``handlers/get_diff.py`` stays a diff handler:

1. **How many commits are unpublished, and MEASURED AGAINST WHAT?**
2. **Which commits exist on this branch, and which files did each touch?**

## What this module does NOT do

It does not tell you whether a commit reached the FORGE — only whether it is
reachable from the local remote-tracking ref, which is a cache of what the
forge said last time git talked to it. A commit pushed from another machine
reads as unpushed here until a fetch. That is the honest limit of anything
computed inside one clone, and it is why the basis travels with the count.

## Why ``@{upstream}`` alone is not enough — measured, 2026-08-26

The obvious implementation, ``git rev-list --count @{upstream}..HEAD``, was the
implementation, and it reported ``-1`` — "unknown" — on every task that created
its own branch. Two facts compose:

* ``handlers/clone_repo.py`` makes a new task branch with ``clone --branch=<base>``
  then ``checkout -b <branch>``. Branching from a LOCAL branch never writes
  ``branch.<name>.merge``, so there is no upstream.
* ``handlers/push.py`` pushes without ``-u``, so the first push does not write it
  either. It writes ``refs/remotes/origin/<branch>`` and nothing else.

Probe, on a scratch repo, all three stages::

    checkout -b feature/x        merge:(none)  rev-list @{u}..HEAD -> rc=128
    after one commit                           rev-list @{u}..HEAD -> rc=128
    after push WITHOUT -u        merge:(none)  rev-list @{u}..HEAD -> rc=128
      control: origin/feature/x..HEAD -> 0, rc=0   <- countable all along

The control line is the point: the count was always available through the
explicit ref. The basis was wrong, not the question. A branch cloned directly
(``clone --branch=<existing>``) DOES get an upstream, which is why the defect
looked intermittent rather than total.
"""
from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_proto.ai_council.agent.v1 import DiffFileEntry, LocalCommit

__all__ = [
    "BASIS_BRANCH_ABSENT",
    "BASIS_MIXED",
    "BASIS_REMOTE_REF",
    "BASIS_UNKNOWN",
    "BASIS_UPSTREAM",
    "COMMIT_SHA_RE",
    "MAX_COMMITS",
    "MAX_FILES_PER_COMMIT",
    "UnpushedRange",
    "combine_basis",
    "iter_name_status_z",
    "iter_numstat_z",
    "list_local_commits",
    "resolve_unpushed",
]

# The branch tracks a remote; ``@{upstream}`` resolves.
BASIS_UPSTREAM = "upstream"
# No tracking config, but ``refs/remotes/<remote>/<branch>`` exists — the
# branch has been pushed at least once (``git push`` without ``-u``).
BASIS_REMOTE_REF = "remote_ref"
# The branch is not on the remote at all, so everything since the task's
# anchor is unpublished. The ordinary state of a task that made its own branch.
BASIS_BRANCH_ABSENT = "branch_absent"
# The count could not be taken. NEVER reported as 0 — see the convention
# "a metric that cannot be computed says so, and never reports zero".
BASIS_UNKNOWN = "unknown"

# A multi-repo stand (ADR-046) has one history per repository, so the parts can
# answer from different bases. The aggregate count is their sum; the aggregate
# basis is "mixed" whenever they do not agree, because no single one of them
# describes the sum. It also covers the partial case — some repos countable,
# some not — where the sum silently under-reports and the reader must be told.
BASIS_MIXED = "mixed"

# Bounds on the commit timeline. A truncated history that LOOKS whole is how a
# reviewer approves what they were never shown, so both are reported.
MAX_COMMITS = 50
MAX_FILES_PER_COMMIT = 200

# A bare hex object name, nothing else. Revision EXPRESSIONS (``HEAD~3``,
# ``:/text``, ``branch@{2}``) are refused wherever a caller supplies a sha:
# they name an object the caller was never shown, and every legitimate caller
# has a concrete sha from a previous response.
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$")

# Record / field separators for the ``git log`` passes. ASCII control chars
# that cannot occur in a commit subject or an author name.
_REC = "\x1e"
_FLD = "\x1f"
_LOG_FORMAT = f"{_REC}%H{_FLD}%s{_FLD}%an{_FLD}%at"


@dataclass(frozen=True)
class UnpushedRange:
    """How many commits are unpublished, and against which reference."""

    count: int
    """Number of commits in ``floor_ref..HEAD``. ``-1`` when unknown."""

    basis: str
    """One of the ``BASIS_*`` constants. Travels to the UI with the count."""

    floor_ref: str = ""
    """The ref the count was taken from. Empty when ``basis`` is unknown."""

    remote_ref: str = ""
    """The remote-tracking ref, when one exists — used to mark a commit as
    already published. Empty under ``branch_absent`` and ``unknown``, and an
    empty value means "nothing here is on the remote", not "unknown"."""


@dataclass
class _CommitAccumulator:
    """Half-built commit while the two ``git log`` passes are merged."""

    sha: str
    subject: str = ""
    author_name: str = ""
    committed_at_unix: int = 0
    lines_added: int = 0
    lines_removed: int = 0
    files: dict[str, DiffFileEntry] = field(default_factory=dict)
    files_omitted: int = 0


async def _git(repo: Path, args: list[str]) -> tuple[str, int]:
    """Run ``git <args>`` in ``repo``; return ``(stdout, returncode)``.

    stderr is discarded on purpose: every caller here treats a non-zero exit
    as "this reference does not resolve", which is a fact rather than a
    failure, and logging git's complaint about a branch with no upstream on
    every diff would bury the lines that matter.
    """
    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        cwd=str(repo),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout_bytes, _ = await proc.communicate()
    return stdout_bytes.decode("utf-8", errors="replace"), proc.returncode or 0


async def _ref_exists(repo: Path, ref: str) -> bool:
    _, rc = await _git(repo, ["rev-parse", "--verify", "--quiet", ref])
    return rc == 0


async def resolve_unpushed(repo: Path, *, base_commit: str = "") -> UnpushedRange:
    """Count the commits on HEAD that are not on the remote.

    The basis is chosen by descending precision, and the one that answered is
    reported alongside the number — a count without its reference is not
    interpretable, because "3 ahead of origin/x" and "3 commits on a branch
    the remote has never seen" call for different actions from the operator.

    ``base_commit`` is the task's anchor (``task.base_commit``). It is the
    floor of last resort: when the branch is absent from the remote there is
    no remote-side reference to subtract, and everything the task committed is
    unpublished by definition.
    """
    branch, rc = await _git(repo, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    branch = branch.strip()
    if rc != 0 or not branch:
        # Detached HEAD: there is no branch to compare, and inventing one
        # would be a number about a different question.
        return UnpushedRange(count=-1, basis=BASIS_UNKNOWN)

    if await _ref_exists(repo, "@{upstream}"):
        return await _count_from(
            repo, floor="@{upstream}", basis=BASIS_UPSTREAM, remote_ref="@{upstream}",
        )

    remote, _ = await _git(repo, ["config", "--get", f"branch.{branch}.remote"])
    remote = remote.strip() or "origin"
    remote_ref = f"refs/remotes/{remote}/{branch}"
    if await _ref_exists(repo, remote_ref):
        return await _count_from(
            repo, floor=remote_ref, basis=BASIS_REMOTE_REF, remote_ref=remote_ref,
        )

    if base_commit and await _ref_exists(repo, f"{base_commit}^{{commit}}"):
        # No remote ref at all, so ``remote_ref`` stays empty and every commit
        # in the range is unpublished — which is the truth, not a fallback.
        return await _count_from(
            repo, floor=base_commit, basis=BASIS_BRANCH_ABSENT, remote_ref="",
        )

    return UnpushedRange(count=-1, basis=BASIS_UNKNOWN)


async def _count_from(
    repo: Path, *, floor: str, basis: str, remote_ref: str,
) -> UnpushedRange:
    out, rc = await _git(repo, ["rev-list", "--count", f"{floor}..HEAD"])
    if rc != 0:
        return UnpushedRange(count=-1, basis=BASIS_UNKNOWN)
    try:
        count = int(out.strip())
    except ValueError:
        return UnpushedRange(count=-1, basis=BASIS_UNKNOWN)
    return UnpushedRange(
        count=count, basis=basis, floor_ref=floor, remote_ref=remote_ref,
    )


async def list_local_commits(
    repo: Path,
    *,
    unpushed: UnpushedRange,
    base_commit: str = "",
    repo_name: str = "",
    prefix_path: object = None,
    max_commits: int = MAX_COMMITS,
    max_files: int = MAX_FILES_PER_COMMIT,
) -> tuple[list[LocalCommit], int]:
    """List this branch's own commits, newest first, with their files.

    The range is ``base_commit..HEAD`` — the task's WHOLE history — not just
    the unpublished part, so the timeline can show what has already been
    pushed beside what has not. Only when the anchor is unusable does it fall
    back to the unpushed floor, and then every listed commit is unpublished.

    ``prefix_path`` is ``stand_layout.prefix_rel_path``, injected rather than
    imported so this module stays free of the handler package. Paths must
    carry the repo prefix on a multi-repo stand for the same reason the diff
    does: the timeline and the file tree are two views of one path space, and
    a disagreement between them is a bug the operator has to debug.

    Returns ``(commits, omitted)``. ``omitted`` counts commits beyond the cap.
    """
    floor = ""
    if base_commit and await _ref_exists(repo, f"{base_commit}^{{commit}}"):
        floor = base_commit
    elif unpushed.floor_ref:
        floor = unpushed.floor_ref
    else:
        return [], 0

    rev_range = f"{floor}..HEAD"

    # One extra so a full page can be told from a page that happened to land
    # exactly on the cap.
    order, by_sha = await _log_numstat(repo, rev_range, limit=max_commits + 1)
    if not order:
        return [], 0
    omitted = 0
    if len(order) > max_commits:
        omitted = await _count_range(repo, rev_range) - max_commits
        omitted = max(omitted, 0)
        order = order[:max_commits]
        by_sha = {sha: by_sha[sha] for sha in order}

    await _log_name_status(repo, rev_range, by_sha, limit=max_commits + 1)

    unpushed_shas = await _unpushed_shas(repo, unpushed)

    commits: list[LocalCommit] = []
    for sha in order:
        acc = by_sha[sha]
        entries = list(acc.files.values())[:max_files]
        if repo_name and prefix_path is not None:
            for entry in entries:
                entry.path = prefix_path(repo_name, entry.path)  # type: ignore[operator]
                if entry.old_path:
                    entry.old_path = prefix_path(repo_name, entry.old_path)  # type: ignore[operator]
        commits.append(LocalCommit(
            sha=acc.sha,
            subject=acc.subject,
            author_name=acc.author_name,
            committed_at_unix=acc.committed_at_unix,
            lines_added=acc.lines_added,
            lines_removed=acc.lines_removed,
            # No remote ref => nothing is published, so `pushed` is False for
            # every commit. That is a fact about this branch, not a default.
            pushed=bool(unpushed.remote_ref) and sha not in unpushed_shas,
            repo=repo_name,
            files=entries,
            files_omitted=max(len(acc.files) - len(entries), 0)
                          + acc.files_omitted,
        ))
    return commits, omitted


async def _count_range(repo: Path, rev_range: str) -> int:
    out, rc = await _git(repo, ["rev-list", "--count", rev_range])
    if rc != 0:
        return 0
    try:
        return int(out.strip())
    except ValueError:
        return 0


async def _unpushed_shas(repo: Path, unpushed: UnpushedRange) -> set[str]:
    """Shas reachable from HEAD but not from the remote ref.

    Computed as a SET rather than by taking the first N of the log: a branch
    with merges is not a line, so "the newest N are the unpushed ones" is a
    guess that happens to hold on the common case.
    """
    if not unpushed.remote_ref:
        return set()
    out, rc = await _git(repo, ["rev-list", f"{unpushed.remote_ref}..HEAD"])
    if rc != 0:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip()}


async def _log_numstat(
    repo: Path, rev_range: str, *, limit: int,
) -> tuple[list[str], dict[str, _CommitAccumulator]]:
    """First pass — commit headers plus per-file line counts.

    Two passes rather than one because ``git log --numstat --name-status``
    prints ONLY the name-status section: the numbers are silently dropped.
    Measured on git 2.43.0 before this was written, which is the reason the
    obvious single-pass version is not here.
    """
    out, rc = await _git(repo, [
        "log", "--no-color", f"--max-count={limit}",
        f"--format={_LOG_FORMAT}", "--numstat", "-z", rev_range,
    ])
    if rc != 0:
        return [], {}

    order: list[str] = []
    by_sha: dict[str, _CommitAccumulator] = {}
    for sha, header, body in _split_records(out):
        acc = _CommitAccumulator(
            sha=sha,
            subject=header[0],
            author_name=header[1],
            committed_at_unix=header[2],
        )
        for added, removed, path, old_path in iter_numstat_z(body):
            acc.lines_added += added
            acc.lines_removed += removed
            acc.files[path] = DiffFileEntry(
                path=path,
                old_path=old_path,
                lines_added=added,
                lines_removed=removed,
                is_untracked=False,
                change_type="",
                in_working_tree=False,
            )
        order.append(sha)
        by_sha[sha] = acc
    return order, by_sha


async def _log_name_status(
    repo: Path,
    rev_range: str,
    by_sha: dict[str, _CommitAccumulator],
    *,
    limit: int,
) -> None:
    """Second pass — per-file change type, merged onto the first pass by path."""
    out, rc = await _git(repo, [
        "log", "--no-color", f"--max-count={limit}",
        f"--format={_LOG_FORMAT}", "--name-status", "-z", rev_range,
    ])
    if rc != 0:
        return
    for sha, _header, body in _split_records(out):
        acc = by_sha.get(sha)
        if acc is None:
            continue
        for code, path, old_path in iter_name_status_z(body):
            entry = acc.files.get(path)
            if entry is None:
                # numstat omits nothing name-status reports, but a mode-only
                # change has no counts — surface it rather than lose the file.
                entry = DiffFileEntry(
                    path=path, old_path=old_path, is_untracked=False,
                    in_working_tree=False,
                )
                acc.files[path] = entry
            entry.change_type = code
            if old_path:
                entry.old_path = old_path


def _split_records(text: str) -> list[tuple[str, tuple[str, str, int], str]]:
    """Split ``git log`` output into ``(sha, (subject, author, at), body)``."""
    records: list[tuple[str, tuple[str, str, int], str]] = []
    for chunk in text.split(_REC):
        if not chunk:
            continue
        head, _, body = chunk.partition("\n")
        parts = head.split(_FLD)
        if len(parts) < 4:
            continue
        sha, subject, author = parts[0], parts[1], parts[2]
        try:
            at = int(parts[3])
        except ValueError:
            at = 0
        records.append((sha.strip(), (subject, author, at), body))
    return records


def iter_numstat_z(body: str) -> Iterator[tuple[int, int, str, str]]:
    """Yield ``(added, removed, path, old_path)`` from ``--numstat -z`` output.

    The NUL format exists because the TEXT one cannot be parsed correctly. A
    rename is printed as ``old.txt => new.txt``, and when the paths share a
    prefix it collapses further to ``src/{old.py => new.py}`` — both are
    indistinguishable from a filename that happens to contain " => ". With
    ``-z`` a rename is three NUL-separated fields and an ordinary entry is
    one, so there is nothing to guess. Paths with spaces or quotes are
    likewise emitted raw instead of C-quoted.
    """
    fields = body.split("\0")
    i = 0
    while i < len(fields):
        head = fields[i]
        i += 1
        if not head.strip():
            continue
        cols = head.split("\t")
        if len(cols) < 3:
            continue
        added = _int_or_zero(cols[0])
        removed = _int_or_zero(cols[1])
        path = cols[2]
        old_path = ""
        if path == "":
            # Rename / copy: the two paths follow as separate NUL fields.
            if i + 1 >= len(fields):
                break
            old_path, path = fields[i], fields[i + 1]
            i += 2
        yield added, removed, path, old_path


def iter_name_status_z(body: str) -> Iterator[tuple[str, str, str]]:
    """Yield ``(change_type, path, old_path)`` from ``--name-status -z``."""
    fields = body.split("\0")
    i = 0
    while i < len(fields):
        code = fields[i].strip()
        i += 1
        if not code:
            continue
        letter = code[0]
        if letter in ("R", "C"):
            if i + 1 >= len(fields):
                break
            old_path, path = fields[i], fields[i + 1]
            i += 2
            yield _CHANGE_TYPE[letter], path, old_path
            continue
        if i >= len(fields):
            break
        path = fields[i]
        i += 1
        yield _CHANGE_TYPE.get(letter, "MODIFIED"), path, ""


_CHANGE_TYPE: dict[str, str] = {
    "A": "ADDED",
    "M": "MODIFIED",
    "D": "DELETED",
    "R": "RENAMED",
    "C": "COPIED",
    # Type change (symlink <-> regular file): the UI's split/unified decision
    # treats it as a content modification.
    "T": "MODIFIED",
}


def _int_or_zero(raw: str) -> int:
    """``-`` means binary in numstat; count it as one file, zero lines."""
    try:
        return int(raw)
    except ValueError:
        return 0


def combine_basis(bases: list[str]) -> str:
    """Aggregate per-repository bases into one for a multi-repo stand.

    Nothing countable -> unknown. All agree -> that basis. Otherwise "mixed",
    which is not a hedge: with one repo pushed and another never pushed, no
    single basis is true of the total, and picking either would make the UI
    state something the operator could act on wrongly.
    """
    countable = [b for b in bases if b and b != BASIS_UNKNOWN]
    if not countable:
        return BASIS_UNKNOWN
    if len(set(countable)) > 1 or len(countable) != len(bases):
        return BASIS_MIXED
    return countable[0]
