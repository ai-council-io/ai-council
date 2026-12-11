"""Agent handler: tar the task working tree for Council-side analysis (T11.5.b).

ADR-027 amended (option C): task-local L1-L10 runs on Council, not the VM. The
agent only ships bytes — this handler tars the task's *analyzable source tree*
(``git ls-files --cached --others --exclude-standard`` = tracked + untracked but
non-ignored, so node_modules / .venv / build artefacts are excluded) at the
CURRENT working-tree state (uncommitted edits included). Council extracts it to a
scratch dir and runs the JSON-only report (T11.5.a). Shipping the full tree (vs
reconstruct-from-diff) is robust: Council's project clone is shallow at main HEAD,
so the task ``base_commit`` is not guaranteed present for a diff-apply.
"""

from __future__ import annotations

import asyncio
import io
import tarfile
from dataclasses import dataclass
from pathlib import Path

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    GetWorkTreeSnapshotRequest,
    GetWorkTreeSnapshotResponse,
)

from council_agent.stand_layout import prefix_rel_path, stand_repos
from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)

# Cap on the gzip'd tar shipped in a single RpcResponse. Source trees (without
# node_modules / .venv) fit comfortably; larger → loud error (streaming is a
# future optimisation, not a silent truncation).
_MAX_SNAPSHOT_BYTES = 50 * 1024 * 1024


@dataclass
class GetWorkTreeSnapshotOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: GetWorkTreeSnapshotResponse
    error: str = ""


def _err(msg: str) -> GetWorkTreeSnapshotOutcome:
    return GetWorkTreeSnapshotOutcome(GetWorkTreeSnapshotResponse(), error=msg)


async def _git(target_dir: Path, *args: str) -> tuple[int, bytes, str]:
    """Run a git command in *target_dir*; return (rc, stdout_bytes, stderr_text)."""
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(target_dir), *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    return proc.returncode or 0, out, err.decode("utf-8", "replace")


async def get_work_tree_snapshot(
    request: GetWorkTreeSnapshotRequest,
    *,
    work_dir: Path,
) -> GetWorkTreeSnapshotOutcome:
    """Tar the task's analyzable source tree (tracked + untracked-non-ignored)."""
    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return _err(task_id_err)

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return _err(
            f"refusing to snapshot: target path {target_dir} resolved "
            f"outside work_dir {work_dir_resolved}"
        )
    if not target_dir.exists():
        return _err(f"task directory does not exist: {target_dir}")
    repos = stand_repos(target_dir)
    if not repos:
        return _err(f"task directory is not a git repo: {target_dir}")
    multi = not (len(repos) == 1 and not repos[0].name)

    head_sha = ""
    buf = io.BytesIO()
    file_count = 0
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for repo in repos:
            # Tracked + untracked-non-ignored, NUL-separated for filenames
            # with spaces / newlines. ``--exclude-standard`` drops
            # .gitignore'd paths (node_modules …).
            rc, out, err = await _git(
                repo.path, "ls-files", "--cached", "--others",
                "--exclude-standard", "-z",
            )
            if rc != 0:
                prefix = f"repo {repo.name}: " if repo.name else ""
                return _err(f"{prefix}git ls-files failed: {err.strip()}")
            rel_paths = [p for p in out.split(b"\0") if p]

            # HEAD sha of the FIRST repo (legacy anchor) — empty (not an
            # error) when the repo has no commits yet.
            if not head_sha:
                rc_head, head_out, _head_err = await _git(
                    repo.path, "rev-parse", "HEAD",
                )
                head_sha = (
                    head_out.decode("utf-8", "replace").strip()
                    if rc_head == 0 else ""
                )

            for rel_b in rel_paths:
                rel = rel_b.decode("utf-8", "surrogateescape")
                abs_path = (repo.path / rel).resolve()
                # Defence-in-depth: a symlink whose target escapes the repo
                # must not leak files outside the workspace into the
                # snapshot.
                try:
                    abs_path.relative_to(repo.path)
                except ValueError:
                    continue
                if not abs_path.is_file():
                    continue  # dir / symlink-to-dir / deleted mid-race
                # The SAME rule get_diff applies to its paths, not a second
                # spelling of it. Council builds a task's overlay by keeping
                # exactly the analysed nodes whose path is IN that diff, so
                # the two must be one coordinate system — and a drift between
                # them yields an EMPTY overlay, which reads downstream as
                # "this task changed nothing" rather than as a broken
                # computation. Pinned from outside by
                # test_the_snapshot_and_the_diff_share_coordinates.py.
                arcname = prefix_rel_path(repo.name, rel)
                tar.add(abs_path, arcname=arcname, recursive=False)
                file_count += 1

        # Container stand: plain files at the root (generated intro,
        # M4.2) ride along so Council-side analysis sees them too.
        if multi:
            for entry in sorted(target_dir.iterdir(), key=lambda e: e.name):
                if entry.is_file() and not entry.is_symlink():
                    tar.add(entry, arcname=entry.name, recursive=False)
                    file_count += 1

    data = buf.getvalue()
    if len(data) > _MAX_SNAPSHOT_BYTES:
        return _err(
            f"work-tree snapshot too large: {len(data)} bytes exceeds the "
            f"{_MAX_SNAPSHOT_BYTES}-byte cap (streaming not yet supported)"
        )

    logger.info(
        "GetWorkTreeSnapshot",
        task_id=request.task_id, file_count=file_count, bytes=len(data),
    )
    return GetWorkTreeSnapshotOutcome(
        GetWorkTreeSnapshotResponse(
            snapshot_targz=data,
            head_sha=head_sha,
            file_count=file_count,
        ),
    )
