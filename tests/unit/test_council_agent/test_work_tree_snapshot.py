"""Tests for the GetWorkTreeSnapshot agent handler (T11.5.b).

Real git fixture: a task repo with tracked + untracked + .gitignored files.
Asserts the snapshot tar contains tracked + untracked-non-ignored source at the
CURRENT working-tree state (uncommitted edits included), and EXCLUDES ignored
paths (node_modules) and the .git dir.
"""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import GetWorkTreeSnapshotRequest
from council_agent.handlers.work_tree_snapshot import get_work_tree_snapshot


def _run_git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    result = subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True,
        check=False, env=env,
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def task_repo(tmp_path: Path) -> tuple[Path, Path]:
    """Build a task repo under ``<work_dir>/task-abc`` with mixed file states."""
    work_dir = tmp_path / "dev"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    _run_git(task_dir, "init", "-b", "main")
    (task_dir / "src").mkdir()
    (task_dir / "src" / "app.py").write_text("print('committed')\n")
    (task_dir / ".gitignore").write_text("node_modules/\n*.log\n")
    _run_git(task_dir, "add", "-A")
    _run_git(task_dir, "commit", "-m", "base")
    # Uncommitted edit to a tracked file (must reflect working-tree, not HEAD).
    (task_dir / "src" / "app.py").write_text("print('edited in working tree')\n")
    # Untracked, non-ignored source (must be INCLUDED).
    (task_dir / "src" / "new_module.py").write_text("VALUE = 42\n")
    # Ignored paths (must be EXCLUDED).
    (task_dir / "node_modules").mkdir()
    (task_dir / "node_modules" / "junk.js").write_text("// vendored\n")
    (task_dir / "debug.log").write_text("noise\n")
    return work_dir, task_dir


def _extract(targz: bytes) -> dict[str, str]:
    members: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(targz), mode="r:gz") as tar:
        for m in tar.getmembers():
            if m.isfile():
                f = tar.extractfile(m)
                assert f is not None
                members[m.name] = f.read().decode()
    return members


@pytest.mark.asyncio
class TestSnapshotContents:
    async def test_includes_tracked_untracked_excludes_ignored(
        self, task_repo: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo
        outcome = await get_work_tree_snapshot(
            GetWorkTreeSnapshotRequest(task_id="abc"), work_dir=work_dir,
        )
        assert outcome.error == ""
        files = _extract(outcome.response.snapshot_targz)

        # Tracked (edited) + untracked-non-ignored + .gitignore itself present.
        assert "src/app.py" in files
        assert "src/new_module.py" in files
        assert ".gitignore" in files
        # Working-tree content, NOT the committed version.
        assert files["src/app.py"] == "print('edited in working tree')\n"
        assert files["src/new_module.py"] == "VALUE = 42\n"
        # Ignored + git-meta excluded.
        assert "node_modules/junk.js" not in files
        assert "debug.log" not in files
        assert not any(name.startswith(".git/") for name in files)

    async def test_file_count_and_head_sha(
        self, task_repo: tuple[Path, Path],
    ) -> None:
        work_dir, task_dir = task_repo
        outcome = await get_work_tree_snapshot(
            GetWorkTreeSnapshotRequest(task_id="abc"), work_dir=work_dir,
        )
        # 3 analyzable files: src/app.py, src/new_module.py, .gitignore.
        assert outcome.response.file_count == 3
        expected_head = _run_git(task_dir, "rev-parse", "HEAD")
        assert outcome.response.head_sha == expected_head


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        outcome = await get_work_tree_snapshot(
            GetWorkTreeSnapshotRequest(task_id=""), work_dir=tmp_path,
        )
        assert outcome.error != ""
        assert outcome.response.snapshot_targz == b""

    async def test_path_traversal_task_id_rejected(self, tmp_path: Path) -> None:
        outcome = await get_work_tree_snapshot(
            GetWorkTreeSnapshotRequest(task_id="../escape"), work_dir=tmp_path,
        )
        assert outcome.error != ""

    async def test_missing_task_dir(self, tmp_path: Path) -> None:
        outcome = await get_work_tree_snapshot(
            GetWorkTreeSnapshotRequest(task_id="nope"), work_dir=tmp_path,
        )
        assert "does not exist" in outcome.error

    async def test_not_a_git_repo(self, tmp_path: Path) -> None:
        work_dir = tmp_path / "dev"
        (work_dir / "task-plain").mkdir(parents=True)
        (work_dir / "task-plain" / "f.py").write_text("x=1\n")
        outcome = await get_work_tree_snapshot(
            GetWorkTreeSnapshotRequest(task_id="plain"), work_dir=work_dir,
        )
        assert "not a git repo" in outcome.error
