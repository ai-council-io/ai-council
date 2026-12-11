"""``FetchLocalBundle`` op handler (ADR-033).

Council streams a ``git bundle`` for a ``provider=local`` project that
could NOT be cloned through the standard forge path (no origin / no
matching ``forge_installation``).  The agent assembles the chunks into
a temp file, then runs ``git clone --branch=<branch> <bundle> <target>``
which mirrors the working-tree shape produced by ``CloneRepo``.

The chunk transport is a side-channel on the existing reverse-connect
``ControlChannel``: Council emits ``CouncilMessage.bundle_chunk`` frames
with the same ``request_id`` between the leading ``RpcRequest`` and the
agent's terminal ``RpcResponse``.  The dispatcher routes those frames
into a per-``request_id`` ``asyncio.Queue`` that this handler drains.

Why ``git clone`` from a bundle (not ``git fetch`` into an init'd dir):
``git clone <bundle>`` lays down a normal working tree with HEAD on the
named branch in one step.  Mirrors ``CloneRepoResponse`` semantics so
the workflow's downstream code stays oblivious to which transport
delivered the source.

Why drop the synthetic origin: ``git clone`` from a bundle file leaves
``origin = <local bundle path>``, which would be misleading after the
file is unlinked.  We strip it; the agent's later push uses
``git push <forge URL>`` with a credential helper anyway, so a missing
``origin`` is fine.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    BundleChunk,
    FetchLocalBundleRequest,
    FetchLocalBundleResponse,
)

from council_agent.handlers.clone_repo import write_council_excludes
from council_agent.intro_files import write_intro_files
from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)

# Repository-name gate for the multi-repo subdir mode (mirrors CloneRepo's).
_BUNDLE_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


# Hard cap on the assembled bundle size on disk.  1 GiB is well past
# the practical scale of a depth=full local working tree for the
# projects this product targets; anything larger almost certainly
# indicates a runaway upload.  Surfaces as a clean handler error rather
# than filling the VM disk silently.
_MAX_BUNDLE_BYTES = 1 * 1024 * 1024 * 1024

# Hard cap on inactivity between chunks.  10 minutes covers a slow
# uplink + heavy bundle build on the Council side; longer than that
# almost certainly means the dispatch RPC died and the matching
# RpcResponse will never be expected.  Failing here lets the orchestrator
# surface a clean abandon rather than the workflow hanging on the
# Temporal heartbeat timeout.
_INTER_CHUNK_TIMEOUT_SECONDS = 600.0

# Hard cap on ``git clone`` from the assembled bundle.  Cloning from a
# local file is fast; 5 minutes is generous and matches the network-clone
# path in handlers/clone_repo.py for symmetry.
_GIT_CLONE_TIMEOUT_SECONDS = 300.0


@dataclass
class FetchLocalBundleOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse.

    Same shape contract as ``CloneRepoOutcome``: the response field is
    populated even on error so Council's switch on the oneof branch
    keeps working.
    """

    response: FetchLocalBundleResponse
    error: str = ""


async def fetch_local_bundle(
    request: FetchLocalBundleRequest,
    *,
    work_dir: Path,
    chunk_queue: asyncio.Queue[BundleChunk],
) -> FetchLocalBundleOutcome:
    """Assemble chunks → bundle file → ``git clone`` into the task dir."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return FetchLocalBundleOutcome(
            FetchLocalBundleResponse(), error=task_id_err,
        )
    if not request.branch:
        return FetchLocalBundleOutcome(
            FetchLocalBundleResponse(), error="branch is required",
        )

    stand_dir = (work_dir / f"task-{request.task_id}").resolve()
    target_dir = stand_dir
    if request.repo_name:
        # ADR-046 (M5.1): multi-repo task — the bundle unpacks into a
        # subdirectory of the container stand; the reported stand_path
        # stays the container.
        if not _BUNDLE_REPO_NAME_RE.match(request.repo_name):
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(),
                error=f"invalid repo_name: {request.repo_name!r}",
            )
        target_dir = (stand_dir / request.repo_name).resolve()
    # Defence-in-depth: target stays inside work_dir.
    try:
        target_dir.relative_to(work_dir.resolve())
    except ValueError:
        return FetchLocalBundleOutcome(
            FetchLocalBundleResponse(),
            error=(
                f"refusing to extract bundle: target {target_dir} resolved "
                f"outside work_dir {work_dir.resolve()}"
            ),
        )
    stand_path_str = str(stand_dir if request.repo_name else target_dir)

    if target_dir.exists() and (target_dir / ".git").exists():
        # Idempotent re-fetch: bundle is regenerated per dispatch on
        # Council, but the agent already has a populated clone.  Drain
        # the queue (so chunks don't pile up in memory) and report the
        # current HEAD, mirroring CloneRepo's idempotent path.
        await _drain_remaining_chunks(chunk_queue)
        head_sha = await _git_head_sha(target_dir)
        if not head_sha:
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(),
                error=(
                    f"target directory exists but git rev-parse failed: "
                    f"{target_dir}"
                ),
            )
        logger.info(
            "FetchLocalBundle: target already populated, returning current HEAD",
            task_id=request.task_id,
            stand_path=stand_path_str,
            head_sha=head_sha,
        )
        return FetchLocalBundleOutcome(
            FetchLocalBundleResponse(stand_path=stand_path_str, head_sha=head_sha),
        )
    if target_dir.exists():
        # Exists but not a git repo — hostile state, refuse to overwrite.
        await _drain_remaining_chunks(chunk_queue)
        return FetchLocalBundleOutcome(
            FetchLocalBundleResponse(),
            error=(
                f"target directory exists and is not a git repo: {target_dir}"
                " — refuse to overwrite (call DeleteTask first)"
            ),
        )

    # Drain chunks into a temp bundle file.  delete=False because we
    # close it before passing the path to ``git clone``; cleanup is
    # explicit in the ``finally`` block below.
    fd, bundle_path = tempfile.mkstemp(prefix="ai-council-bundle-", suffix=".bundle")
    bytes_written = 0
    try:
        with os.fdopen(fd, "wb") as out:
            try:
                while True:
                    try:
                        chunk = await asyncio.wait_for(
                            chunk_queue.get(), timeout=_INTER_CHUNK_TIMEOUT_SECONDS,
                        )
                    except TimeoutError:
                        return FetchLocalBundleOutcome(
                            FetchLocalBundleResponse(),
                            error=(
                                "bundle stream stalled: no chunk for "
                                f"{int(_INTER_CHUNK_TIMEOUT_SECONDS)}s"
                            ),
                        )
                    if chunk.error:
                        return FetchLocalBundleOutcome(
                            FetchLocalBundleResponse(),
                            error=f"council aborted bundle stream: {chunk.error}",
                        )
                    if chunk.data:
                        bytes_written += len(chunk.data)
                        if bytes_written > _MAX_BUNDLE_BYTES:
                            return FetchLocalBundleOutcome(
                                FetchLocalBundleResponse(),
                                error=(
                                    f"bundle exceeds {_MAX_BUNDLE_BYTES} byte cap "
                                    f"({bytes_written} received)"
                                ),
                            )
                        out.write(chunk.data)
                    if chunk.eof:
                        break
            except asyncio.CancelledError:
                # Stream cancelled (agent shutting down, session reset).
                # Bubble out — the outer dispatcher cleanup will unlink.
                raise

        if bytes_written == 0:
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(),
                error="bundle stream contained no data",
            )

        logger.info(
            "FetchLocalBundle: chunks assembled",
            task_id=request.task_id,
            bytes=bytes_written,
            bundle_path=bundle_path,
        )

        # Run ``git clone`` from the bundle.  Bundles ARE valid git
        # remotes — git treats the file URL as a local mirror and
        # produces a normal working tree.  For a NEW-branch task the bundle
        # was built from ``base_branch`` (the feature ref doesn't exist yet),
        # so we clone the base then create the feature branch locally.
        new_branch_mode = bool(
            request.base_branch and request.base_branch != request.branch,
        )
        clone_ref = request.base_branch if new_branch_mode else request.branch
        clone_rc, stderr = await _git_clone_from_bundle(
            bundle_path, clone_ref, target_dir,
        )
        if clone_rc != 0:
            # Best-effort cleanup: a failed clone may have created a
            # partial directory tree that would trip the "exists and
            # not a git repo" guard on the next retry.
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(),
                error=f"git clone from bundle failed (exit={clone_rc}): {_tail(stderr, 20)}",
            )

        if new_branch_mode:
            # Cut the feature branch off the freshly-cloned base (no remote
            # push — mirrors CloneRepo's base_branch handling).
            br_rc, br_stderr = await _git_create_branch(target_dir, request.branch)
            if br_rc != 0:
                if target_dir.exists():
                    shutil.rmtree(target_dir, ignore_errors=True)
                return FetchLocalBundleOutcome(
                    FetchLocalBundleResponse(),
                    error=(
                        f"git checkout -b {request.branch!r} failed "
                        f"(exit={br_rc}): {_tail(br_stderr, 20)}"
                    ),
                )

        await _settle_clone(target_dir)

        head_sha = await _git_head_sha(target_dir)
        if not head_sha:
            return FetchLocalBundleOutcome(
                FetchLocalBundleResponse(stand_path=stand_path_str),
                error="bundle clone succeeded but HEAD SHA could not be resolved",
            )

        if request.repo_name:
            # M5.3: multi-repo stand — Council-composed intro at the root.
            write_intro_files(stand_dir, request.intro_markdown)

        logger.info(
            "FetchLocalBundle: success",
            task_id=request.task_id,
            stand_path=stand_path_str,
            head_sha=head_sha,
        )
        return FetchLocalBundleOutcome(
            FetchLocalBundleResponse(stand_path=stand_path_str, head_sha=head_sha),
        )
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(bundle_path)


async def _settle_clone(target_dir: Path) -> None:
    """Turn a fresh bundle clone into a stand: no synthetic origin, Council's ignores."""
    # Strip the synthetic ``origin`` (points at the now-doomed
    # bundle file).  Best-effort: if removal fails for an exotic
    # reason, the clone is still usable; later push will set its
    # own remote anyway.
    await _git_remote_remove_origin(target_dir)
    # The same ignores a forge clone gets: Council writes .claude/ and .attachments/
    # into the stand, and without them those reach the task's diff and commit.
    write_council_excludes(target_dir)


async def _drain_remaining_chunks(queue: asyncio.Queue[BundleChunk]) -> None:
    """Empty the chunk queue when we are short-circuiting (idempotent path).

    Council still emitted bytes; we accept and discard them so the
    in-flight registry on the dispatcher side does not back up.  Stops
    on the EOF marker or on any error chunk.
    """
    while True:
        try:
            chunk = await asyncio.wait_for(
                queue.get(), timeout=_INTER_CHUNK_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            return
        if chunk.eof or chunk.error:
            return


async def _git_clone_from_bundle(
    bundle_path: str, branch: str, target_dir: Path,
) -> tuple[int, str]:
    """Run ``git clone --branch=<b> <bundle> <target>`` with a timeout."""
    proc = await asyncio.create_subprocess_exec(
        "git", "clone", f"--branch={branch}", bundle_path, str(target_dir),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr_bytes = await asyncio.wait_for(
            proc.communicate(), timeout=_GIT_CLONE_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        proc.kill()
        with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
            await asyncio.wait_for(proc.wait(), timeout=5.0)
        return -1, (
            f"Operation timed out after {int(_GIT_CLONE_TIMEOUT_SECONDS)}s: "
            "aborted by agent"
        )
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, stderr_bytes.decode("utf-8", errors="replace").strip()


async def _git_create_branch(repo: Path, branch: str) -> tuple[int, str]:
    """``git -C <repo> checkout -b <branch>`` — cut the feature branch off the
    cloned base. Returns (rc, stderr)."""
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(repo), "checkout", "-b", branch,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr_bytes = await proc.communicate()
    rc = proc.returncode if proc.returncode is not None else -1
    return rc, stderr_bytes.decode("utf-8", errors="replace").strip()


async def _git_remote_remove_origin(repo: Path) -> None:
    """Best-effort ``git -C <repo> remote remove origin``.

    Failure is logged at WARN but never surfaces to Council — the clone
    is already usable; a leftover synthetic origin is cosmetic.
    """
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(repo), "remote", "remove", "origin",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    _, stderr_bytes = await proc.communicate()
    if proc.returncode != 0:
        logger.warning(
            "FetchLocalBundle: failed to drop synthetic origin (cosmetic)",
            stderr=stderr_bytes.decode("utf-8", errors="replace").strip(),
        )


async def _git_head_sha(repo: Path) -> str:
    """Return the repo's current HEAD SHA, or empty string on failure."""
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(repo), "rev-parse", "HEAD",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout_bytes, _ = await proc.communicate()
    if proc.returncode != 0:
        return ""
    return stdout_bytes.decode("utf-8", errors="replace").strip()


def _tail(text: str, max_lines: int) -> str:
    """Return at most ``max_lines`` trailing lines of ``text``."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    return "\n".join(lines[-max_lines:])
