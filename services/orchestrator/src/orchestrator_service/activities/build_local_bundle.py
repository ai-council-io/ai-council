"""Helpers for building a ``git bundle`` from a host-mounted local project (ADR-033).

Sole consumer is the combined ``dispatch_local_bundle`` activity (see
``activities/dispatch_local_bundle.py``).  This module is **not**
registered as a Temporal activity — bundle build and bundle stream live
in a single retry unit so the bundle file's lifecycle is tied to the
activity that actually consumes it.  Splitting the steps as separate
activities led to a retry-after-unlink deadlock (review of velvet-tumbling-sunrise plan).

Bundle scope: all commits reachable from ``<branch>`` plus the ref
itself.  Working-tree changes (uncommitted edits, untracked files) are
NOT included — bundles are git-history primitives and the workspace
task starts from a committed state.

Lifecycle: caller creates the temp bundle file via ``tempfile.mkstemp``
and is responsible for ``os.unlink`` in its own ``finally``.

Heartbeats: NOT emitted from here.  The combined dispatch activity is
the Temporal-registered unit and runs its own heartbeat loop covering
the entire build → stream → cleanup window.  Adding a second loop here
would just duplicate frames.

Errors-as-data: ``error`` non-empty when ``git bundle`` fails (bad
branch, corrupt repo, disk full).  Caller surfaces the message via
the same abandoned-state path that CloneRepo failures use today.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ai_council_shared.git_branches.runner import GIT_TIMEOUT_SECONDS, SAFE_DIRECTORY_FLAGS
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout

logger = logging.getLogger(__name__)

# Hard cap on a single ``git bundle`` invocation.  Five minutes covers a
# multi-thousand-commit history at the depth we use; anything longer is
# almost certainly a stuck subprocess (disk full, kernel I/O wedge) we
# want to abort rather than tie up the workflow.
_BUNDLE_SUBPROCESS_TIMEOUT_SECONDS = 300.0



@dataclass
class BuildLocalBundleResult:
    """Outcome of one bundle build.

    On success: ``bundle_path`` points at a temp file holding the bundle;
    ``head_sha`` is the local repo's resolved branch tip; ``size_bytes``
    is the file size for progress logging.  ``error`` is empty.

    On failure: ``error`` is set, ``bundle_path`` is empty, the temp file
    has been removed.  Caller treats this as a non-retryable failure
    (bundle errors are operator-environment issues, not transport).
    """

    bundle_path: str = ""
    head_sha: str = ""
    size_bytes: int = 0
    error: str = ""


async def build_local_bundle(
    repo_path: Path, branch: str,
) -> BuildLocalBundleResult:
    """Run ``git bundle create`` on the host-mounted working tree.

    ``repo_path`` is the validated absolute path to the project's working
    tree (the caller already enforced it is under ``settings.projects_dir``).
    ``branch`` is the bundle's single ref.

    The temp bundle file is created with ``mkstemp`` (fd closed
    immediately) and its path returned.  Cleanup is the caller's
    responsibility on success; on failure paths inside this function
    we unlink before returning so partial files do not accumulate.
    """
    head_sha, refusal = await _resolve_bundle_tip(repo_path, branch)
    if refusal:
        return BuildLocalBundleResult(error=refusal)

    fd, bundle_path = tempfile.mkstemp(prefix="ai-council-bundle-", suffix=".bundle")
    os.close(fd)

    rc, stderr_text = await _run_git_bundle(repo_path, bundle_path, branch)

    if rc != 0:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(bundle_path)
        return BuildLocalBundleResult(
            error=f"git bundle failed (exit={rc}): {_tail(stderr_text, 20)}",
        )

    try:
        size_bytes = os.path.getsize(bundle_path)
    except OSError as exc:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(bundle_path)
        return BuildLocalBundleResult(error=f"bundle stat failed: {exc}")

    return BuildLocalBundleResult(
        bundle_path=bundle_path,
        head_sha=head_sha,
        size_bytes=size_bytes,
    )


async def _resolve_bundle_tip(repo_path: Path, branch: str) -> tuple[str, str]:
    """Return ``(head_sha, "")`` for a tree a bundle can be cloned from, or ``("", refusal)``.

    A shallow clone is refused: its bundle names the tip but not the parent the
    clone never fetched, and the agent's ``git clone`` of it fails with "remote did
    not send all necessary objects". The check covers the whole repository, so an
    orphan branch of a shallow clone — whose bundle would clone — is refused too.
    When git cannot answer whether the tree is shallow, the build goes ahead.
    """
    if not branch:
        return "", "branch is required"
    if not (repo_path / ".git").exists():
        return "", f"not a git repository: {repo_path}"
    head_sha = await _git_rev_parse(repo_path, branch)
    if not head_sha:
        return "", (
            f"unknown branch {branch!r} in {repo_path} — "
            "the workspace task cannot bundle a ref that does not exist"
        )
    if await _git_rev_parse(repo_path, "--is-shallow-repository") == "true":
        return "", (
            f"the project at {repo_path} is a shallow clone (git clone --depth), "
            "so its history cannot be handed to the agent — run "
            "`git fetch --unshallow` in the project's directory on the host, "
            "then start the task again"
        )
    return head_sha, ""


async def _git_rev_parse(repo: Path, ref: str) -> str:
    """Return ``git rev-parse <ref>`` or empty string on any failure, a stopped one included."""
    proc = await asyncio.create_subprocess_exec(
        "git", *SAFE_DIRECTORY_FLAGS,
        "-C", str(repo), "rev-parse", ref,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with reaped(proc):
        try:
            stdout_bytes, _ = await asyncio.wait_for(
                proc.communicate(), timeout=bounded_timeout(GIT_TIMEOUT_SECONDS),
            )
        except TimeoutError:
            logger.warning("git rev-parse %s timed out in %s", ref, repo)
            return ""
    if proc.returncode != 0:
        return ""
    return stdout_bytes.decode("utf-8", errors="replace").strip()


async def _run_git_bundle(
    repo: Path, bundle_path: str, branch: str,
) -> tuple[int, str]:
    """Invoke ``git bundle create``, stopped at its own limit or the activity's, whichever is first."""
    proc = await asyncio.create_subprocess_exec(
        "git", *SAFE_DIRECTORY_FLAGS,
        "-C", str(repo), "bundle", "create", bundle_path, branch,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    budget = bounded_timeout(_BUNDLE_SUBPROCESS_TIMEOUT_SECONDS)
    async with reaped(proc):
        try:
            _, stderr_bytes = await asyncio.wait_for(proc.communicate(), timeout=budget)
        except TimeoutError:
            return -1, (
                f"Operation timed out after {int(budget)}s: aborted by orchestrator"
            )
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, stderr_bytes.decode("utf-8", errors="replace").strip()


def _tail(text: str, max_lines: int) -> str:
    """Return at most ``max_lines`` trailing lines of ``text``."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    return "\n".join(lines[-max_lines:])
