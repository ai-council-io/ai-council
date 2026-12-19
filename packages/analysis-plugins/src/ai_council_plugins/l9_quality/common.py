"""L9 Quality Assessment & Fitness Functions — language-agnostic.

Evaluates code quality per ISO 25010:2023 and validates fitness functions.
Aggregates metrics from L2 (coupling), L3 (complexity), L4 (architecture),
L6 (conventions), L8 (smells) into quality scores and pass/fail checks.

Creates:
  - QualityAssessment nodes (attribute, sub_attribute, score, evidence)
  - FitnessFunction nodes (name, type, quality_attribute, threshold, status)
  - MONITORS edges (FitnessFunction → target)
"""

from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING, Any

from ai_council_shared.quality_labels import CYCLIC_DEPENDENCY_FINDINGS

from ai_council_plugins.context import AnalysisResult, EdgeData, NodeData
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.l6_conventions.common import project_convention_totals
from ai_council_plugins.l8_smells.common import smell_subject_name
from ai_council_plugins.package_trunk import which_are_test_code

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext


# ---------------------------------------------------------------------------
# Configuration defaults
# ---------------------------------------------------------------------------

_DEFAULTS: dict[str, Any] = {
    "l9_cc_max": 15,
    "l9_cognitive_max": 12,
    "l9_loc_max": 50,
    "l9_god_class_loc": 500,
    "l9_god_class_methods": 20,
    "l9_type_hint_threshold": 0.8,
    "l9_docstring_threshold": 0.5,
    "l9_distance_max": 0.3,
    "l9_instability_max": 0.8,
    "l9_ca_max": 10,
    "l9_ce_max": 15,
    "l9_params_max": 5,
}


def _build_config(user_config: dict[str, Any]) -> dict[str, Any]:
    """Merge user config with defaults."""
    cfg = dict(_DEFAULTS)
    for k, v in user_config.items():
        if k in cfg:
            cfg[k] = v
    return cfg


# ---------------------------------------------------------------------------
# Metric helpers
# ---------------------------------------------------------------------------


def _clamp(value: float) -> float:
    """Clamp value to [0.0, 1.0]."""
    return max(0.0, min(1.0, value))


def _share_within(values: list[float], threshold: float) -> float:
    """The share of `values` at or under `threshold` — the shape of the maintainability sub-scores.

    Not a mean against the threshold. `1 - mean / threshold` saturated: once the mean crossed the
    threshold the score was zero whatever the distribution under it, so a project with a few
    outliers and one where everything was over the line read the same 0.0 (modifiability, mean
    distance 0.38 against 0.3 on ai_council, 2026-10-21). ADR-154 replaced the same shape in
    reliability and structure. The caller guarantees a non-empty population: an empty one is not
    measured and never reaches this.
    """
    return sum(1 for value in values if value <= threshold) / len(values)


def _safe_avg(values: list[float]) -> float:
    """Average or 0.0 if empty."""
    return sum(values) / len(values) if values else 0.0


# ---------------------------------------------------------------------------
# ISO 25010 Quality Scoring
# ---------------------------------------------------------------------------


def compute_maintainability(
    context: AnalysisContext,
    cfg: dict[str, Any],
) -> list[NodeData]:
    """Compute maintainability sub-attributes."""
    l2 = context.previous_results.get("L2_dependencies")
    l3 = context.previous_results.get("L3_metrics")
    l6 = context.previous_results.get("L6_conventions")
    l8 = context.previous_results.get("L8_smells")

    sub_attrs = [
        ("modularity", _compute_modularity(l2, l8, cfg)),
        ("modifiability", _compute_modifiability(l2, l3, cfg)),
        ("testability", _compute_testability(l3, cfg)),
        ("analysability", _compute_analysability(l6)),
    ]

    return _build_quality_attribute_nodes(
        context.project_id, "maintainability", sub_attrs,
    )


def _build_quality_attribute_nodes(
    project_id: str,
    attribute: str,
    sub_attrs: list[tuple[str, tuple[float | None, dict[str, Any]]]],
) -> list[NodeData]:
    """Build sub-attribute and overall QualityAssessment nodes.

    A sub-attribute whose inputs were absent carries `score = None`, and it is EXCLUDED from the
    overall average rather than folded in as a zero. Averaging an unmeasurable sub-score as 0
    would be the original defect one level up: an absence becoming a verdict, this time a verdict
    about the whole attribute.
    """
    nodes: list[NodeData] = []
    measured: dict[str, float] = {}
    for sub_name, (score, evidence) in sub_attrs:
        nodes.append(_make_quality_node(
            project_id, attribute, sub_name, score, evidence,
        ))
        if score is not None:
            measured[sub_name] = _clamp(score)

    # Every sub-attribute unmeasurable → the attribute itself is unmeasurable. `unmeasured` names
    # which ones, so a reader sees WHICH half of the picture is missing rather than a bare number
    # over an unknown denominator.
    overall = _safe_avg(list(measured.values())) if measured else None
    evidence: dict[str, Any] = dict(measured)
    unmeasured = [name for name, _ in sub_attrs if name not in measured]
    if unmeasured:
        evidence["unmeasured"] = unmeasured
    nodes.append(_make_quality_node(project_id, attribute, "overall", overall, evidence))
    return nodes


def _make_quality_node(
    project_id: str, attribute: str, sub_attribute: str,
    score: float | None, evidence: dict[str, Any],
) -> NodeData:
    """Create a QualityAssessment node.

    `score = None` is WRITTEN as `None` and marks the node `measurable = False`. `None` travels as
    an absence (`UpsertNodeRequest.absent_properties`) and the store REMOVES the property, so a
    score that stopped being measurable cannot keep the number an earlier analysis left: the
    write is `SET n += $props`, a merge, and an omitted key keeps its old value. (It was omitted
    until 2026-09-23, when a `None` could only travel as the string `"null"`.) An absent property
    is the graph's own way of saying "no data", and `instability` already carries that state.

    `measurable` is written for the graph to describe itself and is deliberately
    NOT read back: `score is None` already carries the same fact, and two
    representations of one fact diverge at the first edit to either. A reader
    that starts consulting the flag re-opens that gap — the absent `score` is
    the contract.
    """
    properties: dict[str, Any] = {
        "attribute": attribute,
        "sub_attribute": sub_attribute,
        "evidence": json.dumps(evidence),
        "measurable": score is not None,
        "score": round(_clamp(score), 2) if score is not None else None,
    }
    return NodeData(
        fqn=f"{project_id}::quality/{attribute}.{sub_attribute}"
        if sub_attribute != "overall"
        else f"{project_id}::quality/{attribute}",
        label="QualityAssessment",
        properties=properties,
    )


def _compute_modularity(
    l2: AnalysisResult | None,
    l8: AnalysisResult | None,
    cfg: dict[str, Any],
) -> tuple[float | None, dict[str, Any]]:
    """Modularity: the share of coupled packages within BOTH the afferent and efferent threshold.

    `None` when no package carries coupling. TypeScript's L2 writes dependency edges and no
    package node at all; the empty list averaged to 0, which scored as far below every threshold —
    perfect modularity nobody measured.

    A cycle does not lower this score. It used to multiply it by 0.7, which charged one fact twice
    with a weight nobody derived: cycles are what the health score's structure dimension measures
    and what the L8 cyclic dependency fitness check counts. `cycle_count` stays in the evidence.
    """
    coupled = [n for n in (l2.nodes if l2 else []) if "afferent_coupling" in n.properties]
    cycle_count = sum(
        1 for n in (l8.nodes if l8 else []) if n.properties.get("smell_type") == "cyclic_dependency"
    )
    evidence: dict[str, Any] = {"packages": len(coupled)}
    if cycle_count:
        evidence["cycle_count"] = cycle_count
    if not coupled:
        return None, evidence

    # Within means neither coupling exceeds its own limit.
    within = sum(
        1 for n in coupled
        if n.properties["afferent_coupling"] <= cfg["l9_ca_max"]
        and n.properties.get("efferent_coupling", 0) <= cfg["l9_ce_max"]
    )
    evidence.update({
        "within": within,
        "avg_ca": round(_safe_avg([n.properties["afferent_coupling"] for n in coupled]), 2),
        "avg_ce": round(_safe_avg([n.properties.get("efferent_coupling", 0) for n in coupled]), 2),
    })
    return within / len(coupled), evidence


def _compute_modifiability(
    l2: AnalysisResult | None,
    l3: AnalysisResult | None,
    cfg: dict[str, Any],
) -> tuple[float | None, dict[str, Any]]:
    """The share of judged packages within `l9_distance_max` of Martin's main sequence, D = |A + I - 1|.

    A layer violation does not lower this score. It used to multiply it by 0.8 — one fact charged
    twice, with a weight nobody derived: layer violations are what the `No layer violations`
    fitness check counts.

    ## The two halves live in different layers, and nothing merges them

    `instability` is written by L2, `abstractness` by L3, and `previous_results` is never
    enriched — its only writers key each layer under its own name. This function therefore has to
    join them itself, by FQN. Reading `abstractness` off an L2 node cannot work and did not:
    `.get("abstractness", 0.0)` returned the default on every node, always, so the expression was
    identically `1 - I` and the score was `0.0` on 25 of 26 projects — inverted, too, since the
    one project scoring above zero was the most unstable of all.

    The graph is a red herring here. Neo4j does hold both properties on one node (4 806 of them),
    but L9 reads the plugin's in-memory result, one step before storage.

    ## A package that cannot be judged is EXCLUDED, and the exclusion is reported

    Either input may be genuinely absent: no dependency edges at all, or no classes at all. Those
    are not zeros — a package with nothing to be abstract about is not "fully concrete", and one
    with no edges is not "maximally stable". Both defaults reaching the formula put 1 370 packages
    at D = 1.0, the worst verdict the metric can give, produced by two absences of data.

    When NO package can be judged the score is `None`, not a number. The project's own rule: a
    metric that cannot be computed says so and never reports zero. `judged` and `unjudged` travel
    in the evidence so a reader can see the denominator rather than infer it.
    """
    if not l2:
        # No dependency layer: not a pass. It used to fall through to the 1.0 it started from.
        return None, {"judged": 0, "unjudged": 0}

    abstractness_by_fqn = {
        n.fqn: n.properties["abstractness"]
        for n in (l3.nodes if l3 else [])
        if "abstractness" in n.properties
    }
    distances: list[float] = []
    unjudged = 0
    for node in l2.nodes:
        instability = node.properties.get("instability")
        abstractness = abstractness_by_fqn.get(node.fqn)
        if instability is None or abstractness is None:
            unjudged += 1
            continue
        distances.append(abs(abstractness + instability - 1.0))

    evidence: dict[str, Any] = {"judged": len(distances), "unjudged": unjudged}
    if not distances:
        # Nothing could be judged. Not 0.0 (a verdict nobody earned) and not 1.0 (a pass
        # nobody earned either) — absent, and the evidence says how many were skipped.
        return None, evidence
    threshold = cfg["l9_distance_max"]
    evidence["within"] = sum(1 for distance in distances if distance <= threshold)
    evidence["avg_distance"] = round(_safe_avg(distances), 2)
    return _share_within(distances, threshold), evidence


def _compute_testability(
    l3: AnalysisResult | None,
    cfg: dict[str, Any],
) -> tuple[float | None, dict[str, Any]]:
    """The share of measured functions within `l9_cc_max` — `None` when no function carries one.

    `l9_cc_max` is the same constant the `Max cyclomatic complexity` fitness check reads, so the
    score and the check cannot disagree about where the line is.
    """
    cc_values = [
        n.properties["cyclomatic_complexity"]
        for n in (l3.nodes if l3 else [])
        if n.label == "Function" and "cyclomatic_complexity" in n.properties
    ]
    if not cc_values:
        return None, {"functions": 0}
    threshold = cfg["l9_cc_max"]
    return _share_within(cc_values, threshold), {
        "functions": len(cc_values),
        "within": sum(1 for cc in cc_values if cc <= threshold),
        "avg_cc": round(_safe_avg(cc_values), 2),
        "max_cc": max(cc_values),
    }


#: Analysability's parts and their weights. A part nothing measured is left out and the rest are
#: renormalised: counting it as 0 would fail a JavaScript project for types it cannot write.
_ANALYSABILITY_WEIGHTS: tuple[tuple[str, str, float], ...] = (
    ("naming_score", "naming_style_score", 0.3),
    ("type_hint_coverage", "type_hint_coverage", 0.4),
    ("docstring_coverage", "docstring_coverage", 0.3),
)


def _compute_analysability(
    l6: AnalysisResult | None,
) -> tuple[float | None, dict[str, Any]]:
    """Analysability from naming, type annotations and documentation — over what was measured.

    Read through `project_convention_totals`: on a multi-language project the L6 metadata is
    namespaced, and a flat read of it returned the defaults — 0.0 for types and docs — on every
    such project. No L6 at all, or nothing measurable in it, is `None`: not a pass, not a fail.
    """
    if not l6:
        return None, {"unmeasured": [name for name, _, _ in _ANALYSABILITY_WEIGHTS]}
    totals = project_convention_totals(l6)
    evidence: dict[str, Any] = {
        name: totals[key] for name, key, _ in _ANALYSABILITY_WEIGHTS
    }
    evidence.update({count: totals[count] for count in (
        "naming_judged", "type_hint_measured", "docstring_applicable",
    )})
    measured = [(totals[key], weight) for _, key, weight in _ANALYSABILITY_WEIGHTS if totals[key] is not None]
    unmeasured = [name for name, key, _ in _ANALYSABILITY_WEIGHTS if totals[key] is None]
    if unmeasured:
        evidence["unmeasured"] = unmeasured
    if not measured:
        return None, evidence
    total_weight = sum(weight for _, weight in measured)
    return sum(value * weight for value, weight in measured) / total_weight, evidence


def compute_reliability(
    context: AnalysisContext,
    cfg: dict[str, Any],
) -> list[NodeData]:
    """Reliability as the share of production packages that no architecture smell names.

    ## What it does not measure

    Nothing here runs the code: faults, error handling, recovery and availability are not read.
    The number is a STRUCTURAL proxy for ISO 25010 maturity — packages caught in cycles, god
    components, hubs, unstable interfaces and layer violations are where defects concentrate.
    A smell that names no package — `dense_structure` is a property of the whole graph,
    `scattered_functionality` names a file from change history — cannot lower a share of packages
    without a guess; it is counted by type in `evidence.unattributed` instead. A smell that names
    only test code is counted in `evidence.in_test_code`.

    ## Why a share

    It was `1 - 0.15 * architecture_smell_count`: the seventh smell reached 0.0 and every later
    one changed nothing, so Keycloak's 814 and a project's seven read the same. A share of
    packages scales with the project, and a package named by several smells counts once.

    ## Population

    The packages the smell detectors judge: every L2 package carrying coupling, and every
    endpoint of a DEPENDS_ON edge (TypeScript's L2 writes the edges and no package node). Test
    code — `is_test` on the L2 node, or on the L1 node L2 was built from — is outside it.

    `None` when smell detection did not run, or when no production package exists: nothing was
    judged, which is not the same as nothing wrong.
    """
    project_id = context.project_id
    l8 = context.previous_results.get("L8_smells")
    if l8 is None or l8.errors:
        return [_make_quality_node(project_id, "reliability", "overall", None, {
            "reason": "architecture smells were not detected on this run",
        })]

    packages, tests = _judged_packages(context)
    production = packages - tests
    smell_types = {
        n.fqn: str(n.properties.get("smell_type", ""))
        for n in l8.nodes
        if n.properties.get("category") == "architecture"
    }
    targets: dict[str, set[str]] = {}
    for edge in l8.edges:
        if edge.edge_type == "DETECTED_IN" and edge.source_fqn in smell_types:
            targets.setdefault(edge.source_fqn, set()).add(edge.target_fqn)

    affected: set[str] = set()
    unattributed: Counter[str] = Counter()
    in_test_code = 0
    for smell, smell_type in smell_types.items():
        named = targets.get(smell, set()) & packages
        if not named:
            unattributed[smell_type] += 1
        elif named <= tests:
            in_test_code += 1
        affected |= named & production

    evidence: dict[str, Any] = {
        "packages": len(production),
        "affected": len(affected),
        "architecture_smells": len(smell_types),
        "unattributed": dict(sorted(unattributed.items())),
        "in_test_code": in_test_code,
    }
    if not production:
        evidence["reason"] = "no production package to judge"
        return [_make_quality_node(project_id, "reliability", "overall", None, evidence)]

    verb = "is" if len(affected) == 1 else "are"
    evidence["basis"] = (
        f"{len(affected)} of {len(production)} production packages {verb} named by an architecture smell"
    )
    score = 1.0 - len(affected) / len(production)
    return [_make_quality_node(project_id, "reliability", "overall", score, evidence)]


def _judged_packages(context: AnalysisContext) -> tuple[set[str], set[str]]:
    """(every package the smell detectors judge, the test code among them).

    Test code is decided by `is_test_node` — the rule the write path marks the graph by — over
    what L2 and L1 say about each package: a mark on either, or a test path or FQN. Asking any
    other question would score as production a package the graph's own filters call a test.
    """
    l2 = context.previous_results.get("L2_dependencies")
    if l2 is None:
        return set(), set()
    packages = {n.fqn for n in l2.nodes if "afferent_coupling" in n.properties}
    packages |= {
        fqn for e in l2.edges if e.edge_type == "DEPENDS_ON" for fqn in (e.source_fqn, e.target_fqn)
    }
    return packages, which_are_test_code(packages, l2, context.previous_results.get("L1_structure"))


#: Why the security node carries no number, said where the dashboard and the agent read it.
SECURITY_NOT_MEASURED_REASON = (
    "no native security analysis; an external analysis source with a security rating measures it"
)


def compute_security(
    context: AnalysisContext,
    cfg: dict[str, Any],
) -> list[NodeData]:
    """Security is NOT measured natively, and the node says so and what would measure it.

    Nothing in L1-L8 inspects code for vulnerabilities — no taint analysis, no secret scan, no
    dependency audit. The node carried a constant 0.5 ("neutral"), and the health score blended
    it in at a quarter of its weight, so every native-only project was graded on a review that
    never happened. The health score takes a connected source's security rating for this
    dimension (ADR-040); without one the dimension is left out, not guessed.
    """
    return [_make_quality_node(context.project_id, "security", "overall", None, {
        "reason": SECURITY_NOT_MEASURED_REASON,
    })]


# ---------------------------------------------------------------------------
# Fitness Functions
# ---------------------------------------------------------------------------


def _count_smells(l8: AnalysisResult | None, smell_type: str) -> int:
    """Count smell nodes of a given type in L8 results."""
    if not l8:
        return 0
    return sum(
        1 for n in l8.nodes
        if n.properties.get("smell_type") == smell_type
    )


#: A fitness check whose input nothing could measure: neither a pass nor a fail, and it carries no
#: `current_value` at all — a number there would be one nobody measured.
NOT_MEASURED = "not_measured"


def _make_fitness_node(
    project_id: str,
    fqn_suffix: str,
    name: str,
    quality_attribute: str,
    threshold: str,
    current_value: str | None,
    status: str,
    severity: str,
) -> NodeData:
    """Create a FitnessFunction NodeData. `current_value = None` travels as absence."""
    return NodeData(
        fqn=f"{project_id}::fitness/{fqn_suffix}",
        label="FitnessFunction",
        properties={
            "name": name,
            "type": "atomic",
            "quality_attribute": quality_attribute,
            "threshold": threshold,
            "current_value": current_value,
            "status": status,
            "severity": severity,
        },
    )


#: How many offenders a counting check names. The count is still the check's own `current_value`;
#: the list is the part a reader acts on — the MCP dashboard prints ten, the Metrics tab five.
OFFENDERS_NAMED = 10


def _offender(fqn: str | None, name: str, props: dict[str, Any], detail: str) -> dict[str, Any]:
    """One counted entity, in the shape every reader renders: what it is, where it is, why."""
    return {
        "fqn": fqn,
        "name": name,
        "file_path": props.get("file_path"),
        "start_line": props.get("start_line"),
        "detail": detail,
    }


def _smell_offenders(l8: AnalysisResult | None, smell_type: str) -> list[dict[str, Any]]:
    """The smells a smell-counting check counted, the largest first, cut to `OFFENDERS_NAMED`."""
    smells = [n for n in l8.nodes if n.properties.get("smell_type") == smell_type] if l8 else []
    smells.sort(key=lambda n: (-int(n.properties.get("loc") or 0), n.fqn))
    return [
        _offender(
            n.properties.get("entity_fqn"), smell_subject_name(n.fqn, smell_type),
            n.properties, str(n.properties.get("description", "")),
        )
        for n in smells[:OFFENDERS_NAMED]
    ]


def _naming(node: NodeData, offenders: list[dict[str, Any]], kind: str | None = None) -> NodeData:
    """Attach to a counting check the entities its count was taken over.

    The producer names them because only the producer knows which population it counted: both
    readers used to guess it from the check's display name through a hand-kept map, and both
    mapped "Max cyclomatic complexity" to `long_method` — a smell that also fires on length alone,
    so the list under a count of 571 named 1 964 entities, most of them long and simple
    (2026-10-21). An empty list is a recorded "none"; a score check (type hints, naming) carries no
    `offenders` key at all, and neither does a node an older analysis wrote. `offender_kind` is the
    smell type when the offenders are smells, so a reader can open the full list; it is absent when
    they are functions no smell names.
    """
    node.properties["offenders"] = offenders
    if kind is not None:
        node.properties["offender_kind"] = kind
    return node


def _ff_cyclic_deps(project_id: str, l8: AnalysisResult | None) -> NodeData:
    """FF1: Count the cyclic dependency findings emitted by L8."""
    count = _count_smells(l8, "cyclic_dependency")
    return _naming(_make_fitness_node(
        project_id, "no_cyclic_dependencies", CYCLIC_DEPENDENCY_FINDINGS,
        "maintainability.modularity", "== 0", str(count),
        "pass" if count == 0 else "fail", "critical",
    ), _smell_offenders(l8, "cyclic_dependency"), "cyclic_dependency")


def _ff_layer_violations(project_id: str, l8: AnalysisResult | None) -> NodeData:
    """FF2: No layer violations."""
    count = _count_smells(l8, "layer_violation")
    return _naming(_make_fitness_node(
        project_id, "no_layer_violations", "No layer violations",
        "maintainability.modifiability", "== 0", str(count),
        "pass" if count == 0 else "fail", "critical",
    ), _smell_offenders(l8, "layer_violation"), "layer_violation")


def _ff_complexity(
    project_id: str, l3: AnalysisResult | None, cfg: dict[str, Any],
) -> NodeData:
    """FF3: Max cyclomatic complexity below threshold — counted over L3 functions, not over smells."""
    cc_max = cfg["l9_cc_max"]
    complex_functions = sorted(
        (
            n for n in (l3.nodes if l3 else [])
            if n.label == "Function" and n.properties.get("cyclomatic_complexity", 0) > cc_max
        ),
        key=lambda n: (-n.properties["cyclomatic_complexity"], n.properties.get("name", ""), n.fqn),
    )
    return _naming(_make_fitness_node(
        project_id, "max_cyclomatic_complexity",
        f"Max cyclomatic complexity < {cc_max}",
        "maintainability.testability", f"< {cc_max}", str(len(complex_functions)),
        "pass" if not complex_functions else "fail", "high",
    ), [
        _offender(
            n.fqn, str(n.properties.get("name", "")), n.properties,
            f"cc={n.properties['cyclomatic_complexity']}",
        )
        for n in complex_functions[:OFFENDERS_NAMED]
    ])


def _ff_god_classes(project_id: str, l8: AnalysisResult | None) -> NodeData:
    """FF4: No god classes."""
    count = _count_smells(l8, "god_class")
    return _naming(_make_fitness_node(
        project_id, "no_god_classes", "No god classes",
        "maintainability.modularity", "== 0", str(count),
        "pass" if count == 0 else "fail", "high",
    ), _smell_offenders(l8, "god_class"), "god_class")


def _ff_type_hints(
    project_id: str, l6: AnalysisResult | None, cfg: dict[str, Any],
) -> NodeData:
    """FF5: Type hint coverage above threshold — `not_measured` where no type could be written."""
    coverage = project_convention_totals(l6)["type_hint_coverage"] if l6 else None
    threshold = cfg["l9_type_hint_threshold"]
    return _make_fitness_node(
        project_id, "type_hint_coverage",
        f"Type hint coverage >= {threshold:.0%}",
        "maintainability.analysability", f">= {threshold}",
        None if coverage is None else str(round(coverage, 2)),
        _graded_status(coverage, threshold, threshold * 0.75), "medium",
    )


def _graded_status(value: float | None, passing: float, warning: float) -> str:
    """`pass` / `warning` / `fail` by two floors, or `not_measured` when there is no value."""
    if value is None:
        return NOT_MEASURED
    if value >= passing:
        return "pass"
    return "warning" if value >= warning else "fail"


def _ff_long_methods(project_id: str, l8: AnalysisResult | None) -> NodeData:
    """FF6: No long methods."""
    count = _count_smells(l8, "long_method")
    return _naming(_make_fitness_node(
        project_id, "no_long_methods", "No long methods",
        "maintainability.testability", "== 0", str(count),
        "pass" if count == 0 else "fail", "medium",
    ), _smell_offenders(l8, "long_method"), "long_method")


def _ff_naming(project_id: str, l6: AnalysisResult | None) -> NodeData:
    """FF7: Naming compliance above 90% — `not_measured` without L6, never a pass nobody earned."""
    score = project_convention_totals(l6)["naming_style_score"] if l6 else None
    return _make_fitness_node(
        project_id, "naming_compliance", "Naming compliance >= 90%",
        "maintainability.analysability", ">= 0.9",
        None if score is None else str(round(score, 2)),
        _graded_status(score, 0.9, 0.7), "low",
    )


def evaluate_fitness_functions(
    context: AnalysisContext,
    cfg: dict[str, Any],
) -> tuple[list[NodeData], list[EdgeData]]:
    """Evaluate all fitness functions against analysis results."""
    project_id = context.project_id
    l3 = context.previous_results.get("L3_metrics")
    l6 = context.previous_results.get("L6_conventions")
    l8 = context.previous_results.get("L8_smells")

    nodes = [
        _ff_cyclic_deps(project_id, l8),
        _ff_layer_violations(project_id, l8),
        _ff_complexity(project_id, l3, cfg),
        _ff_god_classes(project_id, l8),
        _ff_type_hints(project_id, l6, cfg),
        _ff_long_methods(project_id, l8),
        _ff_naming(project_id, l6),
    ]
    return nodes, []


# ---------------------------------------------------------------------------
# Plugin
# ---------------------------------------------------------------------------


class QualityAssessmentPlugin:
    """L9: ISO 25010 Quality Assessment and Fitness Functions.

    Language-agnostic — works with data from L2, L3, L4, L6, L8.
    Creates QualityAssessment and FitnessFunction nodes.
    """

    @hookimpl
    def assess_quality(self, context: AnalysisContext) -> AnalysisResult:
        cfg = _build_config(context.config)

        nodes: list[NodeData] = []
        edges: list[EdgeData] = []

        # ISO 25010 quality scoring
        nodes.extend(compute_maintainability(context, cfg))
        nodes.extend(compute_reliability(context, cfg))
        nodes.extend(compute_security(context, cfg))

        # Fitness functions
        ff_nodes, ff_edges = evaluate_fitness_functions(context, cfg)
        nodes.extend(ff_nodes)
        edges.extend(ff_edges)

        return AnalysisResult(
            layer="L9_quality",
            language=context.language,
            nodes=nodes,
            edges=edges,
            metadata=_build_summary_metadata(nodes),
        )


def _build_summary_metadata(nodes: list[NodeData]) -> dict[str, Any]:
    """Compute summary metadata from quality and fitness nodes.

    An unmeasured attribute reads as `None`; the pass rate is over the checks that were JUDGED —
    a `not_measured` check is neither a pass nor a fail — and is `None` when none were.
    """
    quality_scores = {
        n.properties["attribute"]: n.properties.get("score")
        for n in nodes
        if n.label == "QualityAssessment"
        and n.properties.get("sub_attribute") == "overall"
    }

    statuses = [n.properties.get("status") for n in nodes if n.label == "FitnessFunction"]
    fitness_pass = statuses.count("pass")
    judged = len(statuses) - statuses.count(NOT_MEASURED)

    return {
        "quality_scores": quality_scores,
        "fitness_total": len(statuses),
        "fitness_pass": fitness_pass,
        "fitness_warning": statuses.count("warning"),
        "fitness_fail": statuses.count("fail"),
        "fitness_not_measured": statuses.count(NOT_MEASURED),
        "fitness_pass_rate": round(fitness_pass / judged, 2) if judged else None,
    }
