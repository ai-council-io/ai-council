"""Unit tests for L10 Diagram Generation plugin."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l10_diagrams.common import (
    DiagramPlugin,
    _extract_class_name,
    _extract_component_name,
    _mermaid_id,
    generate_class_diagram,
    generate_dependency_graph,
    generate_fitness_dashboard,
    generate_layer_diagram,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_context(
    *,
    l2_edges: list[EdgeData] | None = None,
    l3_nodes: list[NodeData] | None = None,
    l3_edges: list[EdgeData] | None = None,
    l4_nodes: list[NodeData] | None = None,
    l4_edges: list[EdgeData] | None = None,
    l9_nodes: list[NodeData] | None = None,
) -> AnalysisContext:
    previous: dict[str, AnalysisResult] = {}
    if l2_edges is not None:
        previous["L2_dependencies"] = AnalysisResult(
            layer="L2_dependencies",
            language=Language.PYTHON,
            edges=l2_edges,
        )
    if l3_nodes is not None or l3_edges is not None:
        previous["L3_metrics"] = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            nodes=l3_nodes or [],
            edges=l3_edges or [],
        )
    if l4_nodes is not None or l4_edges is not None:
        previous["L4_architecture"] = AnalysisResult(
            layer="L4_architecture",
            language=Language.PYTHON,
            nodes=l4_nodes or [],
            edges=l4_edges or [],
        )
    if l9_nodes is not None:
        previous["L9_quality"] = AnalysisResult(
            layer="L9_quality",
            language=Language.PYTHON,
            nodes=l9_nodes,
        )
    return AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp/fake"),
        language=Language.PYTHON,
        previous_results=previous,
    )


def _make_arch_group(name: str, level: int) -> NodeData:
    return NodeData(
        fqn=f"proj::arch_group/{name}",
        label="ArchGroup",
        properties={"name": name, "layer_level": level},
    )


def _make_fitness(name: str, status: str, **kwargs: str) -> NodeData:
    return NodeData(
        fqn=f"proj::fitness/{_mermaid_id(name)}",
        label="FitnessFunction",
        properties={
            "name": name,
            "type": kwargs.get("type", "atomic"),
            "quality_attribute": kwargs.get("qa", "maintainability"),
            "threshold": kwargs.get("threshold", "== 0"),
            "current_value": kwargs.get("value", "0"),
            "status": status,
            "severity": kwargs.get("severity", "medium"),
        },
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_mermaid_id(self) -> None:
        assert _mermaid_id("my-name") == "my_name"
        assert _mermaid_id("src.bookshop") == "src_bookshop"
        assert _mermaid_id("simple") == "simple"

    def test_extract_component_name(self) -> None:
        assert _extract_component_name("proj::python_package/src.bookshop.domain") == "domain"
        assert _extract_component_name("proj::pkg/simple") == "simple"

    def test_extract_class_name(self) -> None:
        assert _extract_class_name("proj::python_class/src.bookshop.models.User") == "User"
        assert _extract_class_name("proj::class/Simple") == "Simple"


# ---------------------------------------------------------------------------
# Dependency graph
# ---------------------------------------------------------------------------


class TestDependencyGraph:
    def test_generates_flowchart(self) -> None:
        ctx = _make_context(
            l2_edges=[
                EdgeData(
                    source_fqn="proj::pkg/api",
                    target_fqn="proj::pkg/domain",
                    edge_type="DEPENDS_ON",
                    properties={"weight": 3},
                ),
            ],
        )
        result = generate_dependency_graph(ctx)
        assert "graph LR" in result
        assert "api" in result
        assert "domain" in result
        assert "|3|" in result

    def test_no_l2_returns_empty(self) -> None:
        ctx = _make_context()
        assert generate_dependency_graph(ctx) == ""

    def test_no_depends_on_returns_empty(self) -> None:
        ctx = _make_context(
            l2_edges=[
                EdgeData(
                    source_fqn="a",
                    target_fqn="b",
                    edge_type="IMPORTS",
                ),
            ],
        )
        assert generate_dependency_graph(ctx) == ""

    def test_multiple_edges(self) -> None:
        ctx = _make_context(
            l2_edges=[
                EdgeData(
                    source_fqn="proj::pkg/api",
                    target_fqn="proj::pkg/app",
                    edge_type="DEPENDS_ON",
                ),
                EdgeData(
                    source_fqn="proj::pkg/app",
                    target_fqn="proj::pkg/domain",
                    edge_type="DEPENDS_ON",
                ),
            ],
        )
        result = generate_dependency_graph(ctx)
        assert result.count("-->") == 2


# ---------------------------------------------------------------------------
# Layer diagram
# ---------------------------------------------------------------------------


class TestLayerDiagram:
    def test_generates_layers(self) -> None:
        ctx = _make_context(
            l4_nodes=[
                _make_arch_group("domain", 0),
                _make_arch_group("application", 1),
                _make_arch_group("api", 2),
            ],
            l4_edges=[
                EdgeData(
                    source_fqn="proj::arch/api",
                    target_fqn="proj::arch/app",
                    edge_type="ALLOWED_DEPENDENCY",
                    properties={"source_name": "api", "target_name": "application"},
                ),
            ],
        )
        result = generate_layer_diagram(ctx)
        assert "graph TB" in result
        assert "domain" in result
        assert "api --> application" in result

    def test_violations_highlighted(self) -> None:
        ctx = _make_context(
            l4_nodes=[
                _make_arch_group("domain", 0),
                _make_arch_group("app", 1),
            ],
            l4_edges=[
                EdgeData(
                    source_fqn="proj::arch/app",
                    target_fqn="proj::arch/infra",
                    edge_type="VIOLATES_DEPENDENCY",
                    properties={"source_name": "app", "target_name": "infra"},
                ),
            ],
        )
        result = generate_layer_diagram(ctx)
        assert "VIOLATION" in result
        assert "stroke:red" in result

    def test_no_l4_returns_empty(self) -> None:
        ctx = _make_context()
        assert generate_layer_diagram(ctx) == ""


# ---------------------------------------------------------------------------
# Class diagram
# ---------------------------------------------------------------------------


class TestClassDiagram:
    def test_generates_classes(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(
                    fqn="proj::class/User",
                    label="Class",
                    properties={"name": "User", "is_abstract": False, "is_interface": False},
                ),
                NodeData(
                    fqn="proj::class/UserRepo",
                    label="Class",
                    properties={"name": "UserRepo", "is_abstract": True, "is_interface": False},
                ),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/InMemoryUserRepo",
                    target_fqn="proj::class/UserRepo",
                    edge_type="INHERITS",
                ),
            ],
        )
        result = generate_class_diagram(ctx)
        assert "classDiagram" in result
        assert "<<abstract>>" in result
        assert "UserRepo <|-- InMemoryUserRepo" in result

    def test_interface_annotation(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(
                    fqn="proj::class/IRepo",
                    label="Class",
                    properties={"name": "IRepo", "is_interface": True},
                ),
            ],
        )
        result = generate_class_diagram(ctx)
        assert "<<interface>>" in result

    def test_implements_edge(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(
                    fqn="proj::class/IRepo",
                    label="Class",
                    properties={"name": "IRepo", "is_interface": True},
                ),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Impl",
                    target_fqn="proj::class/IRepo",
                    edge_type="IMPLEMENTS",
                ),
            ],
        )
        result = generate_class_diagram(ctx)
        assert "IRepo <|.. Impl" in result

    def test_no_l3_returns_empty(self) -> None:
        ctx = _make_context()
        assert generate_class_diagram(ctx) == ""


# ---------------------------------------------------------------------------
# Fitness dashboard
# ---------------------------------------------------------------------------


class TestFitnessDashboard:
    def test_generates_table(self) -> None:
        ctx = _make_context(
            l9_nodes=[
                _make_fitness("No cycles", "pass", value="0"),
                _make_fitness("Max CC", "fail", value="3", threshold="< 15"),
            ],
        )
        result = generate_fitness_dashboard(ctx)
        assert "| Status |" in result
        assert "No cycles" in result
        assert "Max CC" in result
        assert "**1/2 passing**" in result

    def test_failures_first(self) -> None:
        ctx = _make_context(
            l9_nodes=[
                _make_fitness("A", "pass"),
                _make_fitness("B", "fail"),
            ],
        )
        result = generate_fitness_dashboard(ctx)
        lines = result.splitlines()
        data_lines = [ln for ln in lines if ln.startswith("| ") and "Status" not in ln and "---" not in ln]
        assert "fail" in data_lines[0]

    def test_no_l9_returns_empty(self) -> None:
        ctx = _make_context()
        assert generate_fitness_dashboard(ctx) == ""


# ---------------------------------------------------------------------------
# Full plugin
# ---------------------------------------------------------------------------


class TestDiagramPlugin:
    def test_produces_result(self) -> None:
        ctx = _make_context(
            l2_edges=[
                EdgeData(
                    source_fqn="proj::pkg/api",
                    target_fqn="proj::pkg/domain",
                    edge_type="DEPENDS_ON",
                ),
            ],
            l4_nodes=[_make_arch_group("domain", 0)],
            l4_edges=[],
        )
        result = DiagramPlugin().generate_diagrams(context=ctx)
        assert result.layer == "L10_diagrams"
        assert result.metadata["diagram_count"] >= 1
        assert "dependency_graph" in result.metadata["diagram_types"]

    def test_all_diagrams_when_data_available(self) -> None:
        ctx = _make_context(
            l2_edges=[
                EdgeData(
                    source_fqn="proj::pkg/api",
                    target_fqn="proj::pkg/domain",
                    edge_type="DEPENDS_ON",
                ),
            ],
            l3_nodes=[
                NodeData(
                    fqn="proj::class/User",
                    label="Class",
                    properties={"name": "User"},
                ),
            ],
            l4_nodes=[_make_arch_group("domain", 0)],
            l4_edges=[],
            l9_nodes=[_make_fitness("Test", "pass")],
        )
        result = DiagramPlugin().generate_diagrams(context=ctx)
        assert result.metadata["diagram_count"] == 4

    def test_no_data_empty_diagrams(self) -> None:
        ctx = _make_context()
        result = DiagramPlugin().generate_diagrams(context=ctx)
        assert result.metadata["diagram_count"] == 0

    def test_no_nodes_created(self) -> None:
        ctx = _make_context(
            l2_edges=[
                EdgeData(
                    source_fqn="proj::pkg/a",
                    target_fqn="proj::pkg/b",
                    edge_type="DEPENDS_ON",
                ),
            ],
        )
        result = DiagramPlugin().generate_diagrams(context=ctx)
        assert len(result.nodes) == 0
        assert len(result.edges) == 0
