"""Rebuilding one branch overlay from an exported tree (ADR-061 B4.4).

The two sets this activity is handed are different questions, and swapping them
is silent both ways: analysing ``keep`` would redo the branch's whole difference
on every push, and pruning against ``rescan`` would delete everything the branch
changed before this push.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.analysis_contract import BranchOverlayInput
from analysis_worker import branch_overlay
from analysis_worker.branch_overlay import run_branch_overlay_analysis

PID = "11111111-1111-1111-1111-111111111111"
OVERLAY = f"{PID}::overlay/branch/r1/feat-x"


class _Spy:
    def __init__(self) -> None:
        self.analysed: dict[str, Any] | None = None
        self.stored: dict[str, Any] | None = None
        self.finished: dict[str, Any] | None = None
        self.finish_result = {"by_path": 2, "orphans": 1, "refused": ""}
        self.calls: list[str] = []

    async def analysis(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("analyse")
        self.analysed = kwargs
        return {}

    async def store(self, _results: Any, **kwargs: Any) -> tuple[int, int]:
        self.calls.append("store")
        self.stored = kwargs
        return (7, 3)

    async def finish(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append("finish")
        self.finished = kwargs
        return dict(self.finish_result)


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    exported = tmp_path / "clones" / "branch-overlays" / "r1" / "feat-x"
    exported.mkdir(parents=True)
    monkeypatch.setattr(
        branch_overlay.settings, "clones_dir", tmp_path / "clones", raising=False,
    )
    return exported


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> _Spy:
    s = _Spy()
    monkeypatch.setattr(branch_overlay, "run_analysis_collected", s.analysis)
    monkeypatch.setattr(branch_overlay, "store_task_overlay", s.store)
    monkeypatch.setattr(branch_overlay, "_finish", s.finish)

    async def _no_exclusions(_pid: str) -> tuple[str, ...]:
        return ()

    monkeypatch.setattr(branch_overlay, "fetch_smell_exclusions", _no_exclusions)
    return s


async def _run(tree: Path, **over: Any) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "tree_path": str(tree),
        "project_id": PID,
        "overlay_id": OVERLAY,
        "repo_id": "r1",
        "branch": "feat/x",
        "tip_sha": "abc123",
        "rescan": ["api/x.py"],
        "keep": ["api/x.py", "api/old.py"],
    }
    kwargs.update(over)
    return await run_branch_overlay_analysis(BranchOverlayInput(**kwargs))


@pytest.mark.asyncio
class TestTheTwoSets:
    async def test_only_the_rescan_set_is_written(self, tree: Path, spy: _Spy) -> None:
        """Writing ``keep`` here would re-derive the branch's entire difference
        on every push — the cost incremental analysis exists to avoid."""
        await _run(tree)

        assert spy.stored is not None
        assert spy.stored["changed_paths"] == ["api/x.py"]

    async def test_the_whole_difference_is_what_survives_the_prune(
        self, tree: Path, spy: _Spy,
    ) -> None:
        """Pruning against ``rescan`` would delete every node for a file the
        branch changed earlier — the overlay would shrink to the last commit."""
        await _run(tree)

        assert spy.finished is not None
        assert spy.finished["keep"] == ["api/x.py", "api/old.py"]

    async def test_the_overlay_is_written_before_it_is_pruned(
        self, tree: Path, spy: _Spy,
    ) -> None:
        """Pruning first would delete nodes this pass is about to rewrite, and
        the orphan sweep would take their neighbours with them."""
        await _run(tree)

        assert spy.calls == ["analyse", "store", "finish"]


@pytest.mark.asyncio
class TestNothingToRescan:
    async def test_no_analysis_runs(self, tree: Path, spy: _Spy) -> None:
        """A branch can move by commits that touch no analysable file."""
        await _run(tree, rescan=[])

        assert "analyse" not in spy.calls

    async def test_the_prune_and_watermark_still_happen(
        self, tree: Path, spy: _Spy,
    ) -> None:
        """The branch's difference from its base may still have changed — and
        skipping the stamp would leave the overlay stale forever, so every later
        sweep would order the same empty recompute again."""
        await _run(tree, rescan=[])

        assert spy.calls == ["finish"]
        assert spy.finished is not None
        assert spy.finished["tip_sha"] == "abc123"


@pytest.mark.asyncio
class TestTheAnalysis:
    async def test_it_runs_under_the_real_project_id(
        self, tree: Path, spy: _Spy,
    ) -> None:
        """Not the overlay id: hashes, smells and the comparison against main are
        all keyed on the base FQN. Re-addressing happens at the write."""
        await _run(tree)

        assert spy.analysed is not None
        assert spy.analysed["project_id"] == PID

    async def test_it_reads_the_exported_tree(self, tree: Path, spy: _Spy) -> None:
        await _run(tree)

        assert spy.analysed is not None
        assert spy.analysed["project_path"] == str(tree.resolve())

    async def test_the_overlay_id_is_used_for_the_write(
        self, tree: Path, spy: _Spy,
    ) -> None:
        await _run(tree)

        assert spy.stored is not None
        assert spy.stored["overlay_id"] == OVERLAY


@pytest.mark.asyncio
class TestWhatItRefusesToTouch:
    async def test_a_path_outside_the_shared_volume_is_rejected(
        self, tree: Path, spy: _Spy, tmp_path: Path,
    ) -> None:
        """A path string arriving from another service is not permission to read
        an arbitrary host directory."""
        outside = tmp_path / "elsewhere"
        outside.mkdir()

        with pytest.raises(ValueError, match="must be under"):
            await _run(tree, tree_path=str(outside))

        assert spy.calls == []

    async def test_a_missing_export_fails_loudly(
        self, tree: Path, spy: _Spy,
    ) -> None:
        """Silently treating it as an empty tree would prune the overlay down to
        nothing and stamp it as current."""
        with pytest.raises(FileNotFoundError):
            await _run(tree, tree_path=str(tree / "gone"))

        assert spy.calls == []


@pytest.mark.asyncio
class TestWhatItReports:
    async def test_the_counts_come_back(self, tree: Path, spy: _Spy) -> None:
        result = await _run(tree)

        assert result["nodes"] == 7
        assert result["edges"] == 3
        assert result["pruned_by_path"] == 2
        assert result["pruned_orphans"] == 1

    async def test_a_refusal_is_reported_not_swallowed(
        self, tree: Path, spy: _Spy,
    ) -> None:
        """The caller decides what a refused recompute means; a log line would
        leave the sweep believing the overlay is current."""
        spy.finish_result = {"by_path": 0, "orphans": 0, "refused": "no tip"}

        result = await _run(tree)

        assert result["refused"] == "no tip"


@pytest.mark.asyncio
class TestTheListsComeFromThePathsFile:
    """Since contract 3 the plan's lists travel in a file beside the export, not in the payload
    (a branch's difference grew past Temporal's size wall on keycloak, 2026-11-30 … 12-03)."""

    async def test_the_file_is_what_gets_written_and_pruned_against(
        self, tree: Path, spy: _Spy,
    ) -> None:
        from ai_council_shared.analysis_contract import write_overlay_paths

        paths_file = tree.with_name(tree.name + ".paths.json")
        write_overlay_paths(paths_file, keep=["api/a.py", "api/b.py"], rescan=["api/b.py"])

        await _run(tree, keep=[], rescan=[], paths_file=str(paths_file))

        assert spy.stored is not None
        assert spy.stored["changed_paths"] == ["api/b.py"]
        assert spy.finished is not None
        assert spy.finished["keep"] == ["api/a.py", "api/b.py"]

    async def test_a_missing_paths_file_fails_before_anything_is_pruned(
        self, tree: Path, spy: _Spy,
    ) -> None:
        """An empty keep read as "nothing differs" would delete the whole overlay."""
        with pytest.raises(FileNotFoundError):
            await _run(tree, keep=[], rescan=[], paths_file=str(tree.with_name("gone.paths.json")))
        assert spy.calls == []

    async def test_a_paths_file_outside_the_shared_volume_is_rejected(
        self, tree: Path, spy: _Spy, tmp_path: Path,
    ) -> None:
        from ai_council_shared.analysis_contract import write_overlay_paths

        outside = tmp_path / "elsewhere.paths.json"
        write_overlay_paths(outside, keep=["x.py"], rescan=["x.py"])
        with pytest.raises(ValueError, match="must be under"):
            await _run(tree, keep=[], rescan=[], paths_file=str(outside))
        assert spy.calls == []
