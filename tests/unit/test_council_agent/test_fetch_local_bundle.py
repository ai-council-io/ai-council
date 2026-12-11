"""Tests for the ``fetch_local_bundle`` handler (ADR-033).

Mirrors the layered approach from ``test_clone_repo.py``: real ``git``
binary, real bundle file, real on-disk clone — only the chunk queue is
faked because that part is the dispatcher's plumbing.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    BundleChunk,
    FetchLocalBundleRequest,
)
from council_agent.handlers.fetch_local_bundle import (
    FetchLocalBundleOutcome,
    fetch_local_bundle,
)


def _run_git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, **(env or {})},
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def real_bundle(tmp_path: Path) -> Iterator[tuple[bytes, str]]:
    """Build a real git repo + bundle the ``main`` branch.

    Yields ``(bundle_bytes, head_sha)``.  Bytes are read into memory
    because the handler consumes them through the chunk queue, not from
    disk; tests stream them in slices.
    """
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git_env = {
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    _run_git(upstream, "init", "--initial-branch=main", env=git_env)
    (upstream / "README.md").write_text("hello\n")
    _run_git(upstream, "add", "README.md", env=git_env)
    _run_git(upstream, "commit", "-m", "initial", env=git_env)
    head = _run_git(upstream, "rev-parse", "HEAD", env=git_env)
    bundle_file = tmp_path / "main.bundle"
    _run_git(upstream, "bundle", "create", str(bundle_file), "main", env=git_env)
    yield bundle_file.read_bytes(), head


def _put_bundle_in_queue(
    queue: asyncio.Queue[BundleChunk],
    request_id: str,
    payload: bytes,
    chunk_size: int = 4096,
) -> None:
    """Feed the chunk queue exactly the way the dispatcher would.

    Trailing ``eof=True`` chunk mirrors the orchestrator's streaming
    activity (one final empty terminator after the last data frame).
    """
    for offset in range(0, len(payload), chunk_size):
        queue.put_nowait(
            BundleChunk(
                request_id=request_id,
                data=payload[offset:offset + chunk_size],
            ),
        )
    queue.put_nowait(BundleChunk(request_id=request_id, eof=True))


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(branch="main"),
            work_dir=tmp_path,
            chunk_queue=queue,
        )
        assert isinstance(out, FetchLocalBundleOutcome)
        assert "task_id" in out.error

    async def test_disallowed_task_id_rejected_before_streaming(
        self, tmp_path: Path,
    ) -> None:
        """T10.4.followup-a uniformity pin: even though this handler
        already had a ``relative_to(work_dir)`` containment check, the
        regex whitelist now short-circuits BEFORE we touch the chunk
        queue at all — preserves the operator-facing «disallowed
        characters» error verbatim for cross-handler grep, and stops
        a malformed task_id from getting interpolated into log lines
        further downstream.
        """
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="bad;rm -rf /", branch="main"),
            work_dir=tmp_path,
            chunk_queue=queue,
        )
        assert "disallowed characters" in out.error
        # Queue was never drained — the handler returned before any
        # chunk handling. (Empty queue + no exceptions = OK.)
        assert queue.empty()

    async def test_empty_branch_rejected(self, tmp_path: Path) -> None:
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t1"),
            work_dir=tmp_path,
            chunk_queue=queue,
        )
        assert "branch" in out.error


@pytest.mark.asyncio
class TestStreaming:
    async def test_assembles_chunks_and_clones(
        self, tmp_path: Path, real_bundle: tuple[bytes, str],
    ) -> None:
        bundle_bytes, head_sha = real_bundle
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        _put_bundle_in_queue(queue, "req-1", bundle_bytes)

        work_dir = tmp_path / "agent-work"
        work_dir.mkdir()
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t1", branch="main"),
            work_dir=work_dir,
            chunk_queue=queue,
        )

        assert out.error == "", out.error
        target = work_dir / "task-t1"
        assert (target / ".git").is_dir()
        assert (target / "README.md").read_text() == "hello\n"
        assert out.response.head_sha == head_sha
        assert out.response.stand_path == str(target.resolve())
        # Synthetic origin must have been removed — clone path is now
        # remote-less, push uses an explicit URL set later.
        remotes_proc = subprocess.run(
            ["git", "-C", str(target), "remote"],
            capture_output=True, text=True, check=False,
        )
        assert remotes_proc.stdout.strip() == ""

    async def test_council_files_in_the_stand_stay_out_of_the_users_diff(
        self, tmp_path: Path, real_bundle: tuple[bytes, str],
    ) -> None:
        """A bundle-delivered stand ignores what Council writes into it, as a forge clone does.

        The task's ``.claude/settings.json`` is Council's own file; untracked, it reached the
        workspace diff — and the commit — of the first offline local-agent task (2026-10-29),
        because only CloneRepo wrote the excludes.
        """
        bundle_bytes, _ = real_bundle
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        _put_bundle_in_queue(queue, "req-ex", bundle_bytes)
        work_dir = tmp_path / "agent-work"
        work_dir.mkdir()

        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="tex", branch="main"),
            work_dir=work_dir,
            chunk_queue=queue,
        )

        assert out.error == "", out.error
        target = work_dir / "task-tex"
        (target / ".claude").mkdir()
        (target / ".claude" / "settings.json").write_text("{}")
        (target / "user-change.txt").write_text("mine\n")
        status = _run_git(target, "status", "--porcelain", "--untracked-files=all")
        assert status.splitlines() == ["?? user-change.txt"], status

    async def test_new_branch_clones_base_and_creates_feature(
        self, tmp_path: Path, real_bundle: tuple[bytes, str],
    ) -> None:
        # New-branch task: the bundle is built from the BASE (main); the agent
        # clones it then cuts the feature branch locally (the feature ref does
        # not exist in the bundle — this is the bug the old path hit).
        bundle_bytes, head_sha = real_bundle
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        _put_bundle_in_queue(queue, "req-nb", bundle_bytes)

        work_dir = tmp_path / "agent-work"
        work_dir.mkdir()
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(
                task_id="t1", branch="feature/new-thing", base_branch="main",
            ),
            work_dir=work_dir,
            chunk_queue=queue,
        )

        assert out.error == "", out.error
        target = work_dir / "task-t1"
        assert (target / ".git").is_dir()
        # HEAD landed on the freshly-created feature branch, off the base commit.
        current = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, check=False,
        )
        assert current.stdout.strip() == "feature/new-thing"
        assert out.response.head_sha == head_sha  # same commit as the base

    async def test_council_aborted_chunk_surfaces_error(
        self, tmp_path: Path,
    ) -> None:
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        queue.put_nowait(
            BundleChunk(request_id="r", error="bundle build went sideways", eof=True),
        )
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t1", branch="main"),
            work_dir=tmp_path,
            chunk_queue=queue,
        )
        assert "council aborted" in out.error
        assert "bundle build went sideways" in out.error

    async def test_empty_stream_rejected(self, tmp_path: Path) -> None:
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        queue.put_nowait(BundleChunk(request_id="r", eof=True))
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t1", branch="main"),
            work_dir=tmp_path,
            chunk_queue=queue,
        )
        assert "no data" in out.error

    async def test_idempotent_existing_clone(
        self, tmp_path: Path, real_bundle: tuple[bytes, str],
    ) -> None:
        bundle_bytes, head_sha = real_bundle
        work_dir = tmp_path / "agent-work"
        work_dir.mkdir()

        # First call lays the clone down.
        q1: asyncio.Queue[BundleChunk] = asyncio.Queue()
        _put_bundle_in_queue(q1, "r1", bundle_bytes)
        first = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t1", branch="main"),
            work_dir=work_dir,
            chunk_queue=q1,
        )
        assert first.error == ""

        # Second call should short-circuit; the chunks are still
        # delivered for symmetry with the dispatcher contract — handler
        # must drain them rather than blocking forever.
        q2: asyncio.Queue[BundleChunk] = asyncio.Queue()
        _put_bundle_in_queue(q2, "r2", bundle_bytes)
        second = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t1", branch="main"),
            work_dir=work_dir,
            chunk_queue=q2,
        )
        assert second.error == ""
        assert second.response.head_sha == head_sha
        # Queue drained.
        assert q2.empty()


class TestMultiRepoSubdir:
    """ADR-046 (M5.1.b): repo_name unpacks into a container-stand subdir."""

    async def test_repo_name_unpacks_into_subdir_stand_is_container(
        self, tmp_path: Path, real_bundle: tuple[bytes, str],
    ) -> None:
        bundle_bytes, head_sha = real_bundle
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        _put_bundle_in_queue(queue, "req-1", bundle_bytes)
        work_dir = tmp_path / "agent-work"
        work_dir.mkdir()
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t9", branch="main", repo_name="lib"),
            work_dir=work_dir,
            chunk_queue=queue,
        )
        assert out.error == "", out.error
        stand = work_dir / "task-t9"
        assert (stand / "lib" / ".git").is_dir()
        assert (stand / "lib" / "README.md").read_text() == "hello\n"
        assert out.response.stand_path == str(stand.resolve())
        assert out.response.head_sha == head_sha

    async def test_invalid_repo_name_rejected(self, tmp_path: Path) -> None:
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(task_id="t9", branch="main",
                                    repo_name="../evil"),
            work_dir=tmp_path,
            chunk_queue=queue,
        )
        assert "invalid repo_name" in out.error
