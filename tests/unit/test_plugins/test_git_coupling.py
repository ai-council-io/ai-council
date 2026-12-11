"""Tests for git coupling (co-change) — COUPLED_WITH edge extraction."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    Language,
    NodeData,
)
from ai_council_plugins.git_coupling import common as gc
from ai_council_plugins.git_coupling.common import (
    GitCouplingConfig,
    GitCouplingPlugin,
    compute_cochange_edges,
)

_CFG = GitCouplingConfig(min_cochanges=3, min_strength=0.5)
_FQN = {
    "a.py": "proj::file/a.py",
    "b.py": "proj::file/b.py",
    "c.py": "proj::file/c.py",
}


class TestComputeCochangeEdges:
    def test_pair_above_thresholds_yields_edge(self) -> None:
        commits = [["a.py", "b.py"]] * 3
        edges = compute_cochange_edges(commits, _FQN, _CFG)
        assert len(edges) == 1
        e = edges[0]
        assert {e.source_fqn, e.target_fqn} == {"proj::file/a.py", "proj::file/b.py"}
        assert e.edge_type == "COUPLED_WITH"
        assert e.properties["co_changes"] == 3
        assert e.properties["strength"] == 1.0
        assert e.properties["provenance"] == "INFERRED"

    def test_pair_below_min_cochanges_dropped(self) -> None:
        commits = [["a.py", "b.py"]] * 2  # only 2 < min 3
        assert compute_cochange_edges(commits, _FQN, _CFG) == []

    def test_weak_association_dropped(self) -> None:
        # Both files change 10x but only co-change 3x → strength 3/10 = 0.3 < 0.5.
        # (strength is normalized by the RARER file, so both must be frequent.)
        commits = [["a.py", "b.py"]] * 3 + [["a.py"]] * 7 + [["b.py"]] * 7
        assert compute_cochange_edges(commits, _FQN, _CFG) == []

    def test_untracked_files_ignored(self) -> None:
        commits = [["a.py", "vendor/x.py"]] * 5  # x.py not in path_to_fqn
        assert compute_cochange_edges(commits, _FQN, _CFG) == []

    def test_mass_commit_skipped(self) -> None:
        cfg = GitCouplingConfig(min_cochanges=1, min_strength=0.0, max_files_per_commit=2)
        commits = [["a.py", "b.py", "c.py"]] * 5  # 3 files > cap 2 → skipped
        assert compute_cochange_edges(commits, _FQN, cfg) == []

    def test_empty_history(self) -> None:
        assert compute_cochange_edges([], _FQN, _CFG) == []


class TestParseGitLog:
    def test_parses_record_separated_commits(self) -> None:
        rs = gc._RECORD_SEP
        stdout = f"{rs}\n\na.py\nb.py\n{rs}\n\nb.py\nc.py\n"
        commits = gc._parse_git_log(stdout)
        assert commits == [["a.py", "b.py"], ["b.py", "c.py"]]

    def test_empty_output(self) -> None:
        assert gc._parse_git_log("") == []


class TestPlugin:
    def _context(self, files: list[str]) -> AnalysisContext:
        l1 = AnalysisResult(
            layer="L1_structure", language=Language.PYTHON,
            nodes=[
                NodeData(fqn=f"proj::file/{p}", label="File", properties={"path": p})
                for p in files
            ],
        )
        return AnalysisContext(
            project_id="proj", project_path=Path("/tmp"), language=Language.PYTHON,
            previous_results={"L1_structure": l1},
        )

    def test_plugin_emits_edges(self, monkeypatch) -> None:
        monkeypatch.setattr(
            gc, "_collect_commits", lambda _p, _c: ([["a.py", "b.py"]] * 4, []),
        )
        ctx = self._context(["a.py", "b.py"])
        result = GitCouplingPlugin().analyze_git_coupling(context=ctx)
        assert result.layer == "git_coupling"
        assert len(result.edges) == 1
        assert result.metadata["cochange_edges"] == 1

    def test_plugin_no_history_no_edges(self, monkeypatch) -> None:
        monkeypatch.setattr(gc, "_collect_commits", lambda _p, _c: ([], []))
        ctx = self._context(["a.py", "b.py"])
        result = GitCouplingPlugin().analyze_git_coupling(context=ctx)
        assert result.edges == []

    def test_plugin_without_l1_is_empty(self) -> None:
        ctx = AnalysisContext(
            project_id="proj", project_path=Path("/tmp"), language=Language.PYTHON,
        )
        result = GitCouplingPlugin().analyze_git_coupling(context=ctx)
        assert result.edges == []
