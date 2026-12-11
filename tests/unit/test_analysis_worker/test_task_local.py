"""Tests for the task-local quality report builder (T11.5.a).

``build_task_report`` is a pure transform over the L1-L10 plugin output, so it
is tested with crafted ``AnalysisResult``s (no real parsing) — deterministic and
fast. The async ``run_task_local_report`` (which actually runs the pipeline) is
exercised by the orchestrator integration in T11.5.c.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_plugins.context import AnalysisResult, Language, NodeData
from analysis_worker.task_local import (
    REPORT_FORMAT_VERSION,
    analyze_task_snapshot,
    build_task_report,
    run_task_local_report,
)


def _make_targz(
    files: dict[str, bytes],
    extra_members: list[tuple[tarfile.TarInfo, bytes | None]] | None = None,
) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
        for info, content in extra_members or []:
            tar.addfile(info, io.BytesIO(content) if content is not None else None)
    return buf.getvalue()


def _res(layer: str, nodes: list[NodeData], errors: list[str] | None = None) -> AnalysisResult:
    return AnalysisResult(
        layer=layer,
        language=Language.PYTHON,
        nodes=nodes,
        edges=[],
        metadata={},
        errors=errors or [],
    )


def _node(fqn: str, label: str, **props: object) -> NodeData:
    return NodeData(fqn=fqn, label=label, properties=dict(props))


class TestEmptyAndEnvelope:
    def test_empty_results_produce_empty_sections(self) -> None:
        report = build_task_report({}, project_id="p1", languages=["python"])
        assert report["format_version"] == REPORT_FORMAT_VERSION
        assert report["project_id"] == "p1"
        assert report["languages"] == ["python"]
        assert report["smells"] == []
        assert report["quality_scores"] == []
        assert report["fitness_functions"] == []
        assert report["patterns"] == []
        assert report["errors"] == []
        assert report["summary"] == {
            "files": 0, "classes": 0, "functions": 0, "smells": 0, "patterns": 0,
        }
        assert report["metrics"] == {"functions_analysed": 0, "classes_analysed": 0}

    def test_generated_at_passthrough(self) -> None:
        report = build_task_report({}, generated_at="2026-05-28T12:00:00+00:00")
        assert report["generated_at"] == "2026-05-28T12:00:00+00:00"

    def test_generated_at_defaults_empty(self) -> None:
        assert build_task_report({})["generated_at"] == ""


class TestSmells:
    def test_extracts_arch_and_code_smells(self) -> None:
        results = {
            "L8_smells": _res("L8_smells", [
                _node("p::smell/GodClass:x", "ArchSmell",
                      smell_type="GodClass", category="design",
                      severity="high", description="too big",
                      entity_fqn="p::class/X", file_path="src/x.py"),
                _node("p::smell/LongMethod:y", "CodeSmell",
                      smell_type="LongMethod", category="code",
                      severity="medium", description="long"),
            ]),
        }
        report = build_task_report(results)
        assert report["summary"]["smells"] == 2
        assert len(report["smells"]) == 2
        first = report["smells"][0]
        assert first["smell_type"] == "GodClass"
        assert first["severity"] == "high"
        assert first["fqn"] == "p::smell/GodClass:x"
        # Identity keys for the delta-vs-main match (T11.5.c.2.b).
        assert first["entity_fqn"] == "p::class/X"
        assert first["file_path"] == "src/x.py"

    def test_missing_smell_props_default_to_empty(self) -> None:
        # Defensive: a plugin emitting a partial smell node must not crash.
        results = {"L8_smells": _res("L8_smells", [_node("p::s", "ArchSmell")])}
        report = build_task_report(results)
        assert report["smells"][0] == {
            "fqn": "p::s", "smell_type": "", "category": "",
            "severity": "", "description": "",
            "entity_fqn": "", "file_path": "",
        }


class TestQualityAndFitness:
    def test_extracts_quality_scores(self) -> None:
        results = {"L9_quality": _res("L9_quality", [
            _node("p::q/maint", "QualityAssessment",
                  attribute="maintainability", score=0.72),
        ])}
        report = build_task_report(results)
        assert report["quality_scores"][0]["attribute"] == "maintainability"
        assert report["quality_scores"][0]["score"] == 0.72

    def test_non_numeric_score_becomes_none(self) -> None:
        results = {"L9_quality": _res("L9_quality", [
            _node("p::q", "QualityAssessment", attribute="x", score="bad"),
        ])}
        assert build_task_report(results)["quality_scores"][0]["score"] is None

    def test_extracts_fitness_functions(self) -> None:
        results = {"L9_quality": _res("L9_quality", [
            _node("p::ff/cyclic", "FitnessFunction",
                  name="No cyclic deps", status="pass",
                  quality_attribute="maintainability", severity="high"),
        ])}
        ff = build_task_report(results)["fitness_functions"][0]
        assert ff["name"] == "No cyclic deps"
        assert ff["status"] == "pass"


class TestPatternsAndMetrics:
    def test_extracts_patterns(self) -> None:
        results = {"L5_patterns": _res("L5_patterns", [
            _node("p::pat/Repo", "DetectedPattern", type="Repository", confidence=0.9),
        ])}
        report = build_task_report(results)
        assert report["summary"]["patterns"] == 1
        assert report["patterns"][0]["type"] == "Repository"
        assert report["patterns"][0]["confidence"] == 0.9

    def test_metrics_aggregate_from_functions(self) -> None:
        results = {"L3_metrics": _res("L3_metrics", [
            _node("p::cls/A", "Class"),
            _node("p::fn/a", "Function", cyclomatic_complexity=4),
            _node("p::fn/b", "Function", cyclomatic_complexity=10),
            _node("p::fn/c", "Function"),  # no complexity property
        ])}
        report = build_task_report(results)
        assert report["summary"]["classes"] == 1
        assert report["summary"]["functions"] == 3
        assert report["metrics"]["functions_analysed"] == 3
        assert report["metrics"]["classes_analysed"] == 1
        # Only the two functions with numeric complexity contribute.
        assert report["metrics"]["avg_cyclomatic"] == 7.0
        assert report["metrics"]["max_cyclomatic"] == 10.0

    def test_no_cyclomatic_keys_when_no_numeric_complexity(self) -> None:
        results = {"L3_metrics": _res("L3_metrics", [_node("p::fn", "Function")])}
        metrics = build_task_report(results)["metrics"]
        assert "avg_cyclomatic" not in metrics
        assert "max_cyclomatic" not in metrics


class TestErrors:
    def test_layer_errors_collected(self) -> None:
        results = {
            "L1_structure": _res("L1_structure", [], errors=["parse failed: foo.py"]),
            "L8_smells": _res("L8_smells", []),
        }
        assert build_task_report(results)["errors"] == ["parse failed: foo.py"]


@pytest.mark.asyncio
class TestRunTaskLocalReport:
    """The async glue: run the pipeline (mocked here — real parse is the T11.5.c
    integration) and pipe its result through ``build_task_report``."""

    async def test_threads_args_and_builds_report(self) -> None:
        captured: dict[str, object] = {}

        async def fake_run_analysis_collected(**kwargs: object) -> dict[str, AnalysisResult]:
            captured.update(kwargs)
            return {
                "L8_smells": _res("L8_smells", [
                    _node("p::s", "ArchSmell", smell_type="GodClass", severity="high"),
                ]),
            }

        async def fake_exclusions(project_id: str) -> tuple[str, ...]:
            return ("tests/reference",)

        # ``run_task_local_report`` lazy-imports run_analysis_collected from the
        # runner module, so patch it at the source.
        with (
            patch(
                "ai_council_plugins.runner.run_analysis_collected",
                new=fake_run_analysis_collected,
            ),
            patch(
                "analysis_worker.task_local.fetch_smell_exclusions",
                new=fake_exclusions,
            ),
        ):
            report = await run_task_local_report(
                "/tmp/task-x", "proj-9", ["python"],
                generated_at="2026-05-28T00:00:00+00:00",
            )

        # Glue threaded the args to the pipeline with NO explicit layers (full).
        assert captured["project_path"] == "/tmp/task-x"
        assert captured["project_id"] == "proj-9"
        assert captured["languages"] == ["python"]
        assert captured["layers"] is None
        # The project's suppression reaches the ephemeral run too — main's
        # smells are already filtered, so an unfiltered task run would report
        # every excluded path as newly introduced.
        assert captured["smell_exclusions"] == ("tests/reference",)
        # Pipeline result piped through build_task_report (no persistence path).
        assert report["format_version"] == REPORT_FORMAT_VERSION
        assert report["project_id"] == "proj-9"
        assert report["languages"] == ["python"]
        assert report["generated_at"] == "2026-05-28T00:00:00+00:00"
        assert report["summary"]["smells"] == 1
        assert report["smells"][0]["smell_type"] == "GodClass"

    async def test_empty_languages_passed_as_none(self) -> None:
        captured: dict[str, object] = {}

        async def fake_run_analysis_collected(**kwargs: object) -> dict[str, AnalysisResult]:
            captured.update(kwargs)
            return {}

        async def fake_exclusions(project_id: str) -> tuple[str, ...]:
            return ()

        with (
            patch(
                "ai_council_plugins.runner.run_analysis_collected",
                new=fake_run_analysis_collected,
            ),
            patch(
                "analysis_worker.task_local.fetch_smell_exclusions",
                new=fake_exclusions,
            ),
        ):
            report = await run_task_local_report("/tmp/t", "p", None)

        # ``languages or None`` → None to the pipeline (auto-detect); [] in report.
        assert captured["languages"] is None
        assert report["languages"] == []


@pytest.mark.asyncio
class TestAnalyzeTaskSnapshot:
    """Extract a GetWorkTreeSnapshot tar.gz into a scratch dir, run the report,
    clean up. ``run_task_local_report`` is mocked to keep these unit-fast and
    focused on extraction/cleanup/safety; real-parse is covered elsewhere."""

    async def test_extracts_runs_report_and_cleans_up(self) -> None:
        targz = _make_targz({"src/app.py": b"print('hi')\n", "README.md": b"# x\n"})
        captured: dict[str, Any] = {}

        async def fake_report(
            path: str, project_id: str, languages: Any = None, *,
            generated_at: str = "", **_kwargs: Any,
        ) -> dict[str, Any]:
            p = Path(path)
            captured["path"] = path
            captured["files"] = sorted(
                str(f.relative_to(p)) for f in p.rglob("*") if f.is_file()
            )
            captured["app_content"] = (p / "src" / "app.py").read_text()
            captured["project_id"] = project_id
            captured["languages"] = languages
            return {"format_version": REPORT_FORMAT_VERSION, "ok": True}

        with patch("analysis_worker.task_local.run_task_local_report", new=fake_report):
            report = await analyze_task_snapshot(targz, "proj-1", ["python"])

        assert report["ok"] is True
        assert captured["project_id"] == "proj-1"
        assert captured["languages"] == ["python"]
        assert "src/app.py" in captured["files"]
        assert captured["app_content"] == "print('hi')\n"
        # Scratch dir removed after success.
        assert not Path(captured["path"]).exists()

    async def test_the_segment_moves_the_tree_and_the_walk_root_stays(self) -> None:
        """D2. The overlay's coordinates are decided by the WALK ROOT, so the
        segment reaches every path-derived fqn by moving the tree — the same
        move `export_branch_tree` makes on the branch road.

        The walk root must NOT move with it: rooting the analysis at the
        subdirectory would produce the flat paths this exists to replace, and
        the report would look identical either way.
        """
        targz = _make_targz({"src/app.py": b"print('hi')\n"})
        captured: dict[str, Any] = {}

        async def fake_report(
            path: str, project_id: str, languages: Any = None, *,
            generated_at: str = "", **_kwargs: Any,
        ) -> dict[str, Any]:
            p = Path(path)
            captured["files"] = sorted(
                str(f.relative_to(p)) for f in p.rglob("*") if f.is_file()
            )
            return {}

        with patch("analysis_worker.task_local.run_task_local_report", new=fake_report):
            await analyze_task_snapshot(targz, "p", repo_segment="app")

        assert captured["files"] == ["app/src/app.py"]

    async def test_no_segment_leaves_the_tree_flat(self) -> None:
        """The control, and not a formality: a container stand's tar already
        carries the segment, and adding a second one would put the tree one
        segment AHEAD of the changed set that addresses it — the same empty
        overlay, opposite cause."""
        targz = _make_targz({"api/src/app.py": b"print('hi')\n"})
        captured: dict[str, Any] = {}

        async def fake_report(
            path: str, project_id: str, languages: Any = None, *,
            generated_at: str = "", **_kwargs: Any,
        ) -> dict[str, Any]:
            p = Path(path)
            captured["files"] = sorted(
                str(f.relative_to(p)) for f in p.rglob("*") if f.is_file()
            )
            return {}

        with patch("analysis_worker.task_local.run_task_local_report", new=fake_report):
            await analyze_task_snapshot(targz, "p")

        assert captured["files"] == ["api/src/app.py"]

    async def test_a_traversal_member_still_cannot_escape_under_a_segment(
        self,
    ) -> None:
        """The guard judges containment against the EXTRACTION target, which
        moved. Read carelessly, moving the target loosens the sandbox by one
        level — so the malicious member is aimed at the scratch dir it would
        now reach.

        **What this row does and does not discriminate**, measured rather than
        claimed. Removing `_is_safe_member`'s containment check turns it RED
        (the 3.12 ``data`` filter then raises `OutsideDestinationError` instead
        of silently skipping), and so does either segment mutation. But passing
        `scratch` where the code passes `into` SURVIVES, and that is a property
        of the guard rather than a gap here: `_is_safe_member` resolves against
        the same `dest` it contains against, so swapping the base moves both
        halves together and the member is refused either way. There is no
        one-line edit that lets it land in the scratch dir; a test asserting
        otherwise would be describing a hole nobody can open.
        """
        evil = tarfile.TarInfo(name="../escape.py")
        content = b"pwned\n"
        evil.size = len(content)
        targz = _make_targz({"ok.py": b"x=1\n"}, extra_members=[(evil, content)])
        seen: dict[str, Any] = {}

        async def fake_report(
            path: str, project_id: str, languages: Any = None, *,
            generated_at: str = "", **_kwargs: Any,
        ) -> dict[str, Any]:
            p = Path(path)
            seen["files"] = sorted(
                str(f.relative_to(p)) for f in p.rglob("*") if f.is_file()
            )
            return {}

        with patch("analysis_worker.task_local.run_task_local_report", new=fake_report):
            await analyze_task_snapshot(targz, "p", repo_segment="app")

        assert seen["files"] == ["app/ok.py"], (
            "the traversal member landed beside the segment directory — moving "
            "the extraction target widened the sandbox by one level"
        )

    async def test_rejects_path_traversal_member(self) -> None:
        evil = tarfile.TarInfo(name="../escape.py")
        evil_content = b"pwned\n"
        evil.size = len(evil_content)
        targz = _make_targz({"ok.py": b"x=1\n"}, extra_members=[(evil, evil_content)])
        seen: dict[str, Any] = {}

        async def fake_report(
            path: str, project_id: str, languages: Any = None, *,
            generated_at: str = "", **_kwargs: Any,
        ) -> dict[str, Any]:
            p = Path(path)
            seen["names"] = sorted(
                str(f.relative_to(p)) for f in p.rglob("*") if f.is_file()
            )
            # The traversal target would land in the scratch parent (/tmp/...).
            seen["escaped"] = (p.parent / "escape.py").exists()
            return {}

        with patch("analysis_worker.task_local.run_task_local_report", new=fake_report):
            await analyze_task_snapshot(targz, "p")

        assert "ok.py" in seen["names"]
        assert "escape.py" not in seen["names"]
        assert seen["escaped"] is False  # malicious member never escaped the sandbox

    async def test_scratch_cleaned_up_on_error(self) -> None:
        targz = _make_targz({"a.py": b"x=1\n"})
        holder: dict[str, Any] = {}

        async def boom(
            path: str, project_id: str, languages: Any = None, *,
            generated_at: str = "", **_kwargs: Any,
        ) -> dict[str, Any]:
            holder["path"] = path
            raise RuntimeError("analysis failed")

        with (
            patch("analysis_worker.task_local.run_task_local_report", new=boom),
            pytest.raises(RuntimeError, match="analysis failed"),
        ):
            await analyze_task_snapshot(targz, "p")

        # finally-block cleanup runs even on failure.
        assert not Path(holder["path"]).exists()
