"""L9 judges a project's conventions from every language's L6 totals — never from a key that is not there.

Measured 2026-09-23: L9 read `l6.metadata.get("type_hint_coverage", 0.0)`. On a project analysed in
more than one language the merged L6 metadata is NAMESPACED by language (`{"java": {...},
"javascript": {...}}`, `knowledge/note/6e3c048e…`), so the key was never there and every
multi-language project — ai_council among them, seven languages — failed "Type hint coverage >= 80%"
with a current value of 0.0 it never measured. The analysability score was built on the same zeros.

So the population here is produced by the REAL L1, L3 and L6 plugins over a two-language tree, and
the answers are known before the run: Java is fully typed by construction; JavaScript cannot state a
type, so it contributes nothing to type coverage — neither a 1.0 nor a 0.0.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ai_council_plugins.context import AnalysisResult, Language, NodeData
from ai_council_plugins.l6_conventions.common import project_convention_totals
from ai_council_plugins.l9_quality.common import _build_summary_metadata, _make_quality_node
from ai_council_plugins.runner import run_analysis

_JAVA = """package org.acme;

/** Greets. */
public class Greeter {
    /** Says hi. */
    public String greet(String name) {
        return name;
    }

    public int count(int a) {
        return a;
    }
}
"""

_JAVASCRIPT = """/** Adds. */
export function add(a, b) {
  return a + b;
}

export function sub(a, b) {
  return a - b;
}
"""


def _run(root: Path, files: dict[str, str], languages: list[str]) -> dict[str, AnalysisResult]:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return run_analysis(root, "p", languages, layers=["L1", "L3", "L6", "L9"])


def _fitness(results: dict[str, AnalysisResult], suffix: str) -> dict[str, Any]:
    found = [
        n.properties for n in results["L9_quality"].nodes
        if n.label == "FitnessFunction" and n.fqn.endswith(f"::fitness/{suffix}")
    ]
    assert len(found) == 1
    return found[0]


def _analysability(results: dict[str, AnalysisResult]) -> dict[str, Any]:
    found = [
        n.properties for n in results["L9_quality"].nodes
        if n.fqn.endswith("::quality/maintainability.analysability")
    ]
    assert len(found) == 1
    return found[0]


class TestTwoLanguages:
    @pytest.fixture(scope="class")
    def results(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, AnalysisResult]:
        return _run(
            tmp_path_factory.mktemp("mixed"),
            {"src/main/java/org/acme/Greeter.java": _JAVA, "web/util.js": _JAVASCRIPT},
            ["java", "javascript"],
        )

    def test_the_premise_l6_metadata_is_namespaced(self, results: dict[str, AnalysisResult]) -> None:
        """What made the flat read wrong — asserted on the producer, not assumed."""
        meta = results["L6_conventions"].metadata
        assert {"java", "javascript"} <= set(meta)
        assert "type_hint_coverage" not in meta

    def test_the_totals_combine_the_languages_by_what_each_measured(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        totals = project_convention_totals(results["L6_conventions"])
        # Java: greet, count — both 1.0. JavaScript: add, sub — not measurable, not counted.
        assert totals["type_hint_coverage"] == 1.0
        assert totals["type_hint_measured"] == 2
        # Documentable: Greeter, greet, count, add, sub — documented: Greeter, greet, add.
        assert totals["docstring_applicable"] == 5
        assert totals["docstring_coverage"] == 0.6

    def test_type_hint_fitness_reads_the_combined_totals(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        fitness = _fitness(results, "type_hint_coverage")
        assert fitness["status"] == "pass"
        assert fitness["current_value"] == "1.0"

    def test_analysability_is_built_on_measured_numbers(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        props = _analysability(results)
        evidence = json.loads(props["evidence"])
        assert evidence["type_hint_coverage"] == 1.0
        assert evidence["docstring_coverage"] == 0.6
        # 0.3 * naming 1.0 + 0.4 * types 1.0 + 0.3 * docs 0.6
        assert props["score"] == 0.88


class TestNothingTypeable:
    @pytest.fixture(scope="class")
    def results(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, AnalysisResult]:
        return _run(tmp_path_factory.mktemp("js"), {"web/util.js": _JAVASCRIPT}, ["javascript"])

    def test_type_hint_fitness_is_not_measured_rather_than_failed(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        fitness = _fitness(results, "type_hint_coverage")
        assert fitness["status"] == "not_measured"
        assert fitness["current_value"] is None, "no number may stand where nothing was measured"

    def test_analysability_is_renormalised_over_what_was_measured(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        props = _analysability(results)
        evidence = json.loads(props["evidence"])
        assert evidence["unmeasured"] == ["type_hint_coverage"]
        # naming 1.0 (weight 0.3) and docs 0.5 (weight 0.3) — the type weight is not a zero.
        assert props["score"] == 0.75

    def test_the_pass_rate_counts_only_what_was_judged(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        meta = results["L9_quality"].metadata
        assert meta["fitness_not_measured"] >= 1
        judged = meta["fitness_total"] - meta["fitness_not_measured"]
        assert meta["fitness_pass_rate"] == round(meta["fitness_pass"] / judged, 2)


def test_without_l6_nothing_about_conventions_is_claimed(tmp_path: Path) -> None:
    """No L6 at all: analysability and both convention fitness checks are not measured."""
    results = run_analysis(
        _write(tmp_path, {"web/util.js": _JAVASCRIPT}), "p", ["javascript"], layers=["L1", "L3", "L9"],
    )
    assert _analysability(results).get("score") is None
    assert _fitness(results, "type_hint_coverage")["status"] == "not_measured"
    assert _fitness(results, "naming_compliance")["status"] == "not_measured"


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


class TestAbsenceIsWrittenNotOmitted:
    """An unmeasurable score is WRITTEN as `None`, so the store removes the old number.

    Omitting the key kept whatever an earlier analysis stored — `SET n += $props` merges — so a
    score that stopped being measurable went on reading as the last number it had.
    """

    def test_an_unmeasurable_score_is_written_as_none(self) -> None:
        props = _make_quality_node("p", "maintainability", "modifiability", None, {}).properties
        assert "score" in props
        assert props["score"] is None

    def test_a_measured_score_is_written_as_the_number(self) -> None:
        props = _make_quality_node("p", "maintainability", "modifiability", 0.0, {}).properties
        assert props["score"] == 0.0

    def test_the_summary_survives_an_unmeasured_attribute(self) -> None:
        nodes = [
            _make_quality_node("p", "maintainability", "overall", None, {}),
            NodeData(
                fqn="p::fitness/x", label="FitnessFunction",
                properties={"status": "not_measured"},
            ),
        ]
        meta = _build_summary_metadata(nodes)
        assert meta["quality_scores"] == {"maintainability": None}
        assert meta["fitness_not_measured"] == 1
        assert meta["fitness_pass_rate"] is None, "a rate over nothing judged is not a number"


def test_project_convention_totals_ignores_a_run_without_counts() -> None:
    """A language run that reports a score but no count cannot be weighted — it is not guessed at."""
    result = AnalysisResult(
        layer="L6_conventions", language=Language.PYTHON,
        metadata={"python": {"type_hint_coverage": 0.9}, "java": {
            "type_hint_coverage": 1.0, "type_hint_measured": 4,
        }},
    )
    totals = project_convention_totals(result)
    assert totals["type_hint_coverage"] == 1.0
    assert totals["type_hint_measured"] == 4
