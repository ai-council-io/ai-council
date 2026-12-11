"""A failing fitness function names the entities its count was taken over — and only those.

Measured 2026-10-21 on ai_council: `get_quality_dashboard` printed "Max cyclomatic complexity < 15"
with `value="571"` and ten `Long method: …` violations under it, the first of them carrying no `cc`
at all (`store_task_overlay (loc=38)`), and `<truncated remaining="1954">` — 1 964 offenders for a
count of 571. The UI's Metrics tab showed the same list. Both readers guessed the offenders from the
check's DISPLAY NAME through a hand-kept map (`_FF_SMELL_MAP` in the MCP formatter,
`FF_TO_SMELL_TYPES` in `MetricsTab.tsx`), and both mapped the complexity check to `long_method` —
a smell that fires on `loc > 30` OR `cc > 15`, so most of what it names is long and simple. The
name also carries the configurable threshold (`< {l9_cc_max}`), so changing it would have silently
emptied the lookup.

So the producer names the population it counted. The answers are known before the run: of three
functions, one is short and branchy (cc 17, loc 19), one is long and straight (cc 1, loc 40), one is
small. The complexity check counts exactly one and must name exactly that one, through every hop a
reader gets it from: the real L1-L9 plugins, the real serialisation into the store, the real
projection graph-service asks Neo4j for, the gateway schema, and the MCP formatter.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from ai_council_plugins.context import AnalysisResult
from ai_council_plugins.runner import run_analysis
from analysis_worker.serialization import stringify_properties
from api_gateway.schemas.metrics import MetricsDashboardResponse
from graph_service.domain.quality import FITNESS_CYPHER, _parse_fitness_rows
from mcp_server.tools.formatters import format_quality

_BRANCHES = "\n".join(f"    if x == {i}:\n        return {i}" for i in range(16))
_LONG = "\n".join(f"    v{i} = {i}" for i in range(40))

_SOURCE = f'''"""Three functions whose metrics are known before the analysis runs."""


def branchy(x):
{_BRANCHES}
    return -1


def straight():
{_LONG}
    return v0


def small(a):
    return a
'''


@pytest.fixture(scope="module")
def results(tmp_path_factory: pytest.TempPathFactory) -> dict[str, AnalysisResult]:
    root = tmp_path_factory.mktemp("offenders")
    (root / "pkg").mkdir()
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "work.py").write_text(_SOURCE, encoding="utf-8")
    return run_analysis(root, "p", ["python"], layers=["L1", "L2", "L3", "L8", "L9"])


def _fitness_node(results: dict[str, AnalysisResult], suffix: str) -> dict[str, Any]:
    found = [
        n.properties for n in results["L9_quality"].nodes
        if n.label == "FitnessFunction" and n.fqn.endswith(f"::fitness/{suffix}")
    ]
    assert len(found) == 1, f"one FitnessFunction ::fitness/{suffix}, got {len(found)}"
    return found[0]


def _function_cc(results: dict[str, AnalysisResult], name: str) -> int:
    """The positive control's input, read off the producer rather than assumed."""
    for node in results["L3_metrics"].nodes:
        if node.label == "Function" and node.properties.get("name") == name:
            return int(node.properties["cyclomatic_complexity"])
    raise AssertionError(f"L3 produced no Function {name!r}")


def _as_stored_row(properties: dict[str, Any]) -> dict[str, Any]:
    """What graph-service gets back for a node stored from these properties.

    The serialisation is the real one. The row's keys are read off `FITNESS_CYPHER` itself — the
    aliases it projects and the properties it asks for — so a property the projection forgets to
    ask for is missing here exactly as it would be missing from Neo4j's answer.
    """
    stored = stringify_properties(properties)
    projected = re.findall(r"ff\.(\w+) AS (\w+)", FITNESS_CYPHER)
    assert projected, "FITNESS_CYPHER no longer reads `ff.<property> AS <alias>`"
    return {alias: stored.get(prop) for prop, alias in projected}


def _through_every_hop(results: dict[str, AnalysisResult]) -> tuple[list[dict[str, Any]], str]:
    rows = [
        _as_stored_row(n.properties) for n in results["L9_quality"].nodes
        if n.label == "FitnessFunction"
    ]
    functions, summary = _parse_fitness_rows(rows)
    dashboard = MetricsDashboardResponse.model_validate({
        "quality_scores": [], "fitness_functions": functions, "fitness_summary": summary,
    }).model_dump()
    return dashboard["fitness_functions"], format_quality(dashboard)


def _function_block(text: str, name: str) -> str:
    start = text.index(f'<function name="{name}"')
    end = text.find("</function>", start)
    assert end != -1, f"{name!r} rendered no violations at all:\n{text[start:start + 400]}"
    return text[start:end]


class TestTheProducerNamesWhatItCounted:
    def test_the_inputs_are_what_the_test_says_they_are(self, results: dict[str, AnalysisResult]) -> None:
        assert _function_cc(results, "branchy") > 15
        assert _function_cc(results, "straight") <= 15

    def test_the_complexity_check_names_the_branchy_function_and_only_it(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        ff = _fitness_node(results, "max_cyclomatic_complexity")
        assert ff["current_value"] == "1"
        names = [o["name"] for o in ff["offenders"]]
        assert names == ["branchy"], f"the check counted one function and named {names}"

    def test_the_long_method_check_names_both_long_methods(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        ff = _fitness_node(results, "no_long_methods")
        assert ff["current_value"] == "2"
        assert sorted(o["name"] for o in ff["offenders"]) == ["branchy", "straight"]
        assert ff["offender_kind"] == "long_method"

    def test_a_passing_count_check_records_that_it_named_nobody(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        ff = _fitness_node(results, "no_god_classes")
        assert ff["status"] == "pass"
        assert ff["offenders"] == [], "an empty list says 'checked, none'; absence would say 'not recorded'"

    def test_a_score_check_has_no_offenders_to_name(self, results: dict[str, AnalysisResult]) -> None:
        ff = _fitness_node(results, "naming_compliance")
        assert "offenders" not in ff


class TestTheReaderGetsWhatTheProducerNamed:
    def test_the_gateway_keeps_the_offenders(self, results: dict[str, AnalysisResult]) -> None:
        functions, _ = _through_every_hop(results)
        cc = next(f for f in functions if f["name"].startswith("Max cyclomatic complexity"))
        assert [o["name"] for o in cc["offenders"]] == ["branchy"]
        assert cc["offenders"][0]["file_path"].endswith("pkg/work.py")
        assert cc["offenders"][0]["start_line"] > 0

    def test_the_agent_sees_the_branchy_function_under_the_complexity_check(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        _, text = _through_every_hop(results)
        block = _function_block(text, "Max cyclomatic complexity &lt; 15")
        assert "branchy" in block
        assert "straight" not in block, "a long, simple method is not a complexity offender"

    def test_the_agent_sees_both_long_methods_under_the_long_method_check(
        self, results: dict[str, AnalysisResult],
    ) -> None:
        _, text = _through_every_hop(results)
        block = _function_block(text, "No long methods")
        assert "branchy" in block and "straight" in block
