"""Unit tests for L9 Quality Assessment & Fitness Functions plugin.

## The Martin-metric tests were verified against a deliberately broken implementation

Required by the project rule that a check must run where the wrong version can answer wrongly.
On 2026-08-23 the pre-fix body of `_compute_modifiability` was pasted back in — the list
comprehension reading `n.properties.get("abstractness", 0.0)` off L2 nodes — and the suite was
re-run:

    5 failed, 35 passed      with the old formula restored
    40 passed                with the fix in place

The five: `test_overall_maintainability`,
`test_distance_joins_instability_from_l2_with_abstractness_from_l3`,
`test_a_package_that_cannot_be_judged_is_excluded_and_counted`,
`test_nothing_judgeable_yields_no_score_at_all`,
`test_an_unmeasurable_sub_attribute_does_not_drag_the_overall_down`.

This matters here more than usual, because the suite that preceded these tests WAS decorative and
green: `_make_pkg` built an L2 node carrying both `instability` and `abstractness`, a shape no
writer produces, so every assertion ran against data that could not exist. Production scored 0.0
on 25 of 26 projects underneath it.
"""

from __future__ import annotations

import json
from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    Language,
    NodeData,
)
from ai_council_plugins.l6_conventions.common import CONVENTION_SCORES
from ai_council_plugins.l9_quality.common import (
    QualityAssessmentPlugin,
    _build_config,
    _clamp,
    _safe_avg,
    _share_within,
    compute_maintainability,
    evaluate_fitness_functions,
)

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _make_pkg(
    fqn: str,
    *,
    ca: int = 0,
    ce: int = 0,
    instability: float | None = 0.0,
) -> NodeData:
    """An L2 package node — exactly the properties L2 actually writes.

    NO `abstractness`. Both L2 writers (`l2_dependencies/_common.py` and `python.py`) build a
    dict of `afferent_coupling`, `efferent_coupling`, `instability` and an optional `is_test`;
    `abstractness` is written by L3 and nothing merges L3's result into L2's.

    The previous version of this helper put both properties on one node, so every test ran
    against a node shape no writer produces — which is why `modifiability` could be identically
    `1 - instability` in production while this suite stayed green on 26 projects' worth of zeros.

    `instability=None` means "not measurable" and the key is OMITTED, matching a package with no
    dependency edges at all.
    """
    properties: dict[str, object] = {
        "afferent_coupling": ca,
        "efferent_coupling": ce,
    }
    if instability is not None:
        properties["instability"] = instability
    return NodeData(fqn=fqn, label="PythonPackage", properties=properties)


def _make_l3_pkg(fqn: str, *, abstractness: float | None = None) -> NodeData:
    """An L3 package node — where `abstractness` actually comes from.

    Omitted when there are no classes to be abstract about, which is what L3 must write instead
    of `0.0` for "nothing to measure".
    """
    properties: dict[str, object] = {"num_classes": 0, "num_functions": 0}
    if abstractness is not None:
        properties["abstractness"] = abstractness
    return NodeData(fqn=fqn, label="PythonPackage", properties=properties)


def _make_function(
    fqn: str,
    name: str,
    *,
    cc: int = 1,
    loc: int = 10,
    params: int = 1,
) -> NodeData:
    return NodeData(
        fqn=fqn,
        label="Function",
        properties={
            "name": name,
            "cyclomatic_complexity": cc,
            "cognitive_complexity": cc,
            "loc": loc,
            "params_count": params,
            "is_method": False,
        },
    )


def _make_smell(smell_type: str, fqn: str = "proj::smell/x") -> NodeData:
    return NodeData(
        fqn=fqn,
        label="ArchSmell",
        properties={"smell_type": smell_type, "severity": "high"},
    )


def _l6_totals(**scores: float | None) -> dict[str, object]:
    """L6 metadata in the shape the producer writes it: every score beside the count it stands on.

    The keys come from the producer's own `CONVENTION_SCORES`, so a fixture cannot invent a score
    L6 does not report — and a score without its count is what an unweighted reader was built on.
    """
    counts = dict(CONVENTION_SCORES)
    assert set(scores) <= set(counts), f"not an L6 score: {sorted(set(scores) - set(counts))}"
    metadata: dict[str, object] = {}
    for key, value in scores.items():
        metadata[key] = value
        metadata[counts[key]] = 0 if value is None else 10
    return metadata


def _make_context(
    *,
    l2_nodes: list[NodeData] | None = None,
    l3_nodes: list[NodeData] | None = None,
    l6_metadata: dict | None = None,
    l8_nodes: list[NodeData] | None = None,
    l8_metadata: dict | None = None,
    config: dict | None = None,
) -> AnalysisContext:
    previous: dict[str, AnalysisResult] = {}
    if l2_nodes is not None:
        previous["L2_dependencies"] = AnalysisResult(
            layer="L2_dependencies",
            language=Language.PYTHON,
            nodes=l2_nodes,
        )
    if l3_nodes is not None:
        previous["L3_metrics"] = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            nodes=l3_nodes,
        )
    if l6_metadata is not None:
        previous["L6_conventions"] = AnalysisResult(
            layer="L6_conventions",
            language=Language.PYTHON,
            metadata=l6_metadata,
        )
    if l8_nodes is not None or l8_metadata is not None:
        previous["L8_smells"] = AnalysisResult(
            layer="L8_smells",
            language=Language.PYTHON,
            nodes=l8_nodes or [],
            metadata=l8_metadata or {"architecture_smell_count": 0, "code_smell_count": 0},
        )
    return AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp/fake"),
        language=Language.PYTHON,
        previous_results=previous,
        config=config or {},
    )


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


class TestBuildConfig:
    def test_defaults(self) -> None:
        cfg = _build_config({})
        assert cfg["l9_cc_max"] == 15
        assert cfg["l9_type_hint_threshold"] == 0.8

    def test_override(self) -> None:
        cfg = _build_config({"l9_cc_max": 20})
        assert cfg["l9_cc_max"] == 20

    def test_ignores_unknown(self) -> None:
        cfg = _build_config({"unknown": 42})
        assert "unknown" not in cfg


# ---------------------------------------------------------------------------
# Metric helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_clamp(self) -> None:
        assert _clamp(0.5) == 0.5
        assert _clamp(-0.5) == 0.0
        assert _clamp(1.5) == 1.0

    def test_share_within_counts_the_threshold_itself_as_within(self) -> None:
        assert _share_within([0, 10, 11, 20], 10) == 0.5
        assert _share_within([5], 10) == 1.0
        assert _share_within([11], 10) == 0.0

    def test_safe_avg(self) -> None:
        assert _safe_avg([]) == 0.0
        assert _safe_avg([1.0, 0.0]) == 0.5
        assert _safe_avg([0.6]) == 0.6


# ---------------------------------------------------------------------------
# Maintainability
# ---------------------------------------------------------------------------


class TestMaintainability:
    def test_good_coupling(self) -> None:
        ctx = _make_context(
            l2_nodes=[_make_pkg("proj::pkg/a", ca=2, ce=3, instability=0.6)],
        )
        cfg = _build_config({})
        nodes = compute_maintainability(ctx, cfg)
        modularity = next(
            n for n in nodes if n.properties.get("sub_attribute") == "modularity"
        )
        assert modularity.properties["score"] > 0.5

    def test_coupling_past_the_thresholds_lowers_score(self) -> None:
        ctx = _make_context(
            l2_nodes=[_make_pkg("proj::pkg/a", ca=11, ce=16, instability=0.6)],
        )
        cfg = _build_config({})
        nodes = compute_maintainability(ctx, cfg)
        modularity = next(
            n for n in nodes if n.properties.get("sub_attribute") == "modularity"
        )
        assert modularity.properties["score"] == 0.0

    def test_testability_from_complexity(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_function("proj::func/a", "a", cc=3),
                _make_function("proj::func/b", "b", cc=20),
            ],
        )
        cfg = _build_config({})
        nodes = compute_maintainability(ctx, cfg)
        testability = next(
            n for n in nodes if n.properties.get("sub_attribute") == "testability"
        )
        # one of two functions within CC 15
        assert testability.properties["score"] == 0.5

    def test_complexity_past_the_threshold_lowers_testability(self) -> None:
        ctx = _make_context(
            l3_nodes=[_make_function("proj::func/a", "a", cc=16)],
        )
        cfg = _build_config({})
        nodes = compute_maintainability(ctx, cfg)
        testability = next(
            n for n in nodes if n.properties.get("sub_attribute") == "testability"
        )
        assert testability.properties["score"] == 0.0

    def test_analysability_from_l6(self) -> None:
        ctx = _make_context(
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=0.8,
                docstring_coverage=0.5,
            ),
        )
        cfg = _build_config({})
        nodes = compute_maintainability(ctx, cfg)
        analysability = next(
            n for n in nodes if n.properties.get("sub_attribute") == "analysability"
        )
        # 1.0*0.3 + 0.8*0.4 + 0.5*0.3 = 0.3 + 0.32 + 0.15 = 0.77
        assert analysability.properties["score"] == 0.77

    def test_overall_maintainability(self) -> None:
        # instability=0.5, abstractness=0.5 → distance=0.0 → perfect modifiability
        ctx = _make_context(
            l2_nodes=[_make_pkg("proj::pkg/a", ca=3, ce=3, instability=0.5)],
            l3_nodes=[
                _make_l3_pkg("proj::pkg/a", abstractness=0.5),
                _make_function("proj::func/a", "a", cc=1),
            ],
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=1.0,
                docstring_coverage=1.0,
            ),
        )
        cfg = _build_config({})
        nodes = compute_maintainability(ctx, cfg)
        overall = next(
            n for n in nodes if n.properties.get("sub_attribute") == "overall"
        )
        assert overall.properties["score"] > 0.8

    def test_distance_joins_instability_from_l2_with_abstractness_from_l3(self) -> None:
        """The two halves of Martin's D live in different layers and must be joined by FQN.

        The old implementation read `abstractness` off the L2 node, where no writer puts it, so
        `.get("abstractness", 0.0)` returned the default on every node and D was identically
        `1 - I`. This input is chosen so the two versions cannot agree: with A = 0.9 and I = 0.9
        the true distance is 0.8, while the broken version computes |0 + 0.9 - 1| = 0.1 — a near
        perfect score against a near worst one.
        """
        ctx = _make_context(
            l2_nodes=[_make_pkg("proj::pkg/a", ca=1, ce=9, instability=0.9)],
            l3_nodes=[_make_l3_pkg("proj::pkg/a", abstractness=0.9)],
        )
        nodes = compute_maintainability(ctx, _build_config({}))
        modifiability = next(
            n for n in nodes if n.properties.get("sub_attribute") == "modifiability"
        )
        evidence = json.loads(modifiability.properties["evidence"])

        assert evidence["avg_distance"] == 0.8, (
            "D must be |A + I - 1| over BOTH layers; 0.1 means abstractness was read from L2"
        )
        assert evidence["judged"] == 1
        assert evidence["unjudged"] == 0

    def test_a_package_that_cannot_be_judged_is_excluded_and_counted(self) -> None:
        """One package has both halves, one has neither. The verdict comes from the one, and the
        other is reported rather than silently averaged in as a zero."""
        ctx = _make_context(
            l2_nodes=[
                _make_pkg("proj::pkg/a", ca=3, ce=3, instability=0.5),
                _make_pkg("proj::pkg/isolated", ca=0, ce=0, instability=None),
            ],
            l3_nodes=[_make_l3_pkg("proj::pkg/a", abstractness=0.5)],
        )
        nodes = compute_maintainability(ctx, _build_config({}))
        modifiability = next(
            n for n in nodes if n.properties.get("sub_attribute") == "modifiability"
        )
        evidence = json.loads(modifiability.properties["evidence"])

        assert evidence == {"judged": 1, "unjudged": 1, "within": 1, "avg_distance": 0.0}
        assert modifiability.properties["score"] == 1.0

    def test_nothing_judgeable_yields_no_score_at_all(self) -> None:
        """Not 0.0 and not 1.0 — absent.

        Zero is the verdict "as far from the main sequence as a package can be", which nothing
        earned; one is a clean bill of health nothing earned either. The project's own rule is
        that a metric which cannot be computed says so.

        This is the input the old version answers wrongly on and the reason it is written this
        way: a NON-EMPTY L2 result where instability is present and abstractness is absent
        everywhere. On an empty input every version returns the same thing and confirms itself.
        """
        ctx = _make_context(
            l2_nodes=[
                _make_pkg("proj::pkg/a", ca=1, ce=9, instability=0.9),
                _make_pkg("proj::pkg/b", ca=9, ce=1, instability=0.1),
            ],
            l3_nodes=[],
        )
        nodes = compute_maintainability(ctx, _build_config({}))
        modifiability = next(
            n for n in nodes if n.properties.get("sub_attribute") == "modifiability"
        )

        assert modifiability.properties["score"] is None, "written as absence, not left out"
        assert modifiability.properties["measurable"] is False
        assert json.loads(modifiability.properties["evidence"]) == {
            "judged": 0, "unjudged": 2,
        }

    def test_an_unmeasurable_sub_attribute_does_not_drag_the_overall_down(self) -> None:
        """Averaging an absence as zero would be the same defect one level up.

        With modifiability unmeasurable the overall must be the mean of what WAS measured, and it
        must name what it could not measure — otherwise a reader sees a number over an unknown
        denominator.
        """
        ctx = _make_context(
            l2_nodes=[_make_pkg("proj::pkg/a", ca=3, ce=3, instability=0.5)],
            l3_nodes=[_make_function("proj::func/a", "a", cc=1)],
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=1.0,
                docstring_coverage=1.0,
            ),
        )
        nodes = compute_maintainability(ctx, _build_config({}))
        overall = next(n for n in nodes if n.properties.get("sub_attribute") == "overall")
        evidence = json.loads(overall.properties["evidence"])

        assert evidence["unmeasured"] == ["modifiability"]
        assert "modifiability" not in evidence

        # Derived from what the run actually produced, not from a number chosen by hand: the
        # overall must be the mean of exactly the sub-attributes that carry a score.
        measured = [
            n.properties["score"]
            for n in nodes
            if n.properties.get("sub_attribute") not in ("overall", "modifiability")
        ]
        assert overall.properties["score"] == round(sum(measured) / len(measured), 2)
        assert overall.properties["score"] > round(sum(measured) / (len(measured) + 1), 2), (
            "folding the unmeasurable one in as a zero would drag the average down; that is the "
            "original defect one level up"
        )

    def test_evidence_is_valid_json(self) -> None:
        ctx = _make_context(
            l2_nodes=[_make_pkg("proj::pkg/a", ca=2, ce=3)],
        )
        cfg = _build_config({})
        nodes = compute_maintainability(ctx, cfg)
        for n in nodes:
            evidence = json.loads(n.properties["evidence"])
            assert isinstance(evidence, dict)


# ---------------------------------------------------------------------------
# Reliability, security, and a maintainability sub-score without its input
# ---------------------------------------------------------------------------
#
# `test_l9_scores_stand_on_what_was_measured.py`. The tests that stood here pinned the defects as
# the specification: reliability 1.0 with no package judged and "some smells reduce it" (which the
# saturating countdown satisfied), security == 0.5, and "no data gives a perfect score".


# ---------------------------------------------------------------------------
# Fitness Functions
# ---------------------------------------------------------------------------


class TestFitnessFunctions:
    def test_no_smells_all_pass(self) -> None:
        ctx = _make_context(
            l3_nodes=[_make_function("proj::func/a", "a", cc=3)],
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=1.0,
                docstring_coverage=0.5,
            ),
            l8_nodes=[],
            l8_metadata={"architecture_smell_count": 0, "code_smell_count": 0},
        )
        cfg = _build_config({})
        nodes, edges = evaluate_fitness_functions(ctx, cfg)
        statuses = {n.properties["name"]: n.properties["status"] for n in nodes}
        assert all(s == "pass" for s in statuses.values()), statuses

    def test_cycle_fails(self) -> None:
        ctx = _make_context(
            l8_nodes=[_make_smell("cyclic_dependency")],
            l8_metadata={"architecture_smell_count": 1, "code_smell_count": 0},
        )
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        cycle_ff = next(
            n for n in nodes if n.fqn.endswith("::fitness/no_cyclic_dependencies")
        )
        assert cycle_ff.properties["name"] == "Cyclic dependency findings (L8)"
        assert cycle_ff.properties["status"] == "fail"

    def test_layer_violation_fails(self) -> None:
        ctx = _make_context(
            l8_nodes=[_make_smell("layer_violation")],
            l8_metadata={"architecture_smell_count": 1, "code_smell_count": 0},
        )
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        viol_ff = next(
            n for n in nodes if "layer" in n.properties["name"].lower()
        )
        assert viol_ff.properties["status"] == "fail"

    def test_high_cc_fails(self) -> None:
        ctx = _make_context(
            l3_nodes=[_make_function("proj::func/a", "a", cc=20)],
        )
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        cc_ff = next(
            n for n in nodes if "complexity" in n.properties["name"].lower()
        )
        assert cc_ff.properties["status"] == "fail"
        assert cc_ff.properties["current_value"] == "1"

    def test_god_class_fails(self) -> None:
        ctx = _make_context(
            l8_nodes=[_make_smell("god_class")],
            l8_metadata={"architecture_smell_count": 0, "code_smell_count": 1},
        )
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        god_ff = next(n for n in nodes if "god" in n.properties["name"].lower())
        assert god_ff.properties["status"] == "fail"

    def test_low_type_hints_warning(self) -> None:
        ctx = _make_context(
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=0.65,
                docstring_coverage=0.0,
            ),
        )
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        hint_ff = next(
            n for n in nodes if "type hint" in n.properties["name"].lower()
        )
        assert hint_ff.properties["status"] == "warning"

    def test_very_low_type_hints_fail(self) -> None:
        ctx = _make_context(
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=0.3,
                docstring_coverage=0.0,
            ),
        )
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        hint_ff = next(
            n for n in nodes if "type hint" in n.properties["name"].lower()
        )
        assert hint_ff.properties["status"] == "fail"

    def test_naming_compliance_warning(self) -> None:
        ctx = _make_context(
            l6_metadata=_l6_totals(
                naming_style_score=0.75,
                type_hint_coverage=1.0,
                docstring_coverage=0.0,
            ),
        )
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        naming_ff = next(
            n for n in nodes if "naming" in n.properties["name"].lower()
        )
        assert naming_ff.properties["status"] == "warning"

    def test_all_fitness_functions_are_labeled(self) -> None:
        ctx = _make_context()
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        for n in nodes:
            assert n.label == "FitnessFunction"
            assert "status" in n.properties
            assert "severity" in n.properties

    def test_fitness_function_count(self) -> None:
        ctx = _make_context()
        cfg = _build_config({})
        nodes, _ = evaluate_fitness_functions(ctx, cfg)
        assert len(nodes) == 7


# ---------------------------------------------------------------------------
# Full plugin integration
# ---------------------------------------------------------------------------


class TestQualityAssessmentPlugin:
    def test_produces_result(self) -> None:
        ctx = _make_context(
            l2_nodes=[_make_pkg("proj::pkg/a", ca=2, ce=3)],
            l3_nodes=[_make_function("proj::func/a", "a", cc=3)],
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=1.0,
                docstring_coverage=0.5,
            ),
            l8_nodes=[],
            l8_metadata={"architecture_smell_count": 0, "code_smell_count": 0},
        )
        result = QualityAssessmentPlugin().assess_quality(context=ctx)
        assert result.layer == "L9_quality"
        assert len(result.nodes) > 0

    def test_metadata_contains_scores(self) -> None:
        ctx = _make_context(
            l8_nodes=[],
            l8_metadata={"architecture_smell_count": 0, "code_smell_count": 0},
        )
        result = QualityAssessmentPlugin().assess_quality(context=ctx)
        assert "quality_scores" in result.metadata
        assert "maintainability" in result.metadata["quality_scores"]
        assert "reliability" in result.metadata["quality_scores"]

    def test_metadata_fitness_counts(self) -> None:
        ctx = _make_context(
            l6_metadata=_l6_totals(
                naming_style_score=1.0,
                type_hint_coverage=1.0,
                docstring_coverage=0.5,
            ),
            l8_nodes=[],
            l8_metadata={"architecture_smell_count": 0, "code_smell_count": 0},
        )
        result = QualityAssessmentPlugin().assess_quality(context=ctx)
        assert result.metadata["fitness_total"] == 7
        assert result.metadata["fitness_pass"] == 7
        assert result.metadata["fitness_fail"] == 0
        assert result.metadata["fitness_pass_rate"] == 1.0

    def test_with_smells_has_failures(self) -> None:
        ctx = _make_context(
            l8_nodes=[
                _make_smell("cyclic_dependency", "proj::smell/cycle"),
                _make_smell("layer_violation", "proj::smell/viol"),
            ],
            l8_metadata={"architecture_smell_count": 2, "code_smell_count": 0},
        )
        result = QualityAssessmentPlugin().assess_quality(context=ctx)
        assert result.metadata["fitness_fail"] >= 2

    def test_quality_and_fitness_nodes(self) -> None:
        ctx = _make_context()
        result = QualityAssessmentPlugin().assess_quality(context=ctx)
        quality_nodes = [n for n in result.nodes if n.label == "QualityAssessment"]
        fitness_nodes = [n for n in result.nodes if n.label == "FitnessFunction"]
        assert len(quality_nodes) >= 3  # maintainability subs + reliability + security
        assert len(fitness_nodes) == 7

    def test_no_previous_results(self) -> None:
        """Plugin works even with no previous layer data."""
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp/fake"),
            language=Language.PYTHON,
            previous_results={},
        )
        result = QualityAssessmentPlugin().assess_quality(context=ctx)
        assert result.layer == "L9_quality"
        assert len(result.nodes) > 0
