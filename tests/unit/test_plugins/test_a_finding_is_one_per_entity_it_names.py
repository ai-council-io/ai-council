"""A code smell is one finding per entity it names — never one per NAME.

`_add_smell` built the finding's FQN from the entity's bare name: `smell/long_method:configure`.
Every long method called `configure` in a project was therefore ONE node — the graph merges by
FQN — whose `loc`, file and line belonged to whichever method was written last, with a
DETECTED_IN edge to each of them. Measured on Keycloak, 2026-09-24: 3 796 long methods behind 3 212
finding nodes; one node carried 33 `configure` methods of 33 classes and said `loc=84`.

The fixture below gives two classes a long method and a many-parameter method of the same names
and runs the REAL L1-L3 and L8. Each finding must name exactly one entity, carry that entity's own
measure, and the count of code findings must equal the count of entities they name.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from ai_council_plugins.context import AnalysisContext, AnalysisResult, EdgeData, Language
from ai_council_plugins.l8_smells.common import SmellDetectionPlugin
from ai_council_plugins.runner import run_analysis


def _class(package: str, name: str, lines: int) -> str:
    body = "".join(f"        int v{i} = {i};\n" for i in range(lines))
    many = ", ".join(f"int p{i}" for i in range(7))
    return (
        f"package {package};\n"
        f"public class {name} {{\n"
        f"    public void configure() {{\n{body}    }}\n"
        f"    public int build({many}) {{\n        return p0;\n    }}\n"
        f"}}\n"
    )


def _smells(tmp_path: Path) -> AnalysisResult:
    files = {
        "src/app/a/RealmConfig.java": _class("app.a", "RealmConfig", 40),
        "src/app/b/ClientConfig.java": _class("app.b", "ClientConfig", 60),
    }
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    result = run_analysis(tmp_path, "p", [Language.JAVA], layers=["L1", "L2", "L3", "L8"])["L8_smells"]
    assert not result.errors, result.errors
    return result


def _targets(result: AnalysisResult) -> dict[str, set[str]]:
    found: dict[str, set[str]] = defaultdict(set)
    for edge in result.edges:
        if edge.edge_type == "DETECTED_IN":
            found[edge.source_fqn].add(edge.target_fqn)
    return found


def _code_smells(result: AnalysisResult) -> dict[str, dict[str, object]]:
    """Code findings by FQN — the graph merges nodes by FQN, so the last write of one is what stays."""
    merged: dict[str, dict[str, object]] = {}
    for node in result.nodes:
        if node.label == "ArchSmell" and node.properties.get("category") == "code":
            merged[node.fqn] = node.properties
    return merged


def test_two_long_methods_of_one_name_are_two_findings(tmp_path: Path) -> None:
    result = _smells(tmp_path)
    targets = _targets(result)
    long_methods = [f for f, p in _code_smells(result).items() if p["smell_type"] == "long_method"]

    assert len(long_methods) == 2, long_methods
    for fqn in long_methods:
        assert len(targets[fqn]) == 1, f"{fqn} names {sorted(targets[fqn])}"


def test_each_finding_carries_its_own_entity_s_measure(tmp_path: Path) -> None:
    """With one node per name the second write's `loc` and line stood for both methods."""
    result = _smells(tmp_path)
    targets = _targets(result)
    locs = {
        next(iter(targets[fqn])).rsplit(".", 2)[-2]: props["loc"]
        for fqn, props in _code_smells(result).items() if props["smell_type"] == "long_method"
    }

    assert locs == {"RealmConfig": 42, "ClientConfig": 62}


def test_a_finding_keeps_its_readable_name_and_not_its_subject_s_path(tmp_path: Path) -> None:
    """Knowledge binds by substring of an FQN: a finding FQN carrying `app.a.RealmConfig` would
    bind every note about that module to the findings about its functions as well."""
    result = _smells(tmp_path)
    fqns = [fqn for fqn, props in _code_smells(result).items() if props["smell_type"] == "long_method"]

    assert all(fqn.split("::smell/long_method:", 1)[1].startswith("configure@") for fqn in fqns), fqns
    assert not [fqn for fqn in fqns if "app.a" in fqn or "app.b" in fqn], fqns


def _layer_violations(*pairs: tuple[str, str, str, str]) -> list[str]:
    """Run L8 over L4 violations given as (source fqn, source name, target fqn, target name)."""
    l4 = AnalysisResult(layer="L4_architecture", language=Language.JAVA, edges=[
        EdgeData(source, target, "VIOLATES_DEPENDENCY",
                 properties={"source_name": source_name, "target_name": target_name,
                             "source_layer": 1, "target_layer": 2})
        for source, source_name, target, target_name in pairs
    ])
    l2 = AnalysisResult(layer="L2_dependencies", language=Language.JAVA)
    context = AnalysisContext(
        project_id="p", project_path=Path("/tmp"), language=Language.JAVA,
        previous_results={"L2_dependencies": l2, "L4_architecture": l4},
    )
    result = SmellDetectionPlugin().detect_smells(context=context)
    assert result is not None
    return sorted({n.fqn for n in result.nodes if n.properties.get("smell_type") == "layer_violation"})


def test_a_layer_violation_is_about_its_edge_not_its_source() -> None:
    """A violation's DETECTED_IN names only its source, yet two targets are two violations — even
    when both targets carry the same layer name, so the readable part of the id cannot tell them apart."""
    found = _layer_violations(
        ("p::pkg/app", "application", "p::pkg/billing/infra", "infrastructure"),
        ("p::pkg/app", "application", "p::pkg/orders/infra", "infrastructure"),
    )

    assert len(found) == 2, found


def test_layer_violations_of_like_named_packages_stay_apart() -> None:
    """The old id was `source_name-target_name`: two modules' `application → infrastructure` were one."""
    found = _layer_violations(
        ("p::pkg/billing/app", "application", "p::pkg/billing/infra", "infrastructure"),
        ("p::pkg/orders/app", "application", "p::pkg/orders/infra", "infrastructure"),
    )

    assert len(found) == 2, found


def test_there_are_as_many_code_findings_as_entities_they_name(tmp_path: Path) -> None:
    """Across every code smell type the fixture triggers, not only the one built for above."""
    result = _smells(tmp_path)
    targets = _targets(result)
    code = _code_smells(result)
    named = {(props["smell_type"], frozenset(targets[fqn])) for fqn, props in code.items()}

    assert all(len(targets[fqn]) == 1 for fqn in code), {f: sorted(targets[f]) for f in code}
    assert len(named) == len(code)
    assert {kind for kind, _ in named} >= {"long_method", "too_many_parameters"}
