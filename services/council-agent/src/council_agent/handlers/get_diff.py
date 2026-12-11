"""``GetDiff`` op handler (T4.6, ADR-025).

Replaces the T3.5.c stub. Returns a unified-diff blob plus summary
counters (files_changed, lines_added, lines_removed) for the task's
working tree against an optional anchor commit.

Modes
-----

* ``base_commit`` empty → ``git diff HEAD`` — working-tree changes only
  (what the developer has edited but not committed). The UI's "what did
  I just touch?" ping uses this — fast, no state-service round-trip.
* ``base_commit`` populated → ``git diff <sha>`` — full delta since the
  anchor, including any commits the developer made on top. Caller
  passes ``task.base_commit`` from state-service (T4.2.a).

If ``include_untracked`` is true, the handler appends a synthetic
``diff --git`` block for each untracked path — letting the UI render
a single unified blob without doing a separate ``ls-files --others``
round-trip.

Path-traversal protection
-------------------------

Same two-layer pattern as ``delete_task`` / ``exec``: regex whitelist
on ``task_id`` + post-resolve containment check against ``work_dir``.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    DiffFileEntry,
    GetDiffRequest,
    GetDiffResponse,
    LocalCommit,
)

from council_agent.git_identity import GitIdentityError, compute_stand_identity
from council_agent.git_unpushed import (
    BASIS_UNKNOWN,
    COMMIT_SHA_RE,
    combine_basis,
    iter_name_status_z,
    iter_numstat_z,
    list_local_commits,
    resolve_unpushed,
)
from council_agent.stand_layout import (
    StandRepo,
    prefix_rel_path,
    split_path_filter,
    stand_repos,
)
from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)

# Sentinel error from ``_show_one_commit``: this repo does not contain the
# requested commit. Distinct from a real failure BECAUSE a commit lives in
# exactly one repository of a multi-repo stand, so the caller must SKIP the
# repo rather than fail the whole read. A bare sentence would be
# indistinguishable from a git error message — which is exactly how this was
# wrong before.
COMMIT_NOT_IN_REPO = "__commit_not_in_this_repo__"


@dataclass
class GetDiffOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: GetDiffResponse
    error: str = ""


async def get_diff(
    request: GetDiffRequest,
    *,
    work_dir: Path,
) -> GetDiffOutcome:
    """Return tracked + (optional) untracked diff for the task."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return GetDiffOutcome(GetDiffResponse(), error=task_id_err)

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return GetDiffOutcome(
            GetDiffResponse(),
            error=(
                f"refusing to diff: target path {target_dir} resolved "
                f"outside work_dir {work_dir_resolved}"
            ),
        )
    if not target_dir.exists():
        return GetDiffOutcome(
            GetDiffResponse(),
            error=f"task directory does not exist: {target_dir}",
        )
    repos = stand_repos(target_dir)
    if not repos:
        return GetDiffOutcome(
            GetDiffResponse(),
            error=f"task directory is not a git repo: {target_dir}",
        )
    multi = not (len(repos) == 1 and not repos[0].name)

    # Path filter validation — refuse traversal + absolute paths
    # before they reach ``git``.  Empty list = no filter (full tree).
    paths = list(request.paths or [])
    for p in paths:
        if not p or p.startswith("/") or ".." in Path(p).parts:
            return GetDiffOutcome(
                GetDiffResponse(),
                error=(
                    f"invalid path filter entry {p!r}: must be relative + "
                    "must not contain '..' segments"
                ),
            )
    per_repo_paths = split_path_filter(paths, repos)

    # Per-repo diff anchors (ADR-046, M5.2). Legacy stand: the single
    # request-level ``base_commit``. Container stand: the JSON map wins;
    # a missing repo falls back to ``base_commit`` when that sha exists
    # in the repo (first-repo mirror), else to HEAD.
    anchors: dict[str, str] = {}
    if request.repo_anchors_json:
        try:
            loaded = json.loads(request.repo_anchors_json)
            if isinstance(loaded, dict):
                anchors = {str(k): str(v) for k, v in loaded.items()}
        except ValueError:
            return GetDiffOutcome(
                GetDiffResponse(), error="invalid repo_anchors_json",
            )

    # A working-tree request measures against HEAD in EVERY repo, so the
    # per-repo anchor map does not apply. The empty ``anchor_sha`` is what
    # tells ``_diff_one_repo`` to skip the timeline and refuse to guess an
    # unpushed count — see ``working_tree_only`` in the proto for why.
    working_tree_only = bool(request.working_tree_only) and not request.commit_sha

    parts: list[_DiffPart] = []
    for repo in repos:
        if paths and repo.name not in per_repo_paths:
            continue
        if working_tree_only:
            anchor_sha = ""
            anchor = "HEAD"
        elif multi:
            anchor = anchors.get(repo.name, "")
            if (
                not anchor
                and request.base_commit
                and await _commit_exists(repo.path, request.base_commit)
            ):
                anchor = request.base_commit
            anchor_sha = anchor
            anchor = anchor or "HEAD"
        else:
            anchor_sha = request.base_commit
            anchor = request.base_commit or "HEAD"
        part, part_err = await _diff_one_repo(
            repo=repo,
            request=request,
            anchor=anchor,
            anchor_sha=anchor_sha,
            paths=per_repo_paths.get(repo.name, []),
            working_tree_only=working_tree_only,
        )
        if part_err == COMMIT_NOT_IN_REPO:
            # This repo simply does not own the commit. On a multi-repo stand
            # that is the NORMAL answer for every repo but one — failing here
            # made opening any commit from the timeline a hard error as soon as
            # a task had two repositories (measured live 2026-08-26 on
            # git_test/git_test2: "repo git_test2: commit 82bd7b9… does not
            # exist in this repository", and the repeated failures then tripped
            # the gateway's task_workspace circuit breaker, turning every diff
            # read — healthy ones included — into a 500 for the reset window).
            continue
        if part_err:
            prefix = f"repo {repo.name}: " if repo.name else ""
            return GetDiffOutcome(GetDiffResponse(), error=prefix + part_err)
        assert part is not None
        parts.append(part)

    if request.commit_sha.strip() and not parts:
        # No repository in the stand owns it. THIS is the caller's error, and it
        # is the only shape of it: a sha that exists nowhere.
        return GetDiffOutcome(
            GetDiffResponse(),
            error=(
                f"commit {request.commit_sha.strip()} does not exist in any "
                "repository of this task"
            ),
        )

    diff_text = "".join(p.diff_text for p in parts)
    files_changed = sum(p.files_changed for p in parts)
    lines_added = sum(p.lines_added for p in parts)
    lines_removed = sum(p.lines_removed for p in parts)
    file_entries: list[DiffFileEntry] = []
    for p in parts:
        file_entries.extend(p.entries)
    ahead_values = [p.commits_ahead for p in parts if p.commits_ahead >= 0]
    commits_ahead = sum(ahead_values) if ahead_values else -1
    # The basis says what that number was measured against — and on a
    # multi-repo stand whose repos answered from different references it says
    # "mixed" rather than picking one, because no single one is true of a sum.
    commits_ahead_basis = combine_basis([p.commits_ahead_basis for p in parts])
    untracked_omitted = sum(p.untracked_omitted for p in parts)
    local_commits: list[LocalCommit] = []
    for p in parts:
        local_commits.extend(p.commits)
    # Newest first ACROSS repositories: two histories interleave by time, which
    # is the order the operator worked in.
    local_commits.sort(key=lambda c: c.committed_at_unix, reverse=True)
    commits_omitted = sum(p.commits_omitted for p in parts)

    # Stand-level identity (T-WD-005, ADR-034/046) — legacy stands hash
    # byte-identically to the pre-M5.2 computation, container stands
    # combine every repo (any repo change flips the hash).
    try:
        identity = await compute_stand_identity(target_dir)
    except GitIdentityError as exc:
        return GetDiffOutcome(GetDiffResponse(), error=str(exc))

    logger.info(
        "GetDiff: complete",
        task_id=request.task_id,
        repos=len(parts),
        include_untracked=request.include_untracked and not request.staged_only,
        staged_only=request.staged_only,
        files_changed=files_changed,
        lines_added=lines_added,
        lines_removed=lines_removed,
        diff_bytes=len(diff_text),
        head_sha=identity.head_sha,
        working_tree_hash=identity.working_tree_hash,
        commits_ahead=commits_ahead,
        commits_ahead_basis=commits_ahead_basis,
        commits=len(local_commits),
        commits_omitted=commits_omitted,
        untracked_omitted=untracked_omitted,
    )

    return GetDiffOutcome(
        GetDiffResponse(
            diff=diff_text,
            files_changed=files_changed,
            lines_added=lines_added,
            lines_removed=lines_removed,
            head_sha=identity.head_sha,
            working_tree_hash=identity.working_tree_hash,
            files=file_entries,
            commits_ahead=commits_ahead,
            untracked_omitted=untracked_omitted,
            commits_ahead_basis=commits_ahead_basis,
            commits=local_commits,
            commits_omitted=commits_omitted,
        ),
    )


@dataclass
class _DiffPart:
    """Per-repo slice of an aggregated diff."""

    diff_text: str
    files_changed: int
    lines_added: int
    lines_removed: int
    entries: list[DiffFileEntry]
    # Untracked paths left out because a budget was exhausted. Aggregated
    # across repos and surfaced on the wire so the reader is never shown a
    # partial diff that looks whole.
    untracked_omitted: int = 0
    # ------------------------------------------------------------------ #
    # The timeline half DEFAULTS to "not measured", and that is the point.
    #
    # More than one request shape suppresses it — ``commit_sha`` reviews a past
    # commit, ``working_tree_only`` measures against HEAD — and a third will
    # come. Were the default a real count, every new suppressing path would have
    # to REMEMBER to blank three fields, and the one that forgets fails quietly:
    # a number appears where nothing was measured. That is exactly the
    # "a metric that cannot be computed says so, and never reports zero"
    # failure, and it would be invisible in review.
    #
    # Defaulting the other way inverts the burden. A path that MEASURES the
    # timeline opts in by setting these; a path that does not gets the honest
    # answer for free — including the paths nobody has written yet.
    # ------------------------------------------------------------------ #
    commits_ahead: int = -1
    # WHICH reference ``commits_ahead`` was measured against. Travels with the
    # number because the number alone is not interpretable.
    commits_ahead_basis: str = BASIS_UNKNOWN
    commits: list[LocalCommit] = field(default_factory=list)
    commits_omitted: int = 0


async def _commit_exists(repo: Path, sha: str) -> bool:
    """True when ``sha`` resolves to a commit in ``repo``."""
    proc = await asyncio.create_subprocess_exec(
        "git", "cat-file", "-e", f"{sha}^{{commit}}",
        cwd=str(repo),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await proc.wait()
    return proc.returncode == 0


async def _diff_one_repo(
    *,
    repo: StandRepo,
    request: GetDiffRequest,
    anchor: str,
    anchor_sha: str,
    paths: list[str],
    working_tree_only: bool = False,
) -> tuple[_DiffPart | None, str]:
    """Run the full single-repo diff pipeline; paths come repo-relative.

    Container-stand repos get their name as a path prefix everywhere a
    path reaches the wire: the unified-diff headers (via git's
    ``--src-prefix``/``--dst-prefix``), the per-file entries and the
    synthetic untracked blocks — so the aggregate reads as ONE diff
    over project-root-relative paths.
    """
    target_dir = repo.path
    # ``.`` means "whole repo selected" (bare repo-name filter entry) —
    # equivalent to no filter within this repo.
    paths = [p for p in paths if p != "."]

    prefix_args: list[str] = []
    if repo.name:
        prefix_args = [
            f"--src-prefix=a/{repo.name}/",
            f"--dst-prefix=b/{repo.name}/",
        ]

    # ``commit_sha`` mode: this is a REVIEW of one past commit, not a view of
    # the working tree, so ``git show`` replaces every working-tree probe below
    # — no untracked expansion (a past commit has none) and no commit timeline
    # (that is what the operator clicked FROM).
    commit_sha = request.commit_sha.strip()
    if commit_sha:
        return await _show_one_commit(
            repo=repo, commit_sha=commit_sha, prefix_args=prefix_args, paths=paths,
        )

    diff_args = ["diff", *prefix_args]
    if request.staged_only:
        diff_args.append("--cached")
    diff_args.append(anchor)
    if paths:
        diff_args.append("--")
        diff_args.extend(paths)

    diff_text, diff_err = await _git_capture(target_dir, diff_args)
    if diff_err:
        return None, f"git diff failed: {diff_err}"

    numstat_args = ["diff"]
    if request.staged_only:
        numstat_args.append("--cached")
    numstat_args.extend(["--numstat", "-z", anchor])
    if paths:
        numstat_args.append("--")
        numstat_args.extend(paths)

    numstat_text, numstat_err = await _git_capture(target_dir, numstat_args)
    if numstat_err:
        return None, f"git diff --numstat failed: {numstat_err}"

    name_status_args = ["diff", "--name-status", "-z"]
    if request.staged_only:
        name_status_args.append("--cached")
    name_status_args.append(anchor)
    if paths:
        name_status_args.append("--")
        name_status_args.extend(paths)
    name_status_text, name_status_err = await _git_capture(
        target_dir, name_status_args,
    )
    if name_status_err:
        return None, f"git diff --name-status failed: {name_status_err}"
    name_status = _parse_name_status(name_status_text)

    files_changed, lines_added, lines_removed, file_entries = _parse_numstat(
        numstat_text, name_status,
    )
    for entry in file_entries:
        entry.path = prefix_rel_path(repo.name, entry.path)

    untracked_omitted = 0
    if request.include_untracked and not request.staged_only:
        # ``--directory`` is git's own answer to "the worktree is not a change
        # set": a directory holding nothing tracked collapses to a single entry,
        # exactly as ``git status`` prints it. Without it, one package store
        # enumerates ahead of the real edits and spends the whole budget on
        # itself. ``--no-empty-directory`` drops the ones with nothing in them.
        ls_args = [
            "ls-files", "--others", "--exclude-standard",
            "--directory", "--no-empty-directory",
        ]
        if paths:
            ls_args.append("--")
            ls_args.extend(paths)
        untracked_text, untracked_err = await _git_capture(
            target_dir, ls_args,
        )
        if untracked_err:
            return None, f"git ls-files --others failed: {untracked_err}"
        untracked_paths = [
            line for line in untracked_text.splitlines() if line.strip()
        ]
        if untracked_paths:
            (
                synthetic_blob,
                untracked_files,
                untracked_added,
                untracked_entries,
                untracked_omitted,
            ) = _build_untracked_blob(
                target_dir, untracked_paths, prefix=repo.name,
            )
            diff_text = diff_text + synthetic_blob
            files_changed += untracked_files
            lines_added += untracked_added
            file_entries.extend(untracked_entries)

    if working_tree_only:
        # The anchor IS HEAD here, so every entry is a working-tree change by
        # construction — no second probe, and nothing to reconcile.
        for entry in file_entries:
            entry.in_working_tree = True
        # No timeline and no count: measuring "unpushed" against HEAD would
        # answer `HEAD..HEAD` = 0 on the `branch_absent` path, i.e. a confident
        # zero on the one flow the count exists for. The caller reads both from
        # its own base-anchored request.
        # The timeline fields are OMITTED, not zeroed — `_DiffPart` defaults them
        # to "not measured". See the dataclass for why that direction.
        return _DiffPart(
            diff_text=diff_text,
            files_changed=files_changed,
            lines_added=lines_added,
            lines_removed=lines_removed,
            entries=file_entries,
            untracked_omitted=untracked_omitted,
        ), ""

    # Which of these files are UNCOMMITTED right now. The anchor is usually
    # ``base_commit``, so the entry list is cumulative and never shrinks as the
    # task commits — this flag is what lets the workspace answer "what changed
    # in THIS round" and what decides the commit-staging default.
    dirty_text, dirty_err = await _git_capture(
        target_dir, ["diff", "--name-only", "-z", "HEAD"],
    )
    if dirty_err:
        return None, f"git diff --name-only HEAD failed: {dirty_err}"
    dirty = {
        prefix_rel_path(repo.name, p)
        for p in dirty_text.split("\0")
        if p
    }
    for entry in file_entries:
        # An untracked file is dirty by construction — it is not in HEAD at all,
        # so ``git diff HEAD`` never names it.
        entry.in_working_tree = entry.is_untracked or entry.path in dirty

    unpushed = await resolve_unpushed(target_dir, base_commit=anchor_sha)
    commits, commits_omitted = await list_local_commits(
        target_dir,
        unpushed=unpushed,
        base_commit=anchor_sha,
        repo_name=repo.name,
        prefix_path=prefix_rel_path,
    )

    return _DiffPart(
        diff_text=diff_text,
        files_changed=files_changed,
        lines_added=lines_added,
        lines_removed=lines_removed,
        entries=file_entries,
        commits_ahead=unpushed.count,
        untracked_omitted=untracked_omitted,
        commits_ahead_basis=unpushed.basis,
        commits=commits,
        commits_omitted=commits_omitted,
    ), ""


async def _show_one_commit(
    *,
    repo: StandRepo,
    commit_sha: str,
    prefix_args: list[str],
    paths: list[str],
) -> tuple[_DiffPart | None, str]:
    """Return the diff of ONE commit — what the workspace timeline opens.

    The sha is checked twice: against a bare-hex whitelist (a revision
    EXPRESSION would name an object the caller was never shown) and against
    ``git cat-file -e <sha>^{commit}`` in THIS repository, so a sha that is
    real elsewhere does not read someone else's history through this stand.
    """
    if not COMMIT_SHA_RE.match(commit_sha):
        return None, (
            f"invalid commit_sha {commit_sha!r}: expected a hex object name "
            "(7-40 chars); revision expressions are not accepted"
        )
    if not await _commit_exists(repo.path, commit_sha):
        # NOT an error on a multi-repo stand: a commit belongs to exactly one
        # repository, so every OTHER repo in the stand legitimately lacks it.
        # The caller skips this repo on this sentinel and fails only if NO repo
        # owns the sha. See the loop in ``get_diff``.
        return None, COMMIT_NOT_IN_REPO

    show_base = ["show", "--no-color", "--format=", commit_sha]
    tail = ["--", *paths] if paths else []

    diff_text, err = await _git_capture(
        repo.path, ["show", "--no-color", "--format=", *prefix_args, commit_sha, *tail],
    )
    if err:
        return None, f"git show failed: {err}"
    numstat_text, err = await _git_capture(
        repo.path, [*show_base[:3], "--numstat", "-z", commit_sha, *tail],
    )
    if err:
        return None, f"git show --numstat failed: {err}"
    name_status_text, err = await _git_capture(
        repo.path, [*show_base[:3], "--name-status", "-z", commit_sha, *tail],
    )
    if err:
        return None, f"git show --name-status failed: {err}"

    files_changed, lines_added, lines_removed, entries = _parse_numstat(
        numstat_text, _parse_name_status(name_status_text),
    )
    for entry in entries:
        entry.path = prefix_rel_path(repo.name, entry.path)
        if entry.old_path:
            entry.old_path = prefix_rel_path(repo.name, entry.old_path)
        # In this mode the whole diff IS the commit, so every row belongs to
        # the view the operator asked for; the flag is not about staging here.
        entry.in_working_tree = True

    # The timeline fields are OMITTED, not zeroed — `_DiffPart` defaults them to
    # "not measured", which is what a past commit's view genuinely knows.
    return _DiffPart(
        diff_text=diff_text,
        files_changed=files_changed,
        lines_added=lines_added,
        lines_removed=lines_removed,
        entries=entries,
    ), ""


def _parse_name_status(text: str) -> dict[str, tuple[str, str]]:
    """Parse ``git diff --name-status -z`` into ``path -> (change_type, old_path)``.

    NUL-delimited, not the text format, and that is not a style choice: in text
    mode git prints a rename as ``old.txt => new.txt`` and collapses a shared
    prefix further to ``src/{old.py => new.py}`` — both indistinguishable from a
    filename containing " => ". Measured on git 2.43.0 while writing this. With
    ``-z`` a rename is three NUL-separated fields, so nothing is guessed, and
    paths carrying spaces or quotes arrive raw instead of C-quoted.
    """
    out: dict[str, tuple[str, str]] = {}
    for code, path, old_path in iter_name_status_z(text):
        out[path] = (code, old_path)
    return out


async def _git_capture(
    cwd: Path, args: list[str],
) -> tuple[str, str]:
    """Run ``git <args>`` in ``cwd``; return (stdout_text, error_msg).

    ``error_msg`` is empty on success; non-empty when git exited
    non-zero (carries a truncated stderr excerpt). The handler
    surfaces the error to its caller; the dispatcher then wraps it in
    a non-empty ``RpcResponse.error``.
    """
    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_bytes, stderr_bytes = await proc.communicate()
    stdout_text = stdout_bytes.decode("utf-8", errors="replace")
    stderr_text = stderr_bytes.decode("utf-8", errors="replace").strip()
    if proc.returncode != 0:
        excerpt = "\n".join(stderr_text.splitlines()[-5:])
        return ("", f"exit={proc.returncode}: {excerpt}")
    return (stdout_text, "")


def _parse_numstat(
    text: str,
    name_status: dict[str, tuple[str, str]] | None = None,
) -> tuple[int, int, int, list[DiffFileEntry]]:
    """Parse ``git diff --numstat -z``, merging the ``--name-status -z`` codes.

    Returns ``(files, added, removed, entries)`` — the aggregate counters plus
    the per-file list that lands in ``GetDiffResponse.files``.

    Both inputs are NUL-delimited for the reason spelled out in
    :func:`_parse_name_status`: the text format cannot express a rename
    unambiguously, and before this parser used ``-z`` a renamed file reached the
    UI with ``path="old.txt => new.txt"`` — a row nobody could stage, because
    ``git add -- "old.txt => new.txt"`` names no file.

    A binary file shows ``-`` for both counts; it counts as one file with zero
    line deltas.
    """
    name_status = name_status or {}
    files = 0
    added = 0
    removed = 0
    entries: list[DiffFileEntry] = []
    for per_file_added, per_file_removed, path, renamed_from in iter_numstat_z(text):
        files += 1
        added += per_file_added
        removed += per_file_removed
        code, old_from_status = name_status.get(path, ("", ""))
        entries.append(DiffFileEntry(
            path=path,
            old_path=renamed_from or old_from_status,
            lines_added=per_file_added,
            lines_removed=per_file_removed,
            is_untracked=False,
            change_type=code,
            # Overwritten by the caller once the dirty set is known; the
            # default is the safe one (a file assumed committed is merely
            # left out of the staging default, never silently committed).
            in_working_tree=False,
        ))
    return files, added, removed, entries


# Bounds on untracked expansion.
#
# ``git ls-files --others`` reports the WORKING TREE, which is not the same
# thing as a change set: a build that puts its cache inside the worktree can
# add tens of thousands of paths. Measured 2026-07-29: a pnpm store left
# 24 055 untracked paths / 386 MB in one task, the agent read all of it, the
# response never fitted the 30 s dispatch budget, and the UI showed "clean
# working tree" over five real edits.
#
# These are deliberately generous — a normal change set never approaches them,
# and every test in TestUntrackedBudget lowers them rather than generating
# pathological input. Whatever they exclude is REPORTED, never silently
# dropped: a truncated diff that looks complete is worse than a slow one.
_MAX_UNTRACKED_FILES = 500
_MAX_UNTRACKED_FILE_BYTES = 512 * 1024
_MAX_UNTRACKED_TOTAL_BYTES = 4 * 1024 * 1024

# How many files an untracked DIRECTORY may hold and still be expanded into
# individual entries.
#
# The caps above bound the damage; they do not decide WHAT gets shown, and
# spending them in the order ``ls-files`` happens to sort is a lottery the user
# loses. Measured 2026-07-29: ``.pnpm-store/`` sorted ahead of ``ui/`` and took
# every one of the 500 slots, so a diff that reported 502 changed files did not
# contain the four the task had actually edited.
#
# A directory git itself declines to expand is an artifact — a store, a venv, a
# build output. It costs one entry. A SMALL one is a change set ("the agent added
# a folder with three files") and still expands, because that is what the reader
# came for.
_MAX_UNTRACKED_DIR_FILES = 25
# Traversal ceiling for a directory we have already decided not to expand. The
# reader is owed the size, not an exact size — counting 500 000 entries to print
# a number nobody acts on is the same unbounded walk in a cheaper disguise.
# Beyond this the count is reported as ``N+``.
_MAX_UNTRACKED_DIR_SCAN = 10_000


def _walk_untracked_dir(root: Path) -> tuple[list[Path], int, bool]:
    """Return ``(expandable_files, count, count_is_a_floor)`` for a directory.

    ``expandable_files`` is empty once the directory proves bigger than the
    expansion threshold — an artifact is described, never enumerated. Symlinks
    are skipped rather than followed: a link pointing out of the worktree is not
    part of this change set, and a cycle is not a diff.
    """
    files: list[Path] = []
    count = 0
    for entry in root.rglob("*"):
        if entry.is_symlink() or not entry.is_file():
            continue
        count += 1
        if count <= _MAX_UNTRACKED_DIR_FILES:
            files.append(entry)
        if count >= _MAX_UNTRACKED_DIR_SCAN:
            return [], count, True
    if count > _MAX_UNTRACKED_DIR_FILES:
        return [], count, False
    return files, count, False


def _split_untracked_entries(
    target_dir: Path, paths: list[str],
) -> tuple[list[str], list[tuple[str, int, bool]]]:
    """Split ``ls-files --others --directory`` output into files vs. artifacts.

    Returns ``(file_paths, collapsed)`` where ``collapsed`` holds
    ``(dir_path, file_count, count_is_a_floor)`` for each directory big enough
    to be an artifact rather than a change set.
    """
    files: list[str] = []
    collapsed: list[tuple[str, int, bool]] = []
    for rel in paths:
        if not rel.endswith("/"):
            files.append(rel)
            continue
        dir_rel = rel.rstrip("/")
        found, count, floored = _walk_untracked_dir(target_dir / dir_rel)
        if found:
            files.extend(
                sorted(p.relative_to(target_dir).as_posix() for p in found),
            )
        elif count:
            collapsed.append((dir_rel, count, floored))
    return files, collapsed


def _build_untracked_blob(
    target_dir: Path, paths: list[str], prefix: str = "",
) -> tuple[str, int, int, list[DiffFileEntry], int]:
    """Synthesise ``new file`` diff headers for each untracked path.

    Format mimics what ``git diff`` produces for an actual new file:

        diff --git a/<path> b/<path>
        new file mode 100644
        --- /dev/null
        +++ b/<path>
        @@ -0,0 +1,<N> @@
        +<line>
        +<line>
        ...

    Returns ``(blob_text, files_count, added_lines_count, entries, omitted)``
    where ``omitted`` counts paths left out entirely because a budget was
    exhausted — see the module constants above.
    The ``entries`` list (T-WD-005) carries one ``DiffFileEntry`` per
    surfaced file with ``is_untracked=True`` so Council can distinguish
    «brand new file» from «edited tracked file» without inspecting the
    diff body.

    Binary files (heuristic: contains a NUL byte) get a placeholder
    "Binary files differ" line so the diff stays renderable as text.
    """
    chunks: list[str] = []
    entries: list[DiffFileEntry] = []
    files = 0
    added = 0
    omitted = 0
    total_bytes = 0

    paths, collapsed = _split_untracked_entries(target_dir, paths)
    # Artifacts are described before the budget is touched, so a package store
    # can never cost the reader a single one of their own files.
    for dir_rel, count, floored in collapsed:
        wire_dir = f"{prefix}/{dir_rel}" if prefix else dir_rel
        shown = f"{count}+" if floored else str(count)
        chunks.append(
            f"diff --git a/{wire_dir} b/{wire_dir}\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            f"+++ b/{wire_dir}\n"
            f"Untracked directory not expanded — {shown} files, "
            "none of them tracked by git.\n",
        )
        entries.append(DiffFileEntry(
            path=wire_dir, lines_added=0, lines_removed=0,
            is_untracked=True, change_type="ADDED",
            collapsed_file_count=count,
        ))
        files += 1
        omitted += count

    for rel in paths:
        path = target_dir / rel
        if not path.is_file():
            # ls-files --others returns directories too if they're
            # opaque; skip them — synthesising a diff for a dir is not
            # meaningful.
            continue
        if files >= _MAX_UNTRACKED_FILES or total_bytes >= _MAX_UNTRACKED_TOTAL_BYTES:
            omitted += 1
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        # Size FIRST, then read. Deciding a 400 MB artifact is uninteresting by
        # loading it into memory is the defect, not the rendering of it.
        if size > _MAX_UNTRACKED_FILE_BYTES:
            wire_rel = f"{prefix}/{rel}" if prefix else rel
            chunks.append(
                f"diff --git a/{wire_rel} b/{wire_rel}\n"
                "new file mode 100644\n"
                "--- /dev/null\n"
                f"+++ b/{wire_rel}\n"
                f"Untracked file too large to display ({size} bytes)\n",
            )
            entries.append(DiffFileEntry(
                path=wire_rel, lines_added=0, lines_removed=0,
                is_untracked=True, change_type="ADDED",
            ))
            files += 1
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        files += 1
        total_bytes += size
        wire_rel = f"{prefix}/{rel}" if prefix else rel
        header = (
            f"diff --git a/{wire_rel} b/{wire_rel}\n"
            "new file mode 100644\n"
            "--- /dev/null\n"
            f"+++ b/{wire_rel}\n"
        )
        per_file_added = 0
        # Zero-byte file: emit just the header. Mimics ``git diff`` for
        # a freshly-touched empty file — no @@ hunk, no body.
        if not raw:
            chunks.append(header)
        elif b"\x00" in raw:
            chunks.append(header + "Binary files /dev/null and b/" + wire_rel + " differ\n")
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                chunks.append(header + "Binary files /dev/null and b/" + wire_rel + " differ\n")
            else:
                # Split on \n keeping empty trailing line semantics. ``splitlines``
                # drops a trailing newline; we add a "no newline at end of file"
                # marker like git itself does to preserve fidelity.
                lines = text.split("\n")
                ends_with_newline = text.endswith("\n")
                if ends_with_newline:
                    # Drop the trailing empty string that comes from splitting a
                    # newline-terminated string.
                    lines = lines[:-1]
                line_count = len(lines)
                per_file_added = line_count
                added += per_file_added
                body = "\n".join(f"+{line}" for line in lines)
                hunk = f"@@ -0,0 +1,{line_count} @@\n{body}\n"
                if not ends_with_newline:
                    hunk += "\\ No newline at end of file\n"
                chunks.append(header + hunk)

        entries.append(DiffFileEntry(
            path=wire_rel,
            lines_added=per_file_added,
            lines_removed=0,
            is_untracked=True,
            # Synthetic-untracked entries are unambiguously new — set the
            # field explicitly so the servicer never has to consult its
            # is_untracked-based fallback for this code path.
            change_type="ADDED",
        ))

    return "".join(chunks), files, added, entries, omitted
