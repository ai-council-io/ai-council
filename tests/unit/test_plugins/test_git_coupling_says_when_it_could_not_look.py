"""A layer that could not run git must say so, and never report zero co-change.

Measured 2026-08-27 on the live stand, which is why this file exists rather than a
line in the existing suite:

    git in the image        analysis-worker NO      parser-service NO
                            orchestrator 2.54.0     state-service 2.54.0   <- controls
    COUPLED_WITH edges                      0
    COUPLED_WITH in Neo4j's type registry   FALSE   <- never created, on any project
    scattered_functionality (its only L8 consumer)  0
    ArchSmell total                     25293       <- control: L8 did run
    hub_dependency                          5       <- stronger control: the SAME
                                                       shipment's other feature produced

`_run_git_log` catches `OSError` — and `FileNotFoundError` is one — logs a warning
inside the worker and returns ``[]``. Zero co-change is then indistinguishable from
"nothing co-changes", and the knowledge that git was never runnable does not leave
the container. The existing suite cannot see this: its plugin tests monkeypatch
`_collect_commits` to return `[]`, so the fixture is written by the same hand that
holds the assumption and the two cases are the same object.

So these tests use a REAL repository and a REAL failure — `PATH` emptied, which is
how `subprocess` resolves `"git"` — and each subject is paired with a control that
must come back different.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    Language,
    NodeData,
)
from ai_council_plugins.git_coupling.common import GitCouplingPlugin


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo_with_cochange(root: Path) -> Path:
    """Two files changed together four times — above the shipped thresholds."""
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(root)], check=True, capture_output=True,
    )
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    for i in range(4):
        (root / "a.py").write_text(f"a{i}\n", encoding="utf-8")
        (root / "b.py").write_text(f"b{i}\n", encoding="utf-8")
        _git(root, "add", "a.py", "b.py")
        _git(root, "commit", "-q", "-m", f"c{i}")
    return root


def _context(project_path: Path, files: list[str]) -> AnalysisContext:
    l1 = AnalysisResult(
        layer="L1_structure",
        language=Language.PYTHON,
        nodes=[
            NodeData(fqn=f"proj::file/{p}", label="File", properties={"path": p})
            for p in files
        ],
    )
    return AnalysisContext(
        project_id="proj",
        project_path=project_path,
        language=Language.PYTHON,
        previous_results={"L1_structure": l1},
    )


class TestTheLayerSaysWhenItCouldNotLook:
    def test_a_repository_that_cochanges_produces_edges_and_no_error(
        self, tmp_path: Path,
    ) -> None:
        """CONTROL. Without this the subject below proves only that the test is broken."""
        repo = _repo_with_cochange(tmp_path / "proj")
        result = GitCouplingPlugin().analyze_git_coupling(
            context=_context(repo, ["a.py", "b.py"]),
        )
        assert result.edges, "the shipped thresholds should pass 4 joint commits"
        assert result.errors == [], "git answered, so nothing is unavailable"

    def test_git_that_cannot_run_is_named_rather_than_counted_as_no_cochange(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """SUBJECT — the live defect.

        `PATH` emptied is exactly how the analysis-worker image behaves: `subprocess`
        resolves ``"git"`` through `os.get_exec_path`, finds nothing, and raises
        `FileNotFoundError`. Not a fake — the same exception, from the same lookup.
        """
        repo = _repo_with_cochange(tmp_path / "proj")
        monkeypatch.setenv("PATH", "")

        result = GitCouplingPlugin().analyze_git_coupling(
            context=_context(repo, ["a.py", "b.py"]),
        )

        assert result.edges == [], "nothing can be computed without git"
        assert result.errors, (
            "the layer reported zero co-change without saying it never looked — "
            "on the live stand that read as 'this project has no co-change' for "
            "every project, forever"
        )
        assert any("git" in e for e in result.errors), (
            f"the reason must name git, not merely exist: {result.errors}"
        )

    def test_a_repository_with_no_commits_is_an_answer_not_a_failure(
        self, tmp_path: Path,
    ) -> None:
        """CONTROL in the other direction — an empty history is a real answer.

        Without this the fix could satisfy the subject by reporting an error on every
        empty result, which trades a silent zero for a permanent false alarm.
        """
        root = tmp_path / "empty"
        root.mkdir()
        subprocess.run(
            ["git", "init", "-q", "-b", "main", str(root)],
            check=True, capture_output=True,
        )
        result = GitCouplingPlugin().analyze_git_coupling(
            context=_context(root, ["a.py"]),
        )
        assert result.edges == []
        assert result.errors == [], (
            "git answered — there is simply nothing in this repository yet"
        )
