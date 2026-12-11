"""A native quality score names the commit of the tree it was computed from.

The health score compares the commit an external rating describes with the commit the native
L9 scores describe (2026-10-21: a SonarQube rating from a scan two months old sat beside a native
analysis of that morning, and nothing stored could say so). The native half is answered by the
worker that READ the tree, from the tree itself — `git rev-parse HEAD` per scan unit, through the
shared `git_branches.rev_parse` — not by what a trigger believed it had asked for.

Every test here runs real git on real repositories: the property under test is what git says.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ai_council_plugins.context import AnalysisResult, Language, NodeData
from analysis_worker import core
from analysis_worker.analysed_heads import analysed_heads, stamp_analysed_heads
from analysis_worker.storage import StorageStats


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def _repo(path: Path, content: str) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "t")
    (path / "a.py").write_text(content)
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "one")
    return _git(path, "rev-parse", "HEAD")


def _quality_result() -> AnalysisResult:
    return AnalysisResult(layer="L9_quality", language=Language.PYTHON, nodes=[
        NodeData(fqn="p::quality/maintainability", label="QualityAssessment",
                 properties={"attribute": "maintainability", "score": 0.5}),
        NodeData(fqn="p::fitness/x", label="FitnessFunction", properties={"name": "x"}),
    ])


# ---------------------------------------------------------------------------
# Which commit each unit's tree is at
# ---------------------------------------------------------------------------


async def test_a_multi_repo_root_names_each_repository_by_its_own_head(tmp_path: Path) -> None:
    api = _repo(tmp_path / "api", "x = 1\n")
    web = _repo(tmp_path / "web", "y = 2\n")

    assert await analysed_heads(str(tmp_path)) == {"api": api, "web": web}


async def test_a_legacy_root_that_is_itself_a_repository_is_the_unnamed_unit(tmp_path: Path) -> None:
    """A single-root project's external scan unit is `""`; the native side must use the same key
    or the two can never be compared."""
    root = tmp_path / "proj"
    head = _repo(root, "x = 1\n")

    assert await analysed_heads(str(root)) == {"": head}


async def test_a_tree_without_git_names_no_commit_for_it(tmp_path: Path) -> None:
    """A `local` project's live tree need not be a repository. Its unit is left out — 'unknown' —
    rather than given a commit it does not have."""
    api = _repo(tmp_path / "api", "x = 1\n")
    plain = tmp_path / "elsewhere"
    plain.mkdir()
    (plain / "b.py").write_text("z = 3\n")
    (tmp_path / "local").symlink_to(plain)

    assert await analysed_heads(str(tmp_path)) == {"api": api}


# ---------------------------------------------------------------------------
# The stamp lands on the quality nodes, and an unknown commit clears an old one
# ---------------------------------------------------------------------------


def test_the_heads_land_on_quality_assessments_only() -> None:
    result = _quality_result()

    stamp_analysed_heads(result, {"api": "abc", "web": "def"})

    quality, fitness = result.nodes
    assert json.loads(quality.properties["analyzed_heads"]) == {"api": "abc", "web": "def"}
    assert "analyzed_heads" not in fitness.properties


def test_no_known_head_is_written_as_absence_so_the_store_drops_an_old_stamp() -> None:
    """The store MERGES properties: an omitted key keeps the value an earlier run wrote, and that
    old commit would then vouch for scores computed on a tree nobody could name. `None` travels as
    an absence and REMOVES the property."""
    result = _quality_result()

    stamp_analysed_heads(result, {})

    assert result.nodes[0].properties["analyzed_heads"] is None


# ---------------------------------------------------------------------------
# The run stamps L9 on its way to the store, from the tree it analysed
# ---------------------------------------------------------------------------


async def test_the_layer_run_stamps_l9_before_storing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    head = _repo(tmp_path / "api", "x = 1\n")
    stored: dict[str, Any] = {}

    async def _resolve(**_: Any) -> tuple[None, dict[str, Any]]:
        return None, {}

    async def _store(project_id: str, layer_key: str, result: Any, **_: Any) -> StorageStats:
        stored[layer_key] = result
        return StorageStats()

    async def _run(**kwargs: Any) -> None:
        await kwargs["on_layer_complete"]("L9_quality", "L9 Quality", _quality_result())
        await kwargs["on_layer_complete"]("L8_smells", "L8 Smells", AnalysisResult(
            layer="L8_smells", language=Language.PYTHON, nodes=[
                NodeData(fqn="p::smell/x", label="ArchSmell", properties={}),
            ]))

    monkeypatch.setattr(core, "_resolve_layers_to_run", _resolve)
    monkeypatch.setattr(core, "store_layer_results", _store)
    monkeypatch.setattr("ai_council_plugins.runner.run_analysis_async", _run)
    monkeypatch.setattr(core.activity, "heartbeat", lambda *_: None)

    await core._run_static_layers(
        str(tmp_path), "p", ["python"], None, None, None,
        core._IncrementalScopeResult(), core._AnalysisAccumulator(), ["x"], [],
    )

    quality = stored["L9_quality"].nodes[0]
    assert json.loads(quality.properties["analyzed_heads"]) == {"api": head}
    assert "analyzed_heads" not in stored["L8_smells"].nodes[0].properties
