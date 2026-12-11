"""Unit tests for L8 Anti-patterns & Smells Detection plugin."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AffectedScope,
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l8_smells.common import (
    SmellDetectionPlugin,
    _add_smell,
    _build_config,
    _compute_inheritance_depths,
    _find_cycles,
    _name_from_fqn,
)


def test_add_smell_tags_native_source() -> None:
    # Native smells are findings from the "ai-council" source (ADR-040); the
    # :Finding marker is applied at write time via graph_labels.
    nodes: list[NodeData] = []
    edges: list[EdgeData] = []
    _add_smell("proj", "god_class", "X", "code", "high", "desc",
               nodes, edges, target_fqn="proj.X")
    assert nodes[0].label == "ArchSmell"
    assert nodes[0].properties["source"] == "ai-council"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_context(
    *,
    l2_nodes: list[NodeData] | None = None,
    l2_edges: list[EdgeData] | None = None,
    l3_nodes: list[NodeData] | None = None,
    l3_edges: list[EdgeData] | None = None,
    l4_edges: list[EdgeData] | None = None,
    config: dict | None = None,
) -> AnalysisContext:
    """Build a context with L2+L3+L4 results."""
    previous: dict[str, AnalysisResult] = {}

    previous["L2_dependencies"] = AnalysisResult(
        layer="L2_dependencies",
        language=Language.PYTHON,
        nodes=l2_nodes or [],
        edges=l2_edges or [],
    )
    if l3_nodes is not None or l3_edges is not None:
        previous["L3_metrics"] = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            nodes=l3_nodes or [],
            edges=l3_edges or [],
        )
    if l4_edges is not None:
        previous["L4_architecture"] = AnalysisResult(
            layer="L4_architecture",
            language=Language.PYTHON,
            edges=l4_edges,
        )

    return AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp"),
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
        assert cfg["l8_god_class_loc"] == 500
        assert cfg["l8_long_method_cc"] == 15
        assert cfg["l8_too_many_params"] == 5

    def test_override(self) -> None:
        cfg = _build_config({"l8_god_class_loc": 200, "l8_too_many_params": 3})
        assert cfg["l8_god_class_loc"] == 200
        assert cfg["l8_too_many_params"] == 3

    def test_ignores_unknown_keys(self) -> None:
        cfg = _build_config({"unknown_key": 42})
        assert "unknown_key" not in cfg


# ---------------------------------------------------------------------------
# Cycle detection
# ---------------------------------------------------------------------------


class TestFindCycles:
    def test_simple_cycle(self) -> None:
        adj = {"A": {"B"}, "B": {"A"}}
        cycles = _find_cycles(adj)
        assert len(cycles) >= 1
        # At least one cycle contains both A and B
        assert any(set(c) == {"A", "B"} for c in cycles)

    def test_no_cycle(self) -> None:
        adj = {"A": {"B"}, "B": {"C"}, "C": set()}
        cycles = _find_cycles(adj)
        assert len(cycles) == 0

    def test_triangle_cycle(self) -> None:
        adj = {"A": {"B"}, "B": {"C"}, "C": {"A"}}
        cycles = _find_cycles(adj)
        assert len(cycles) >= 1
        assert any(len(c) == 3 for c in cycles)

    def test_self_loop(self) -> None:
        adj = {"A": {"A"}}
        cycles = _find_cycles(adj)
        assert len(cycles) >= 1

    def test_disconnected_no_cycle(self) -> None:
        adj = {"A": set(), "B": set()}
        cycles = _find_cycles(adj)
        assert len(cycles) == 0


# ---------------------------------------------------------------------------
# Inheritance depth
# ---------------------------------------------------------------------------


class TestComputeInheritanceDepths:
    def test_no_inheritance(self) -> None:
        l3 = AnalysisResult(layer="L3_metrics", language=Language.PYTHON)
        depths = _compute_inheritance_depths(l3)
        assert depths == {}

    def test_single_level(self) -> None:
        l3 = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            edges=[EdgeData(source_fqn="Child", target_fqn="Parent", edge_type="INHERITS")],
        )
        depths = _compute_inheritance_depths(l3)
        assert depths["Child"] == 1

    def test_chain(self) -> None:
        l3 = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            edges=[
                EdgeData(source_fqn="C", target_fqn="B", edge_type="INHERITS"),
                EdgeData(source_fqn="B", target_fqn="A", edge_type="INHERITS"),
            ],
        )
        depths = _compute_inheritance_depths(l3)
        assert depths["B"] == 1
        assert depths["C"] == 2

    def test_diamond(self) -> None:
        l3 = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            edges=[
                EdgeData(source_fqn="D", target_fqn="B", edge_type="INHERITS"),
                EdgeData(source_fqn="D", target_fqn="C", edge_type="INHERITS"),
                EdgeData(source_fqn="B", target_fqn="A", edge_type="INHERITS"),
                EdgeData(source_fqn="C", target_fqn="A", edge_type="INHERITS"),
            ],
        )
        depths = _compute_inheritance_depths(l3)
        assert depths["D"] == 2
        assert depths["B"] == 1
        assert depths["C"] == 1


# ---------------------------------------------------------------------------
# Name from FQN
# ---------------------------------------------------------------------------


class TestNameFromFqn:
    def test_dotted_path(self) -> None:
        assert _name_from_fqn("proj::python_package/src.bookshop.domain") == "domain"

    def test_slash_path(self) -> None:
        assert _name_from_fqn("proj::directory/src/domain") == "domain"

    def test_simple(self) -> None:
        assert _name_from_fqn("just.a.name") == "name"

    def test_an_entity_named_beside_others_reads_by_its_name(self) -> None:
        assert _name_from_fqn("p::java_function/app.Owner.getPet@6a453e6b") == "getPet"
        assert _name_from_fqn("p::php_class/Popup_Picker@1a2b3c4d") == "Popup_Picker"


# ---------------------------------------------------------------------------
# Architecture smells
# ---------------------------------------------------------------------------


class TestCyclicDependencySmell:
    def test_detects_cycle(self) -> None:
        ctx = _make_context(l2_edges=[
            EdgeData(source_fqn="pkg/A", target_fqn="pkg/B", edge_type="DEPENDS_ON"),
            EdgeData(source_fqn="pkg/B", target_fqn="pkg/A", edge_type="DEPENDS_ON"),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        cycle_smells = [n for n in result.nodes if n.properties["smell_type"] == "cyclic_dependency"]
        assert len(cycle_smells) >= 1
        assert cycle_smells[0].properties["category"] == "architecture"
        assert cycle_smells[0].properties["severity"] == "high"

    def test_no_cycle_no_smell(self) -> None:
        ctx = _make_context(l2_edges=[
            EdgeData(source_fqn="pkg/A", target_fqn="pkg/B", edge_type="DEPENDS_ON"),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        cycle_smells = [n for n in result.nodes if n.properties["smell_type"] == "cyclic_dependency"]
        assert len(cycle_smells) == 0


class TestGodComponentSmell:
    def test_detects_god_component(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/core", label="PythonPackage", properties={
                    "afferent_coupling": 6, "efferent_coupling": 0, "instability": 0.0,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        god = [n for n in result.nodes if n.properties["smell_type"] == "god_component"]
        assert len(god) == 1
        assert god[0].properties["afferent_coupling"] == 6

    def test_below_threshold_no_smell(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/core", label="PythonPackage", properties={
                    "afferent_coupling": 3, "efferent_coupling": 0, "instability": 0.0,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        god = [n for n in result.nodes if n.properties["smell_type"] == "god_component"]
        assert len(god) == 0

    def test_custom_threshold(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/core", label="PythonPackage", properties={
                    "afferent_coupling": 3, "efferent_coupling": 0, "instability": 0.0,
                }),
            ],
            config={"l8_god_component_ca": 2},
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        god = [n for n in result.nodes if n.properties["smell_type"] == "god_component"]
        assert len(god) == 1


class TestHubLikeDependency:
    def test_detects_hub(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/hub", label="PythonPackage", properties={
                    "afferent_coupling": 4, "efferent_coupling": 3, "instability": 0.429,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        hubs = [n for n in result.nodes if n.properties["smell_type"] == "hub_like_dependency"]
        assert len(hubs) == 1

    def test_no_hub_if_ca_low(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/x", label="PythonPackage", properties={
                    "afferent_coupling": 1, "efferent_coupling": 5, "instability": 0.833,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        hubs = [n for n in result.nodes if n.properties["smell_type"] == "hub_like_dependency"]
        assert len(hubs) == 0


class TestDenseStructure:
    def test_detects_dense(self) -> None:
        # 3 nodes, 5 edges → density = 5/6 = 0.833 > 0.5
        ctx = _make_context(l2_edges=[
            EdgeData(source_fqn="A", target_fqn="B", edge_type="DEPENDS_ON"),
            EdgeData(source_fqn="A", target_fqn="C", edge_type="DEPENDS_ON"),
            EdgeData(source_fqn="B", target_fqn="A", edge_type="DEPENDS_ON"),
            EdgeData(source_fqn="B", target_fqn="C", edge_type="DEPENDS_ON"),
            EdgeData(source_fqn="C", target_fqn="A", edge_type="DEPENDS_ON"),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        dense = [n for n in result.nodes if n.properties["smell_type"] == "dense_structure"]
        assert len(dense) == 1
        assert dense[0].properties["density"] > 0.5

    def test_sparse_no_smell(self) -> None:
        # 4 nodes, 2 edges → density = 2/12 = 0.167
        ctx = _make_context(l2_edges=[
            EdgeData(source_fqn="A", target_fqn="B", edge_type="DEPENDS_ON"),
            EdgeData(source_fqn="C", target_fqn="D", edge_type="DEPENDS_ON"),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        dense = [n for n in result.nodes if n.properties["smell_type"] == "dense_structure"]
        assert len(dense) == 0


class TestUnstableInterface:
    def test_detects_unstable(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/shared", label="PythonPackage", properties={
                    "afferent_coupling": 4, "efferent_coupling": 3, "instability": 0.6,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        unstable = [n for n in result.nodes if n.properties["smell_type"] == "unstable_interface"]
        assert len(unstable) == 1

    def test_stable_no_smell(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/domain", label="PythonPackage", properties={
                    "afferent_coupling": 5, "efferent_coupling": 0, "instability": 0.0,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        unstable = [n for n in result.nodes if n.properties["smell_type"] == "unstable_interface"]
        assert len(unstable) == 0


# ---------------------------------------------------------------------------
# Layer violations (from L4)
# ---------------------------------------------------------------------------


class TestLayerViolation:
    def test_detects_from_l4(self) -> None:
        ctx = _make_context(
            l4_edges=[
                EdgeData(
                    source_fqn="proj::pkg/app",
                    target_fqn="proj::pkg/infra",
                    edge_type="VIOLATES_DEPENDENCY",
                    properties={
                        "source_name": "application",
                        "target_name": "infrastructure",
                        "source_layer": 1,
                        "target_layer": 2,
                    },
                ),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        violations = [n for n in result.nodes if n.properties["smell_type"] == "layer_violation"]
        assert len(violations) == 1
        assert violations[0].properties["severity"] == "high"

    def test_no_l4_no_layer_smells(self) -> None:
        ctx = _make_context()
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        violations = [n for n in result.nodes if n.properties["smell_type"] == "layer_violation"]
        assert len(violations) == 0


# ---------------------------------------------------------------------------
# Code smells: god_class
# ---------------------------------------------------------------------------


class TestGodClassSmell:
    def test_detects_by_loc(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/BigClass", label="Class", properties={
                "name": "BigClass", "loc": 600, "methods_count": 10,
                "is_interface": False, "is_enum": False, "is_abstract": False,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        gods = [n for n in result.nodes if n.properties["smell_type"] == "god_class"]
        assert len(gods) == 1

    def test_detects_by_methods(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/ManyMethods", label="Class", properties={
                "name": "ManyMethods", "loc": 100, "methods_count": 25,
                "is_interface": False, "is_enum": False, "is_abstract": False,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        gods = [n for n in result.nodes if n.properties["smell_type"] == "god_class"]
        assert len(gods) == 1

    def test_small_class_no_smell(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/SmallClass", label="Class", properties={
                "name": "SmallClass", "loc": 50, "methods_count": 5,
                "is_interface": False, "is_enum": False, "is_abstract": False,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        gods = [n for n in result.nodes if n.properties["smell_type"] == "god_class"]
        assert len(gods) == 0


# ---------------------------------------------------------------------------
# Code smells: long_method
# ---------------------------------------------------------------------------


class TestLongMethodSmell:
    def test_detects_by_loc(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::func/longFunc", label="Function", properties={
                "name": "longFunc", "loc": 50, "cyclomatic_complexity": 5, "params_count": 2,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        longs = [n for n in result.nodes if n.properties["smell_type"] == "long_method"]
        assert len(longs) == 1

    def test_detects_by_complexity(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::func/complexFunc", label="Function", properties={
                "name": "complexFunc", "loc": 10, "cyclomatic_complexity": 20, "params_count": 1,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        longs = [n for n in result.nodes if n.properties["smell_type"] == "long_method"]
        assert len(longs) == 1

    def test_short_simple_no_smell(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::func/simpleFunc", label="Function", properties={
                "name": "simpleFunc", "loc": 5, "cyclomatic_complexity": 2, "params_count": 1,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        longs = [n for n in result.nodes if n.properties["smell_type"] == "long_method"]
        assert len(longs) == 0


# ---------------------------------------------------------------------------
# Code smells: too_many_parameters
# ---------------------------------------------------------------------------


class TestTooManyParametersSmell:
    def test_detects(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::func/f", label="Function", properties={
                "name": "f", "loc": 5, "cyclomatic_complexity": 1, "params_count": 8,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "too_many_parameters"]
        assert len(smells) == 1

    def test_within_limit_no_smell(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::func/f", label="Function", properties={
                "name": "f", "loc": 5, "cyclomatic_complexity": 1, "params_count": 3,
            }),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "too_many_parameters"]
        assert len(smells) == 0


# ---------------------------------------------------------------------------
# Code smells: data_class
# ---------------------------------------------------------------------------


def _data_class_props(
    *,
    name: str = "Cfg",
    public_attributes_count: int = 0,
    decorators: str = "[]",
    base_names: str = "[]",
    is_interface: bool = False,
    is_enum: bool = False,
    is_abstract: bool = False,
    methods_count: int = 0,
) -> dict[str, object]:
    """Build Class node properties for data_class smell tests."""
    return {
        "name": name, "loc": 20, "methods_count": methods_count,
        "is_interface": is_interface, "is_enum": is_enum, "is_abstract": is_abstract,
        "decorators": decorators, "base_names": base_names,
        "public_attributes_count": public_attributes_count,
    }


def _method_node(
    cls_fqn: str, name: str, *,
    is_accessor: bool = False,
    is_private: bool = False,
    cyclomatic_complexity: int = 1,
) -> tuple[NodeData, EdgeData]:
    """Create a method node and its HAS_METHOD edge."""
    fqn = f"{cls_fqn}.{name}"
    node = NodeData(fqn=fqn, label="Function", properties={
        "name": name, "is_accessor": is_accessor, "is_private": is_private,
        "cyclomatic_complexity": cyclomatic_complexity,
    })
    edge = EdgeData(source_fqn=cls_fqn, target_fqn=fqn, edge_type="HAS_METHOD")
    return node, edge


class TestDataClassSmell:
    """Data class detection using Lanza/Marinescu formula.

    DataClass := (WOC < 1/3) AND (
        ((NOPA + NOAM > FEW) AND (WMC < HIGH))
        OR
        ((NOPA + NOAM > MANY) AND (WMC < VERY_HIGH))
    )
    """

    def test_high_public_data_low_woc_detected(self) -> None:
        """NOPA=5, no methods → WOC=0, NOPA+NOAM=5 > FEW(3), WMC=0 < HIGH(31)."""
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Cfg", label="Class", properties=_data_class_props(
                public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 1
        assert smells[0].properties["severity"] == "low"

    def test_many_threshold_medium_severity(self) -> None:
        """NOPA+NOAM=8 > MANY(7), WMC=2 < VERY_HIGH(47) → medium severity."""
        cls_fqn = "proj::class/BigDto"
        m1, e1 = _method_node(cls_fqn, "get_x", is_accessor=True)
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn=cls_fqn, label="Class", properties=_data_class_props(
                    name="BigDto", public_attributes_count=7, methods_count=1,
                )),
                m1,
            ],
            l3_edges=[e1],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 1
        assert smells[0].properties["severity"] == "medium"

    def test_class_with_behavior_not_detected(self) -> None:
        """WOC = 1/2 (1 functional public out of 2 public members) ≥ 1/3 → not data class."""
        cls_fqn = "proj::class/Svc"
        m1, e1 = _method_node(cls_fqn, "process")
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn=cls_fqn, label="Class", properties=_data_class_props(
                    name="Svc", public_attributes_count=1, methods_count=1,
                )),
                m1,
            ],
            l3_edges=[e1],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 0

    def test_below_few_threshold_not_detected(self) -> None:
        """NOPA+NOAM=2 ≤ FEW(3) → not detected."""
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Tiny", label="Class", properties=_data_class_props(
                name="Tiny", public_attributes_count=2,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 0

    def test_high_wmc_not_detected(self) -> None:
        """NOPA+NOAM=5 > FEW but WMC=35 ≥ HIGH(31) → not detected (only condition_few)."""
        cls_fqn = "proj::class/Complex"
        m1, e1 = _method_node(cls_fqn, "__init__", cyclomatic_complexity=35)
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn=cls_fqn, label="Class", properties=_data_class_props(
                    name="Complex", public_attributes_count=5, methods_count=1,
                )),
                m1,
            ],
            l3_edges=[e1],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 0

    # --- Early exclusions ---

    def test_interface_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/IRepo", label="Class", properties=_data_class_props(
                name="IRepo", is_interface=True, public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_enum_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Status", label="Class", properties=_data_class_props(
                name="Status", is_enum=True, public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_abstract_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Base", label="Class", properties=_data_class_props(
                name="Base", is_abstract=True, public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    # --- Legitimate data container exclusions ---

    def test_dataclass_decorator_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Cfg", label="Class", properties=_data_class_props(
                decorators='["dataclass"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_pydantic_basemodel_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Cfg", label="Class", properties=_data_class_props(
                base_names='["BaseModel"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_pydantic_basesettings_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Cfg", label="Class", properties=_data_class_props(
                base_names='["BaseSettings"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_typeddict_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/P", label="Class", properties=_data_class_props(
                base_names='["TypedDict"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_namedtuple_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/P", label="Class", properties=_data_class_props(
                base_names='["NamedTuple"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_protocol_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/P", label="Class", properties=_data_class_props(
                base_names='["Protocol"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_betterproto_message_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/Msg", label="Class", properties=_data_class_props(
                base_names='["Message"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_attrs_define_excluded(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/A", label="Class", properties=_data_class_props(
                decorators='["define"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_attr_s_excluded(self) -> None:
        """@attr.s decorator (dotted name) should be excluded."""
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/A", label="Class", properties=_data_class_props(
                decorators='["attr.s"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_attr_attrs_excluded(self) -> None:
        """@attr.attrs decorator (dotted name) should be excluded."""
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/A", label="Class", properties=_data_class_props(
                decorators='["attr.attrs"]', public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_exact_few_threshold_not_detected(self) -> None:
        """NOPA+NOAM == FEW (3) should NOT trigger (requires strictly greater)."""
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/X", label="Class", properties=_data_class_props(
                public_attributes_count=3,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert not [n for n in result.nodes if n.properties["smell_type"] == "data_class"]

    def test_malformed_json_decorators_not_crash(self) -> None:
        """Malformed JSON in decorators should not crash L8."""
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/X", label="Class", properties=_data_class_props(
                decorators="not-json", public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None

    # --- WOC and dunder methods ---

    def test_dunder_methods_excluded_from_woc(self) -> None:
        """Class with only __init__ and __repr__ → WOC=0 (dunders don't count)."""
        cls_fqn = "proj::class/Dto"
        m1, e1 = _method_node(cls_fqn, "__init__")
        m2, e2 = _method_node(cls_fqn, "__repr__")
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn=cls_fqn, label="Class", properties=_data_class_props(
                    name="Dto", public_attributes_count=5, methods_count=2,
                )),
                m1, m2,
            ],
            l3_edges=[e1, e2],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 1

    def test_accessor_methods_dont_increase_woc(self) -> None:
        """Class with accessor methods → WOC still 0, NOAM increases."""
        cls_fqn = "proj::class/Bean"
        m1, e1 = _method_node(cls_fqn, "get_x", is_accessor=True)
        m2, e2 = _method_node(cls_fqn, "set_x", is_accessor=True)
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn=cls_fqn, label="Class", properties=_data_class_props(
                    name="Bean", public_attributes_count=3, methods_count=2,
                )),
                m1, m2,
            ],
            l3_edges=[e1, e2],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 1
        assert smells[0].properties["noam"] == 2

    # --- Metrics in smell properties ---

    def test_smell_includes_metrics(self) -> None:
        ctx = _make_context(l3_nodes=[
            NodeData(fqn="proj::class/X", label="Class", properties=_data_class_props(
                name="X", public_attributes_count=5,
            )),
        ])
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smell = next(n for n in result.nodes if n.properties["smell_type"] == "data_class")
        assert smell.properties["woc"] == 0.0
        assert smell.properties["nopa"] == 5
        assert smell.properties["noam"] == 0
        assert smell.properties["wmc"] == 0

    # --- Configurable thresholds ---

    def test_custom_woc_threshold(self) -> None:
        """Raise WOC threshold so a class with some behavior still gets flagged."""
        cls_fqn = "proj::class/Svc"
        m1, e1 = _method_node(cls_fqn, "process")
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn=cls_fqn, label="Class", properties=_data_class_props(
                    name="Svc", public_attributes_count=5, methods_count=1,
                )),
                m1,
            ],
            l3_edges=[e1],
            config={"l8_data_class_woc_threshold": 0.99},
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 1

    def test_custom_few_threshold(self) -> None:
        """Raise FEW threshold so NOPA=4 is no longer enough."""
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::class/X", label="Class", properties=_data_class_props(
                    public_attributes_count=4,
                )),
            ],
            config={"l8_data_class_few": 10},
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        smells = [n for n in result.nodes if n.properties["smell_type"] == "data_class"]
        assert len(smells) == 0


# ---------------------------------------------------------------------------
# Code smells: excessive_inheritance
# ---------------------------------------------------------------------------


class TestExcessiveInheritanceSmell:
    def test_detects_deep_chain(self) -> None:
        # Chain: E → D → C → B → A (depth 4) — with threshold 3
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::class/E", label="Class", properties={
                    "name": "E", "loc": 10, "methods_count": 1,
                    "is_interface": False, "is_enum": False, "is_abstract": False,
                }),
            ],
            l3_edges=[
                EdgeData(source_fqn="proj::class/E", target_fqn="proj::class/D", edge_type="INHERITS"),
                EdgeData(source_fqn="proj::class/D", target_fqn="proj::class/C", edge_type="INHERITS"),
                EdgeData(source_fqn="proj::class/C", target_fqn="proj::class/B", edge_type="INHERITS"),
                EdgeData(source_fqn="proj::class/B", target_fqn="proj::class/A", edge_type="INHERITS"),
            ],
            config={"l8_excessive_inheritance_depth": 3},
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        deep = [n for n in result.nodes if n.properties["smell_type"] == "excessive_inheritance"]
        assert len(deep) == 1
        assert deep[0].properties["inheritance_depth"] == 4

    def test_shallow_no_smell(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::class/B", label="Class", properties={
                    "name": "B", "loc": 10, "methods_count": 1,
                    "is_interface": False, "is_enum": False, "is_abstract": False,
                }),
            ],
            l3_edges=[
                EdgeData(source_fqn="proj::class/B", target_fqn="proj::class/A", edge_type="INHERITS"),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        deep = [n for n in result.nodes if n.properties["smell_type"] == "excessive_inheritance"]
        assert len(deep) == 0


# ---------------------------------------------------------------------------
# Large file smell
# ---------------------------------------------------------------------------


class TestLargeFileSmell:
    def test_detects_large_file(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::file/big_module.py", label="File", properties={
                    "path": "big_module.py", "language": "python",
                    "name": "big_module.py", "effective_loc": 800,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        large = [n for n in result.nodes if n.properties["smell_type"] == "large_file"]
        assert len(large) == 1
        assert large[0].properties["effective_loc"] == 800
        assert large[0].properties["category"] == "code"
        assert large[0].properties["severity"] == "medium"
        assert large[0].properties["file_path"] == "big_module.py"
        # Verify DETECTED_IN edge
        edges = [e for e in result.edges if e.source_fqn == large[0].fqn]
        assert len(edges) == 1
        assert edges[0].target_fqn == "proj::file/big_module.py"
        assert edges[0].edge_type == "DETECTED_IN"

    def test_no_smell_below_threshold(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::file/small.py", label="File", properties={
                    "path": "small.py", "language": "python",
                    "name": "small.py", "effective_loc": 750,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        large = [n for n in result.nodes if n.properties["smell_type"] == "large_file"]
        assert len(large) == 0

    def test_custom_threshold(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::file/medium.ts", label="File", properties={
                    "path": "medium.ts", "language": "typescript",
                    "name": "medium.ts", "effective_loc": 400,
                }),
            ],
            config={"l8_large_file_loc": 300},
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        large = [n for n in result.nodes if n.properties["smell_type"] == "large_file"]
        assert len(large) == 1
        assert large[0].properties["effective_loc"] == 400

    def test_multiple_files_mixed(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::file/big.py", label="File", properties={
                    "path": "big.py", "language": "python",
                    "name": "big.py", "effective_loc": 900,
                }),
                NodeData(fqn="proj::file/small.py", label="File", properties={
                    "path": "small.py", "language": "python",
                    "name": "small.py", "effective_loc": 100,
                }),
                NodeData(fqn="proj::file/huge.php", label="File", properties={
                    "path": "huge.php", "language": "php",
                    "name": "huge.php", "effective_loc": 2000,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        large = [n for n in result.nodes if n.properties["smell_type"] == "large_file"]
        assert len(large) == 2
        fqns = {n.properties["file_path"] for n in large}
        assert fqns == {"big.py", "huge.php"}

    def test_falls_back_to_loc_if_no_effective_loc(self) -> None:
        """If effective_loc is not available (e.g. older L3 data), fall back to loc."""
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::file/old_style.py", label="File", properties={
                    "path": "old_style.py", "language": "python",
                    "name": "old_style.py", "loc": 900,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        large = [n for n in result.nodes if n.properties["smell_type"] == "large_file"]
        assert len(large) == 1

    def test_description_includes_filename(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::file/src/services/big.py", label="File", properties={
                    "path": "src/services/big.py", "language": "python",
                    "name": "big.py", "effective_loc": 800,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        large = [n for n in result.nodes if n.properties["smell_type"] == "large_file"]
        assert len(large) == 1
        assert "src/services/big.py" in large[0].properties["description"]
        assert "800" in large[0].properties["description"]


# ---------------------------------------------------------------------------
# Full plugin
# ---------------------------------------------------------------------------


class TestSmellDetectionPlugin:
    def test_missing_l2_returns_error(self) -> None:
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={},
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert len(result.errors) > 0

    def test_metadata_counts(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/god", label="PythonPackage", properties={
                    "afferent_coupling": 10, "efferent_coupling": 0, "instability": 0.0,
                }),
            ],
            l3_nodes=[
                NodeData(fqn="proj::class/Big", label="Class", properties={
                    "name": "Big", "loc": 600, "methods_count": 3,
                    "is_interface": False, "is_enum": False, "is_abstract": False,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert result.metadata["architecture_smell_count"] >= 1
        assert result.metadata["code_smell_count"] >= 1
        assert result.metadata["smell_count"] == (
            result.metadata["architecture_smell_count"]
            + result.metadata["code_smell_count"]
        )

    def test_detected_in_edges(self) -> None:
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/god", label="PythonPackage", properties={
                    "afferent_coupling": 10, "efferent_coupling": 0, "instability": 0.0,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        detected_in = [e for e in result.edges if e.edge_type == "DETECTED_IN"]
        assert len(detected_in) >= 1
        assert detected_in[0].target_fqn == "proj::pkg/god"

    def test_clean_project_no_smells(self) -> None:
        """A clean small project should have no smells."""
        ctx = _make_context(
            l2_nodes=[
                NodeData(fqn="proj::pkg/domain", label="PythonPackage", properties={
                    "afferent_coupling": 2, "efferent_coupling": 0, "instability": 0.0,
                }),
                NodeData(fqn="proj::pkg/api", label="PythonPackage", properties={
                    "afferent_coupling": 0, "efferent_coupling": 1, "instability": 1.0,
                }),
            ],
            l2_edges=[
                EdgeData(source_fqn="proj::pkg/api", target_fqn="proj::pkg/domain", edge_type="DEPENDS_ON"),
            ],
            l3_nodes=[
                NodeData(fqn="proj::class/User", label="Class", properties={
                    "name": "User", "loc": 20, "methods_count": 3,
                    "is_interface": False, "is_enum": False, "is_abstract": False,
                }),
                NodeData(fqn="proj::func/handler", label="Function", properties={
                    "name": "handler", "loc": 10, "cyclomatic_complexity": 2, "params_count": 2,
                }),
            ],
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        assert result.metadata["smell_count"] == 0


# ---------------------------------------------------------------------------
# Incremental analysis (affected_scope)
# ---------------------------------------------------------------------------


def _make_scope(
    affected_class_fqns: set[str] | None = None,
    affected_function_fqns: set[str] | None = None,
    structural_change: bool = False,
    changed_file_paths: set[str] | None = None,
) -> AffectedScope:
    return AffectedScope(
        changed_file_paths=frozenset(changed_file_paths or set()),
        changed_module_fqns=frozenset(),
        changed_package_fqns=frozenset(),
        affected_class_fqns=frozenset(affected_class_fqns or set()),
        affected_function_fqns=frozenset(affected_function_fqns or set()),
        structural_change=structural_change,
    )


class TestIncrementalScope:
    """Tests that affected_scope filters L8 to process only affected entities."""

    def test_code_smells_filtered_to_scope(self) -> None:
        """Only classes/functions in affected_scope should be checked for code smells."""
        affected_fqn = "proj::class/GodClass"
        unaffected_fqn = "proj::class/AnotherGod"

        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn=affected_fqn, label="Class", properties={
                    "name": "GodClass", "loc": 999, "methods_count": 30,
                    "is_interface": False, "is_enum": False, "is_abstract": False,
                    "file_path": "a.py",
                }),
                NodeData(fqn=unaffected_fqn, label="Class", properties={
                    "name": "AnotherGod", "loc": 999, "methods_count": 30,
                    "is_interface": False, "is_enum": False, "is_abstract": False,
                    "file_path": "b.py",
                }),
            ],
        )

        # Without scope: both detected
        result_full = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result_full is not None
        full_targets = {
            e.target_fqn for e in result_full.edges if e.edge_type == "DETECTED_IN"
        }
        assert affected_fqn in full_targets
        assert unaffected_fqn in full_targets

        # With scope: only affected
        ctx_scoped = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results=ctx.previous_results,
            affected_scope=_make_scope(affected_class_fqns={affected_fqn}),
        )
        result_inc = SmellDetectionPlugin().detect_smells(context=ctx_scoped)
        assert result_inc is not None
        inc_targets = {
            e.target_fqn for e in result_inc.edges if e.edge_type == "DETECTED_IN"
        }
        assert affected_fqn in inc_targets
        assert unaffected_fqn not in inc_targets

    def test_arch_smells_skipped_without_structural_change(self) -> None:
        """Architecture smells should be skipped when no structural change."""
        # Create a cycle in DEPENDS_ON — normally detected as arch smell
        ctx = _make_context(
            l2_edges=[
                EdgeData(source_fqn="proj::pkg/a", target_fqn="proj::pkg/b", edge_type="DEPENDS_ON"),
                EdgeData(source_fqn="proj::pkg/b", target_fqn="proj::pkg/a", edge_type="DEPENDS_ON"),
            ],
        )

        # Without scope: cycle detected
        result_full = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result_full is not None
        arch_count = result_full.metadata["architecture_smell_count"]
        assert arch_count > 0

        # With scope (no structural change): arch smells skipped
        ctx_scoped = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results=ctx.previous_results,
            affected_scope=_make_scope(structural_change=False),
        )
        result_inc = SmellDetectionPlugin().detect_smells(context=ctx_scoped)
        assert result_inc is not None
        assert result_inc.metadata["architecture_smell_count"] == 0

    def test_arch_smells_run_on_structural_change(self) -> None:
        """Architecture smells should run when structural change detected."""
        ctx = _make_context(
            l2_edges=[
                EdgeData(source_fqn="proj::pkg/a", target_fqn="proj::pkg/b", edge_type="DEPENDS_ON"),
                EdgeData(source_fqn="proj::pkg/b", target_fqn="proj::pkg/a", edge_type="DEPENDS_ON"),
            ],
        )
        ctx_scoped = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results=ctx.previous_results,
            affected_scope=_make_scope(structural_change=True),
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx_scoped)
        assert result is not None
        assert result.metadata["architecture_smell_count"] > 0

    def test_incremental_metadata_flag(self) -> None:
        """Result metadata should include incremental=True when scope is set."""
        ctx = _make_context()
        ctx_scoped = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results=ctx.previous_results,
            affected_scope=_make_scope(),
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx_scoped)
        assert result is not None
        assert result.metadata["incremental"] is True

    def test_no_scope_is_full_analysis(self) -> None:
        """affected_scope=None should produce full analysis (incremental=False)."""
        ctx = _make_context()
        result = SmellDetectionPlugin().detect_smells(context=ctx)
        assert result is not None
        # No incremental key or it's False
        assert not result.metadata.get("incremental", False)

    def test_large_file_filtered_by_changed_paths(self) -> None:
        """In incremental mode, large_file only for files in changed_file_paths."""
        ctx = _make_context(
            l3_nodes=[
                NodeData(fqn="proj::file/changed.py", label="File", properties={
                    "path": "changed.py", "effective_loc": 900,
                }),
                NodeData(fqn="proj::file/unchanged.py", label="File", properties={
                    "path": "unchanged.py", "effective_loc": 900,
                }),
            ],
        )
        ctx_scoped = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results=ctx.previous_results,
            affected_scope=_make_scope(changed_file_paths={"changed.py"}),
        )
        result = SmellDetectionPlugin().detect_smells(context=ctx_scoped)
        assert result is not None
        large = [n for n in result.nodes if n.properties["smell_type"] == "large_file"]
        assert len(large) == 1
        assert large[0].properties["file_path"] == "changed.py"
