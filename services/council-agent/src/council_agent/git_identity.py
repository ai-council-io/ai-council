"""Shared diff-identity computation for the council-agent.

The agent has two consumers that need the same ``(head_sha,
working_tree_hash)`` pair for a given task workspace:

* :mod:`council_agent.handlers.get_diff` — emits the identity on
  every ``GetDiff`` reply so task-workspace-service can build its
  content-hash cache key (T-WD-005, ADR-034).
* :mod:`council_agent.file_watcher` (T-WD-010) — recomputes the
  identity when files mutate so it can fire ``TaskDiffChangedRequest``
  only on real changes.

Both must produce byte-for-byte identical hashes given the same repo
state, otherwise the cache and the push notification would disagree.
This module is the single source of truth for the git invocations and
the hash function so the two paths can never drift.
"""
from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class DiffIdentity:
    """The pair task-workspace-service uses as a content-hash cache key.

    ``head_sha`` — full SHA from ``git rev-parse HEAD``.  Lower-case
    hex string with no surrounding whitespace.

    ``working_tree_hash`` — sha256 over the concatenation of
    ``git status --porcelain -z`` and ``git diff HEAD`` bytes.  The
    porcelain captures the **set** of changed files (including new /
    deleted / renamed paths); the diff body captures the **content** of
    those changes so an in-place edit to a file that was already
    ``M``-modified produces a fresh hash.  Without the diff body the
    porcelain alone is content-blind: appending another line to an
    already-modified file leaves the porcelain output unchanged and
    the file_watcher would silently skip the push event.  ``-z`` keeps
    the porcelain encoding stable (NUL-separated, raw paths) so the
    hash isn't sensitive to git's locale-aware quoting.
    """

    head_sha: str
    working_tree_hash: str


class GitIdentityError(RuntimeError):
    """Raised when one of the underlying ``git`` commands fails.

    Carries the truncated stderr excerpt the offending command emitted
    so the caller can surface it on the wire (handlers) or log + skip
    this iteration (watcher) without a second ``git`` round-trip.
    """

    def __init__(self, command: str, excerpt: str) -> None:
        super().__init__(f"git {command} failed: {excerpt}")
        self.command = command
        self.excerpt = excerpt


async def compute_diff_identity(target_dir: Path) -> DiffIdentity:
    """Compute the ``(head_sha, working_tree_hash)`` pair for ``target_dir``.

    Mirrors the inline computation in
    :func:`council_agent.handlers.get_diff.get_diff` so both callers
    produce identical bytes.  Raises :class:`GitIdentityError` when
    either underlying ``git`` invocation fails — callers translate
    that into a wire-level error (handler) or a log-and-skip (watcher).
    """
    head_text, head_err = await _git_capture(target_dir, ["rev-parse", "HEAD"])
    if head_err:
        raise GitIdentityError("rev-parse HEAD", head_err)
    head_sha = head_text.strip()

    porcelain_text, porcelain_err = await _git_capture(
        target_dir, ["status", "--porcelain", "-z"],
    )
    if porcelain_err:
        raise GitIdentityError("status --porcelain", porcelain_err)

    # Diff body captures content of the changes — porcelain alone is
    # content-blind to in-place edits inside a file that's already
    # listed as modified.  ``--no-color`` so terminal-config changes
    # don't ripple into the hash; ``HEAD`` (not ``--cached``) so we
    # cover both unstaged and staged edits in one pass.  Untracked
    # files don't show up in ``git diff HEAD`` but they DO show up in
    # the porcelain (with the ``??`` prefix), so a new untracked file
    # still flips the porcelain bytes.  Subsequent content edits to an
    # untracked file currently slip through this hash — the agent
    # synthesises an «untracked» blob in ``GetDiff``'s reply path that
    # the watcher doesn't observe; if that becomes a real complaint we
    # can extend the hash to include each untracked file's mtime+size.
    diff_text, diff_err = await _git_capture(
        target_dir, ["diff", "--no-color", "HEAD"],
    )
    if diff_err:
        raise GitIdentityError("diff HEAD", diff_err)

    hasher = hashlib.sha256()
    hasher.update(porcelain_text.encode("utf-8"))
    # NUL separator between the two segments so ``porcelain || diff``
    # can't collide with a malformed payload that happens to contain
    # the same byte sequence concatenated naturally.
    hasher.update(b"\x00")
    hasher.update(diff_text.encode("utf-8"))
    working_tree_hash = hasher.hexdigest()

    return DiffIdentity(head_sha=head_sha, working_tree_hash=working_tree_hash)


async def _git_capture(cwd: Path, args: list[str]) -> tuple[str, str]:
    """Run ``git <args>`` in ``cwd``; return (stdout_text, error_msg).

    Mirrors the helper in :mod:`council_agent.handlers.get_diff` so
    the two paths share their normalisation rules (utf-8 with replace,
    truncated stderr excerpt, exit-code check).  Kept private so
    handlers and the watcher both pull through
    :func:`compute_diff_identity` rather than reaching into the helper.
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


async def compute_stand_identity(stand_dir: Path) -> DiffIdentity:
    """Identity of a whole task stand (ADR-046, M5.2).

    Legacy stand (the directory is the repo) → identical to
    :func:`compute_diff_identity` byte-for-byte, so existing cache keys
    survive. Container stand → ``head_sha`` mirrors the FIRST repo
    (sorted by name — same anchor the workflow persisted as the legacy
    ``base_commit``), and ``working_tree_hash`` is a sha256 over every
    repo's ``name\0head\0hash`` triplet, so a change in ANY repo flips
    the stand hash.
    """
    from council_agent.stand_layout import stand_repos

    repos = stand_repos(stand_dir)
    if not repos:
        raise GitIdentityError(
            "stand-layout", f"no git repositories under {stand_dir}",
        )
    if len(repos) == 1 and not repos[0].name:
        return await compute_diff_identity(stand_dir)
    hasher = hashlib.sha256()
    first_head = ""
    for repo in repos:
        identity = await compute_diff_identity(repo.path)
        if not first_head:
            first_head = identity.head_sha
        hasher.update(repo.name.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(identity.head_sha.encode("utf-8"))
        hasher.update(b"\x00")
        hasher.update(identity.working_tree_hash.encode("utf-8"))
        hasher.update(b"\x00")
    return DiffIdentity(
        head_sha=first_head, working_tree_hash=hasher.hexdigest(),
    )


__all__ = [
    "DiffIdentity",
    "GitIdentityError",
    "compute_diff_identity",
    "compute_stand_identity",
]
