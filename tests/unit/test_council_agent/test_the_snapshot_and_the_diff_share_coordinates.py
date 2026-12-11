"""The tarball's arcnames and the diff's paths must be in ONE coordinate system (D2).

Council builds a task's overlay from two things this agent produces, and it
compares them by EXACT path membership::

    get_work_tree_snapshot  ->  the tree that is analysed  ->  the overlay's NODES
    get_diff                ->  changed_paths             ->  which nodes are KEPT

`overlay_difference` keeps a node only when its path is IN the changed set, so a
one-segment disagreement between the two yields an EMPTY overlay — and every
reader downstream reads that as "this task changed nothing", not as a broken
computation. That is the whole reason this file exists rather than testing either
producer alone.

Both halves happen to be right today, and they got there by two DIFFERENT routes:
the diff calls `prefix_rel_path`, the snapshot used to spell the same rule out as
its own f-string. One idea in two places is a drift waiting to happen, and the
drift's symptom is silence — so the rule now has one owner and this file pins the
agreement from the outside, where a future second copy cannot satisfy it.

**Agreement alone is not the property.** A version that prefixed NEITHER half
would agree with itself and still put the whole overlay one segment away from the
base graph, where 0 of 33 132 paths matched verbatim and 30 800 matched after one
segment (live Neo4j, 2026-09-02). So the multi-repo case asserts the segment is
there, and the legacy case asserts it is not.

**Not asserted, deliberately:** a DELETED file is in the diff and cannot be in the
tarball. That asymmetry is harmless — a path with no node keeps nothing — and
asserting set equality would encode the opposite.
"""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    GetDiffRequest,
    GetWorkTreeSnapshotRequest,
)
from council_agent.handlers.get_diff import get_diff
from council_agent.handlers.work_tree_snapshot import get_work_tree_snapshot

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, result.stderr


def _make_repo(repo: Path, files: dict[str, str]) -> None:
    repo.mkdir(parents=True)
    _git(repo, "init", "--initial-branch=main")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")


async def _both_answers(work_dir: Path) -> tuple[set[str], set[str]]:
    """What each producer says, on one stand, about one working tree."""
    diff = await get_diff(
        GetDiffRequest(task_id="t1", include_untracked=True), work_dir=work_dir,
    )
    assert diff.error == "", diff.error
    snapshot = await get_work_tree_snapshot(
        GetWorkTreeSnapshotRequest(task_id="t1"), work_dir=work_dir,
    )
    assert snapshot.error == "", snapshot.error
    with tarfile.open(
        fileobj=io.BytesIO(snapshot.response.snapshot_targz), mode="r:gz",
    ) as tar:
        names = set(tar.getnames())
    return {f.path for f in diff.response.files if f.path}, names


@pytest.mark.asyncio
class TestAContainerStand:
    """Two repos under one stand — the layout the base graph also has."""

    @pytest.fixture
    def stand(self, tmp_path: Path) -> Path:
        stand_dir = tmp_path / "task-t1"
        _make_repo(stand_dir / "api", {"src/app.py": "x = 1\n"})
        _make_repo(stand_dir / "web", {"index.html": "<html/>\n"})
        (stand_dir / "api" / "src" / "app.py").write_text("x = 2\n")
        (stand_dir / "web" / "new.js").write_text("let a;\n")
        return stand_dir

    async def test_every_changed_path_names_a_file_in_the_tree(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        """The seam. A path the analysed tree does not carry keeps nothing."""
        changed, in_tree = await _both_answers(tmp_path)

        assert changed, (
            "the diff reported nothing — the fixture no longer exercises the "
            "seam, and 'they agree' would be true of any implementation"
        )
        assert changed <= in_tree, (
            f"changed paths absent from the analysed tree: {sorted(changed - in_tree)}"
        )

    async def test_both_carry_the_repository_segment(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        """Agreement is satisfiable by prefixing neither half, and that version
        is still wrong: the base graph is analysed from the project root, so its
        paths carry the segment and the overlay's must too."""
        changed, in_tree = await _both_answers(tmp_path)

        assert changed == {"api/src/app.py", "web/new.js"}
        assert {"api/src/app.py", "web/index.html", "web/new.js"} <= in_tree


@pytest.mark.asyncio
class TestALegacyStand:
    """One unnamed repo AT the stand root — the pre-ADR-046 layout.

    The control, and not a formality: there the repository IS the project root,
    so the base graph carries no segment either. A version that prefixed
    unconditionally would put both halves one segment AHEAD of the base — the
    same empty overlay, opposite cause — while still agreeing with itself.
    """

    @pytest.fixture
    def stand(self, tmp_path: Path) -> Path:
        stand_dir = tmp_path / "task-t1"
        _make_repo(stand_dir, {"src/app.py": "x = 1\n"})
        (stand_dir / "src" / "app.py").write_text("x = 2\n")
        (stand_dir / "new.js").write_text("let a;\n")
        return stand_dir

    async def test_neither_half_invents_a_segment(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        changed, in_tree = await _both_answers(tmp_path)

        assert changed == {"src/app.py", "new.js"}
        assert changed <= in_tree
