"""``Commit`` op handler (T8.2.d.1.a, ADR-024/025).

Stages every working-tree change (``git add -A``) and creates a commit
with the operator-supplied message. GPG signing is auto-detected via
``git config --get user.signingkey``: if a key is configured, ``-S`` is
appended to the commit invocation. No client knob — fully transparent
(matches roadmap §P8.2 «signed commits (if a GPG key exists on the VM)»).

The agent uses subprocess argv (NOT a shell string) for every git
invocation so embedded quotes / newlines / shell metas in the commit
message are safe — multi-line bodies pass through verbatim.

Error categories surfaced via ``CommitOutcome.error``:

  * Validation — empty/whitespace task_id, disallowed task_id chars,
    missing task directory, empty/whitespace message.
  * Working tree clean — ``git commit`` exits non-zero with «nothing
    to commit, working tree clean»; we surface the git stderr verbatim
    so api-gateway can render 400 «no changes to commit».
  * GPG signing failed — the agent attempted ``-S`` but the key was
    missing from the keyring or gpg-agent refused. Stderr telegraphs
    «gpg failed to sign the data» / similar; surfaced verbatim.
  * Generic git failure — anything else (filesystem error, corrupt
    index) bubbles via the same channel.
"""
from __future__ import annotations

import asyncio
import subprocess
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    CommitRequest,
    CommitResponse,
)

from council_agent.stand_layout import StandRepo, split_path_filter, stand_repos
from council_agent.task_id_validation import validate_task_id
from council_agent.task_identity import TaskIdentities, TaskIdentity, TaskIdentityUnavailableError

logger = structlog.get_logger(__name__)


# Hard cap for git subprocess output. Real ``git commit`` output is
# tiny (~1 KiB on success; failures rarely above 16 KiB). Cap protects
# against pathological repos / hooks that flood stderr.
_MAX_OUTPUT_BYTES = 64 * 1024


@dataclass
class CommitOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: CommitResponse
    error: str = ""


def _make_outcome(error: str) -> CommitOutcome:
    """Failure outcome with empty response payload + the given error."""
    return CommitOutcome(CommitResponse(), error=error)


async def commit_as_owner(
    request: CommitRequest, *, work_dir: Path, identities: TaskIdentities,
) -> CommitOutcome:
    """Commit as the task's owner (RN-3.1): author and committer are whom Council vouches for.

    Without that answer nothing is committed — the sentence says why. The machine's signature is
    never the fallback.
    """
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return _make_outcome(task_id_err)
    try:
        owner = await identities.acquire(request.task_id)
    except TaskIdentityUnavailableError as exc:
        return _make_outcome(str(exc))
    return await commit(request, work_dir=work_dir, author=owner)


def _signed_by(author: TaskIdentity | None) -> list[str]:
    """``git -c`` options naming the author and committer, or none to keep the repository's own."""
    if author is None:
        return []
    return ["-c", f"user.name={author.git_name}", "-c", f"user.email={author.git_email}"]


async def commit(
    request: CommitRequest, *, work_dir: Path, author: TaskIdentity | None = None,
) -> CommitOutcome:
    """Stage all changes + create commit + return SHA / subject / signed flag.

    ``author`` signs it (author and committer); None keeps the repository's configured identity.
    """
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return _make_outcome(task_id_err)

    message = request.message
    if not message or not message.strip():
        return _make_outcome("message is required")

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return _make_outcome(
            f"refusing to commit: target path {target_dir} resolved "
            f"outside work_dir {work_dir_resolved}"
        )
    if not target_dir.exists():
        return _make_outcome(f"task directory does not exist: {target_dir}")

    # ADR-046 (M5.2): multi-repo container stand — stage + commit in
    # every repository that has matching changes, one commit per repo
    # with the same message (commits stay scoped per repository).
    repos = stand_repos(target_dir)
    if not repos:
        return _make_outcome(f"task directory is not a git repo: {target_dir}")
    if not (len(repos) == 1 and not repos[0].name):
        return await _commit_multi(request, repos, message, author)

    # Detect signing key — `-S` only when configured. This call is
    # cheap (single git config lookup) and never blocks commit on its
    # own failure (no key configured is the common case, returns
    # exit-code 1 with empty stdout).
    signing_key = await _read_signing_key(target_dir)
    use_sign = bool(signing_key)

    logger.info(
        "Commit: starting",
        task_id=request.task_id, target_dir=str(target_dir),
        message_first_line=message.splitlines()[0] if message else "",
        signing=use_sign,
    )

    # Step 1: stage. Two modes:
    #   * ``staged_paths`` empty → ``git add -A`` (legacy "commit
    #     everything" behaviour).
    #   * ``staged_paths`` non-empty → ``git add -- <validated paths>``
    #     so only those files land in the commit; the rest stay dirty
    #     in the working tree for a follow-up commit.
    # Each path is validated against the task directory boundary
    # before reaching git: absolute paths and parent-traversal escapes
    # are rejected so a malicious caller can't stage files outside the
    # task stand. We resolve symlinks too — git itself happily follows
    # them, so the boundary check has to mirror that semantic.
    staged_paths = list(request.staged_paths)
    if staged_paths:
        validated_paths: list[str] = []
        for raw_path in staged_paths:
            err = _validate_staged_path(raw_path, target_dir)
            if err:
                return _make_outcome(err)
            validated_paths.append(raw_path)
        rc, stderr = await _git(
            target_dir, "add", "--", *validated_paths,
        )
        if rc != 0:
            return _make_outcome(
                f"git add -- <paths> failed (exit {rc}): "
                f"{stderr.strip() or '<no stderr>'}"
            )
    else:
        rc, stderr = await _git(target_dir, "add", "-A")
        if rc != 0:
            return _make_outcome(
                f"git add -A failed (exit {rc}): "
                f"{stderr.strip() or '<no stderr>'}"
            )

    # Step 2: commit. Use argv (no shell) so the message is safe.
    commit_argv: list[str] = [*_signed_by(author), "commit", "-m", message]
    if use_sign:
        commit_argv.append("-S")
    rc, stderr = await _git(target_dir, *commit_argv)
    if rc != 0:
        # ``git commit`` prints the diagnostic to stdout for the
        # nothing-to-commit case and to stderr for genuine failures
        # (signing, hook abort). Read both so the surfaced message is
        # always informative.
        return _make_outcome(_format_commit_failure(rc, stderr))

    # Step 3: read the new HEAD SHA + subject. Both are tiny — single
    # subprocess each, no streaming.
    rc, sha_out = await _git(target_dir, "rev-parse", "HEAD")
    if rc != 0:
        return _make_outcome(
            f"git rev-parse HEAD failed after commit (exit {rc}): "
            f"{sha_out.strip() or '<no stderr>'}"
        )
    commit_sha = sha_out.strip()

    rc, subject_out = await _git(target_dir, "log", "-1", "--format=%s")
    if rc != 0:
        return _make_outcome(
            f"git log -1 --format=%s failed after commit (exit {rc}): "
            f"{subject_out.strip() or '<no stderr>'}"
        )
    commit_subject = subject_out.strip()

    logger.info(
        "Commit: completed",
        task_id=request.task_id, commit_sha=commit_sha[:12],
        signed=use_sign,
    )
    return CommitOutcome(
        CommitResponse(
            commit_sha=commit_sha,
            commit_subject=commit_subject,
            signed=use_sign,
        ),
    )




async def _commit_multi(
    request: CommitRequest, repos: list[StandRepo], message: str, author: TaskIdentity | None,
) -> CommitOutcome:
    """Commit the same message in every repo with matching changes.

    ``staged_paths`` come project-root-relative and are split by their
    repo-name prefix; a repo with no matching paths (or, without a
    filter, a clean working tree) is skipped. All-repos-clean surfaces
    the canonical «nothing to commit» phrase so the api-gateway status
    mapper keeps working. The response's scalar fields mirror the FIRST
    committed repo (aggregation order = sorted repo names).
    """
    staged_paths = list(request.staged_paths)
    per_repo = split_path_filter(staged_paths, repos)
    committed: list[tuple[str, str, str, bool]] = []  # name, sha, subject, signed
    errors: list[str] = []
    for repo in repos:
        repo_paths = [p for p in per_repo.get(repo.name, []) if p != "."]
        if staged_paths and repo.name not in per_repo:
            continue
        signing_key = await _read_signing_key(repo.path)
        use_sign = bool(signing_key)
        if repo_paths:
            for raw_path in repo_paths:
                err = _validate_staged_path(raw_path, repo.path)
                if err:
                    return _make_outcome(f"repo {repo.name}: {err}")
            rc, out = await _git(repo.path, "add", "--", *repo_paths)
            if rc != 0:
                return _make_outcome(
                    f"repo {repo.name}: git add failed (exit {rc}): "
                    f"{out.strip() or '<no output>'}"
                )
        else:
            rc, out = await _git(repo.path, "add", "-A")
            if rc != 0:
                return _make_outcome(
                    f"repo {repo.name}: git add -A failed (exit {rc}): "
                    f"{out.strip() or '<no output>'}"
                )
        # Anything staged? Clean repos are skipped, not failed.
        rc, _out = await _git(repo.path, "diff", "--cached", "--quiet")
        if rc == 0:
            continue
        commit_argv: list[str] = [*_signed_by(author), "commit", "-m", message]
        if use_sign:
            commit_argv.append("-S")
        rc, out = await _git(repo.path, *commit_argv)
        if rc != 0:
            errors.append(
                f"repo {repo.name}: {_format_commit_failure(rc, out)}",
            )
            continue
        rc, sha_out = await _git(repo.path, "rev-parse", "HEAD")
        sha = sha_out.strip() if rc == 0 else ""
        rc, subj_out = await _git(repo.path, "log", "-1", "--format=%s")
        subject = subj_out.strip() if rc == 0 else ""
        committed.append((repo.name, sha, subject, use_sign))

    if errors:
        return _make_outcome("; ".join(errors))
    if not committed:
        return _make_outcome(
            "nothing to commit (working tree clean): no repository had "
            "matching changes",
        )
    first_name, first_sha, first_subject, first_signed = committed[0]
    logger.info(
        "Commit: multi-repo completed",
        task_id=request.task_id,
        repos_committed=[name for name, *_ in committed],
        first_repo=first_name,
        first_sha=first_sha[:12],
    )
    return CommitOutcome(
        CommitResponse(
            commit_sha=first_sha,
            commit_subject=first_subject,
            signed=any(sig for *_, sig in committed),
        ),
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


async def _read_signing_key(target_dir: Path) -> str:
    """Return the configured ``user.signingkey`` or empty string.

    ``git config --get`` exits 1 (not 0) when the key is missing — we
    treat that as "no key configured", NOT an error.
    """
    rc, stdout = await _git(target_dir, "config", "--get", "user.signingkey")
    if rc != 0:
        return ""
    return stdout.strip()


async def _git(target_dir: Path, *args: str) -> tuple[int, str]:
    """Run ``git`` with ``args`` in ``target_dir``; return (returncode, output).

    ``output`` is the combined stdout+stderr text — sufficient for
    surfacing diagnostics back to Council. The cap protects against
    pathological floods. Captures via ``subprocess.PIPE`` and decodes
    UTF-8 with replace so binary noise (rare) doesn't crash the read.
    """
    proc = await asyncio.create_subprocess_exec(
        "git", *args,
        cwd=str(target_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    raw = b""
    if proc.stdout is not None:
        raw = await proc.stdout.read(_MAX_OUTPUT_BYTES + 1)
    await proc.wait()
    text = raw.decode("utf-8", errors="replace")
    if len(raw) > _MAX_OUTPUT_BYTES:
        text = text[:_MAX_OUTPUT_BYTES] + "\n[truncated]"
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, text


def _validate_staged_path(raw: str, target_dir: Path) -> str:
    """Return an error string when ``raw`` cannot be safely staged.

    Empty string return = path is fine. Rules:

      * Path must be a non-empty string.
      * Absolute paths are rejected (caller must pass repo-relative).
      * The resolved path (after joining with ``target_dir``) must
        stay inside ``target_dir`` — guards against ``..`` traversal
        and symlink escapes.

    NB: We do NOT require the path to exist. ``git add -A`` happily
    stages deletions of paths that no longer exist on disk; explicit
    per-file staging needs the same affordance so an operator can
    commit "delete file X" by passing X in ``staged_paths``.
    """
    if not raw or not raw.strip():
        return "staged_paths entry must be a non-empty string"
    if Path(raw).is_absolute():
        return (
            f"staged path must be repo-relative, not absolute: {raw!r}"
        )
    candidate = (target_dir / raw).resolve()
    target_resolved = target_dir.resolve()
    try:
        candidate.relative_to(target_resolved)
    except ValueError:
        return (
            f"refusing to stage: path {raw!r} resolved outside the task "
            f"directory ({target_resolved})"
        )
    return ""


_NOTHING_TO_COMMIT_HINTS = (
    "nothing to commit",
    "no changes added to commit",
    "working tree clean",
    "nothing added to commit",
)


def _format_commit_failure(rc: int, output: str) -> str:
    """Translate a non-zero ``git commit`` exit into a CommitOutcome.error.

    Preserves the git diagnostic verbatim so Council can render a
    meaningful error to the operator. Recognises the ``nothing to
    commit`` family and ensures that wording is present in the error
    string regardless of git's exact phrasing — api-gateway's status
    mapper (T8.2.d.1.b) keys off it for the 400 INVALID_ARGUMENT path.
    """
    cleaned = output.strip() or "<no output>"
    lowered = cleaned.lower()
    if any(hint in lowered for hint in _NOTHING_TO_COMMIT_HINTS):
        # Normalise the wording so downstream layers can match a single
        # canonical phrase. Keep the original git output appended for
        # operator clarity.
        return f"nothing to commit (working tree clean): {cleaned}"
    return f"git commit failed (exit {rc}): {cleaned}"


# Re-exported for tests that want to assert on the canonical phrase
# without duplicating the constant.
NOTHING_TO_COMMIT_HINTS = _NOTHING_TO_COMMIT_HINTS


# Imported lazily by the dispatcher to avoid pulling subprocess into
# the import graph until the agent actually wires it.
__all__ = ["CommitOutcome", "NOTHING_TO_COMMIT_HINTS", "commit", "commit_as_owner"]


# `subprocess` re-export keeps the module's import surface searchable
# (mirrors the convention in `exec.py`); the actual subprocess use is
# all async. No need to use it directly elsewhere.
_ = subprocess
