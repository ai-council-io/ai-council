"""Unit tests for L7 DDD Analysis plugin."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l7_ddd.common import (
    DDDAnalysisPlugin,
    classify_domain_class,
    detect_aggregates,
    detect_bounded_contexts,
    detect_context_maps,
    is_in_domain_layer,
    is_port_name,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_class(
    name: str,
    *,
    fqn: str | None = None,
    is_abstract: bool = False,
    is_interface: bool = False,
) -> NodeData:
    return NodeData(
        fqn=fqn or f"proj::python_class/src.proj.domain.{name}",
        label="Class",
        properties={
            "name": name,
            "is_abstract": is_abstract,
            "is_interface": is_interface,
            "methods_count": 3,
            "loc": 20,
        },
    )


def _make_l3(
    classes: list[NodeData] | None = None,
    edges: list[EdgeData] | None = None,
) -> AnalysisResult:
    return AnalysisResult(
        layer="L3_metrics",
        language=Language.PYTHON,
        nodes=classes or [],
        edges=edges or [],
    )


def _make_l4(
    groups: list[tuple[str, int]] | None = None,
) -> AnalysisResult:
    groups = groups or [("domain", 0), ("application", 1)]
    nodes = [
        NodeData(
            fqn=f"proj::arch_group/{name}",
            label="ArchGroup",
            properties={"name": name, "layer_level": level},
        )
        for name, level in groups
    ]
    return AnalysisResult(
        layer="L4_architecture",
        language=Language.PYTHON,
        nodes=nodes,
    )


def _make_context(
    *,
    l1_nodes: list[NodeData] | None = None,
    l2_edges: list[EdgeData] | None = None,
    l3_classes: list[NodeData] | None = None,
    l3_edges: list[EdgeData] | None = None,
    l4_groups: list[tuple[str, int]] | None = None,
) -> AnalysisContext:
    previous: dict[str, AnalysisResult] = {}
    if l1_nodes is not None:
        previous["L1_structure"] = AnalysisResult(
            layer="L1_structure",
            language=Language.PYTHON,
            nodes=l1_nodes,
        )
    if l2_edges is not None:
        previous["L2_dependencies"] = AnalysisResult(
            layer="L2_dependencies",
            language=Language.PYTHON,
            edges=l2_edges,
        )
    previous["L3_metrics"] = _make_l3(l3_classes, l3_edges)
    previous["L4_architecture"] = _make_l4(l4_groups)
    return AnalysisContext(
        project_id="proj",
        project_path=Path("/tmp/fake"),
        language=Language.PYTHON,
        previous_results=previous,
    )


# ---------------------------------------------------------------------------
# Domain layer helpers
# ---------------------------------------------------------------------------


class TestDomainLayerHelpers:
    def test_is_in_domain_layer_python(self) -> None:
        assert is_in_domain_layer(
            "proj::python_class/src.bookshop.domain.models.User", {"domain"},
        )

    def test_is_in_domain_layer_php(self) -> None:
        assert is_in_domain_layer(
            "proj::php_class/Bookshop.Domain.Model.User", {"domain"},
        )

    def test_is_in_domain_layer_ts(self) -> None:
        assert is_in_domain_layer(
            "proj::ts_class/domain.model.user.User", {"domain"},
        )

    def test_not_in_domain_layer(self) -> None:
        assert not is_in_domain_layer(
            "proj::python_class/src.bookshop.api.routes.Foo", {"domain"},
        )

    def test_multiple_domain_names(self) -> None:
        assert is_in_domain_layer(
            "proj::class/core.models.User", {"domain", "core"},
        )

    def test_is_port_name(self) -> None:
        assert is_port_name("UserRepository")
        assert is_port_name("OrderRepositoryInterface")
        assert is_port_name("PaymentGateway")
        assert is_port_name("BookStoreAdapter")

    def test_not_port_name(self) -> None:
        assert not is_port_name("User")
        assert not is_port_name("Order")
        assert not is_port_name("OrderCreatedEvent")


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


class TestClassification:
    def test_entity_default(self) -> None:
        cls = _make_class("User")
        assert classify_domain_class(cls, _make_l3()) == "entity"

    def test_entity_ts_interface(self) -> None:
        """TS domain model interfaces are entities, not ports."""
        cls = _make_class("User", is_interface=True)
        assert classify_domain_class(cls, _make_l3()) == "entity"

    def test_domain_event_by_name(self) -> None:
        cls = _make_class("OrderCreatedEvent")
        assert classify_domain_class(cls, _make_l3()) == "domain_event"

    def test_domain_event_suffix(self) -> None:
        cls = _make_class("UserRegisteredDomainEvent")
        assert classify_domain_class(cls, _make_l3()) == "domain_event"

    def test_domain_event_by_inheritance(self) -> None:
        cls = _make_class("OrderPlaced", fqn="proj::class/OrderPlaced")
        l3 = _make_l3(edges=[
            EdgeData(
                source_fqn="proj::class/OrderPlaced",
                target_fqn="proj::class/base.DomainEvent",
                edge_type="INHERITS",
            ),
        ])
        assert classify_domain_class(cls, l3) == "domain_event"

    def test_domain_event_by_inheritance_from_a_global_php_class(self) -> None:
        # A PHP global-namespace class is named by its file: `BaseEvent@<hash>` (node identity).
        cls = _make_class("OrderPlaced", fqn="proj::php_class/OrderPlaced@0a1b2c3d")
        l3 = _make_l3(edges=[
            EdgeData(
                source_fqn="proj::php_class/OrderPlaced@0a1b2c3d",
                target_fqn="proj::php_class/BaseEvent@1a2b3c4d",
                edge_type="INHERITS",
            ),
        ])
        assert classify_domain_class(cls, l3) == "domain_event"

    def test_port_abstract_repository(self) -> None:
        cls = _make_class("UserRepository", is_abstract=True)
        assert classify_domain_class(cls, _make_l3()) == "port"

    def test_port_interface_repository(self) -> None:
        cls = _make_class("BookRepositoryInterface", is_interface=True)
        assert classify_domain_class(cls, _make_l3()) == "port"

    def test_port_gateway(self) -> None:
        cls = _make_class("PaymentGateway", is_abstract=True)
        assert classify_domain_class(cls, _make_l3()) == "port"

    def test_value_object_by_name(self) -> None:
        cls = _make_class("Money")
        assert classify_domain_class(cls, _make_l3()) == "value_object"

    def test_value_object_by_suffix(self) -> None:
        cls = _make_class("PriceValue")
        assert classify_domain_class(cls, _make_l3()) == "value_object"

    def test_value_object_address(self) -> None:
        cls = _make_class("Address")
        assert classify_domain_class(cls, _make_l3()) == "value_object"

    def test_domain_service(self) -> None:
        cls = _make_class("PricingService")
        assert classify_domain_class(cls, _make_l3()) == "domain_service"

    def test_domain_service_explicit(self) -> None:
        cls = _make_class("OrderDomainService")
        assert classify_domain_class(cls, _make_l3()) == "domain_service"

    def test_event_priority_over_interface(self) -> None:
        """Event naming takes priority over abstract classification."""
        cls = _make_class("SomeEvent", is_abstract=True)
        assert classify_domain_class(cls, _make_l3()) == "domain_event"


# ---------------------------------------------------------------------------
# Bounded context detection
# ---------------------------------------------------------------------------


class TestBoundedContexts:
    def test_single_context_fallback(self) -> None:
        ctx = _make_context(l1_nodes=[], l3_classes=[])
        bcs = detect_bounded_contexts(ctx, {"domain"})
        assert len(bcs) == 1
        assert bcs[0]["name"] == "proj"
        assert bcs[0]["detected_by"] == "naming"

    def test_single_context_structural_fqns(self) -> None:
        ctx = _make_context(l1_nodes=[], l3_classes=[])
        bcs = detect_bounded_contexts(ctx, {"domain"})
        assert bcs[0]["structural_fqns"] == ["proj::arch_group/domain"]

    def test_sub_domains_detected(self) -> None:
        """Sub-packages under domain that aren't structural → separate BCs."""
        ctx = _make_context(
            l1_nodes=[
                NodeData(
                    fqn="proj::python_package/src.app.domain.orders",
                    label="PythonPackage",
                    properties={"name": "src.app.domain.orders"},
                ),
                NodeData(
                    fqn="proj::python_package/src.app.domain.users",
                    label="PythonPackage",
                    properties={"name": "src.app.domain.users"},
                ),
            ],
            l3_classes=[],
        )
        bcs = detect_bounded_contexts(ctx, {"domain"})
        assert len(bcs) == 2
        names = {bc["name"] for bc in bcs}
        assert names == {"orders", "users"}

    def test_structural_sub_packages_skipped(self) -> None:
        """model, port, service under domain are structural, not sub-domains."""
        ctx = _make_context(
            l1_nodes=[
                NodeData(
                    fqn="proj::python_package/src.app.domain.models",
                    label="PythonPackage",
                    properties={"name": "src.app.domain.models"},
                ),
                NodeData(
                    fqn="proj::python_package/src.app.domain.ports",
                    label="PythonPackage",
                    properties={"name": "src.app.domain.ports"},
                ),
            ],
            l3_classes=[],
        )
        bcs = detect_bounded_contexts(ctx, {"domain"})
        # Structural names skipped → falls through to single context
        assert len(bcs) == 1
        assert bcs[0]["name"] == "proj"


# ---------------------------------------------------------------------------
# Aggregate detection
# ---------------------------------------------------------------------------


class TestAggregates:
    def test_each_entity_is_aggregate_root(self) -> None:
        """Without USES_TYPE, each entity is its own aggregate."""
        entities = [_make_class("User"), _make_class("Order"), _make_class("Book")]
        ctx = _make_context(l3_classes=entities)
        aggs = detect_aggregates(entities, [], ctx)
        assert len(aggs) == 3
        names = {a["name"] for a in aggs}
        assert names == {"User", "Order", "Book"}

    def test_entity_absorbed_when_exclusively_referenced(self) -> None:
        """If entity B is exclusively referenced by entity A → B in A's aggregate."""
        order = _make_class("Order", fqn="proj::class/Order")
        line = _make_class("OrderLine", fqn="proj::class/OrderLine")
        user = _make_class("User", fqn="proj::class/User")
        entities = [order, line, user]
        ctx = _make_context(
            l3_classes=entities,
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Order",
                    target_fqn="proj::class/OrderLine",
                    edge_type="USES_TYPE",
                ),
            ],
        )
        aggs = detect_aggregates(entities, [], ctx)
        assert len(aggs) == 2  # Order (with OrderLine) + User
        order_agg = next(a for a in aggs if a["name"] == "Order")
        assert len(order_agg["entities"]) == 1
        assert order_agg["entities"][0].properties["name"] == "OrderLine"

    def test_entity_not_absorbed_when_multi_referenced(self) -> None:
        """If entity B is referenced by multiple entities → stays separate."""
        order = _make_class("Order", fqn="proj::class/Order")
        user = _make_class("User", fqn="proj::class/User")
        entities = [order, user]
        ctx = _make_context(
            l3_classes=entities,
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Order",
                    target_fqn="proj::class/User",
                    edge_type="USES_TYPE",
                ),
                EdgeData(
                    source_fqn="proj::class/SomeService",
                    target_fqn="proj::class/User",
                    edge_type="USES_TYPE",
                ),
            ],
        )
        aggs = detect_aggregates(entities, [], ctx)
        assert len(aggs) == 2  # Each stays separate

    def test_empty_entities(self) -> None:
        ctx = _make_context(l3_classes=[])
        assert detect_aggregates([], [], ctx) == []


# ---------------------------------------------------------------------------
# Context map detection
# ---------------------------------------------------------------------------


class TestContextMaps:
    def test_no_maps_single_context(self) -> None:
        bcs = [{"name": "proj", "fqn": "proj::bc/proj", "structural_fqns": []}]
        ctx = _make_context(l2_edges=[], l3_classes=[])
        assert detect_context_maps(bcs, ctx) == []

    def test_customer_supplier(self) -> None:
        bcs = [
            {"name": "orders", "fqn": "proj::bc/orders", "structural_fqns": ["orders"]},
            {"name": "users", "fqn": "proj::bc/users", "structural_fqns": ["users"]},
        ]
        ctx = _make_context(
            l2_edges=[
                EdgeData(
                    source_fqn="orders::pkg/api",
                    target_fqn="users::pkg/models",
                    edge_type="DEPENDS_ON",
                ),
            ],
            l3_classes=[],
        )
        maps = detect_context_maps(bcs, ctx)
        assert len(maps) == 1
        assert maps[0]["type"] == "customer_supplier"
        assert maps[0]["source"]["name"] == "orders"
        assert maps[0]["target"]["name"] == "users"

    def test_shared_kernel(self) -> None:
        bcs = [
            {"name": "a", "fqn": "proj::bc/a", "structural_fqns": ["a"]},
            {"name": "b", "fqn": "proj::bc/b", "structural_fqns": ["b"]},
        ]
        ctx = _make_context(
            l2_edges=[
                EdgeData(source_fqn="a::x", target_fqn="b::y", edge_type="DEPENDS_ON"),
                EdgeData(source_fqn="b::x", target_fqn="a::y", edge_type="DEPENDS_ON"),
            ],
            l3_classes=[],
        )
        maps = detect_context_maps(bcs, ctx)
        assert len(maps) == 1
        assert maps[0]["type"] == "shared_kernel"

    def test_no_deps_no_maps(self) -> None:
        bcs = [
            {"name": "a", "fqn": "proj::bc/a", "structural_fqns": ["a"]},
            {"name": "b", "fqn": "proj::bc/b", "structural_fqns": ["b"]},
        ]
        ctx = _make_context(l2_edges=[], l3_classes=[])
        assert detect_context_maps(bcs, ctx) == []


# ---------------------------------------------------------------------------
# Full plugin
# ---------------------------------------------------------------------------


class TestDDDPlugin:
    def test_produces_result(self) -> None:
        ctx = _make_context(
            l1_nodes=[],
            l3_classes=[
                _make_class("User"),
                _make_class("Book"),
                _make_class("UserRepository", is_abstract=True),
            ],
        )
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        assert result.layer == "L7_ddd"
        assert result.metadata["entity_count"] == 2
        assert result.metadata["port_count"] == 1

    def test_aggregates_created(self) -> None:
        ctx = _make_context(
            l1_nodes=[],
            l3_classes=[
                _make_class("User"),
                _make_class("Order"),
            ],
        )
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        assert result.metadata["aggregate_count"] == 2
        agg_nodes = [n for n in result.nodes if n.label == "Aggregate"]
        assert len(agg_nodes) == 2

    def test_bounded_context_created(self) -> None:
        ctx = _make_context(l1_nodes=[], l3_classes=[_make_class("User")])
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        assert result.metadata["bounded_context_count"] == 1
        bc_nodes = [n for n in result.nodes if n.label == "BoundedContext"]
        assert len(bc_nodes) == 1

    def test_has_root_edges(self) -> None:
        ctx = _make_context(l1_nodes=[], l3_classes=[_make_class("User")])
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        has_root = [e for e in result.edges if e.edge_type == "HAS_ROOT"]
        assert len(has_root) == 1

    def test_belongs_to_edges(self) -> None:
        ctx = _make_context(l1_nodes=[], l3_classes=[_make_class("User")])
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        belongs_to = [e for e in result.edges if e.edge_type == "BELONGS_TO"]
        assert len(belongs_to) == 1

    def test_domain_event_nodes(self) -> None:
        ctx = _make_context(
            l1_nodes=[],
            l3_classes=[
                _make_class("OrderCreatedEvent"),
                _make_class("User"),
            ],
        )
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        assert result.metadata["domain_event_count"] == 1
        event_nodes = [n for n in result.nodes if n.label == "DomainEvent"]
        assert len(event_nodes) == 1
        assert event_nodes[0].properties["name"] == "OrderCreatedEvent"

    def test_classification_metadata(self) -> None:
        ctx = _make_context(
            l1_nodes=[],
            l3_classes=[
                _make_class("User"),
                _make_class("Money"),
                _make_class("OrderCreatedEvent"),
                _make_class("UserRepository", is_abstract=True),
            ],
        )
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        cl = result.metadata["classification"]
        assert cl["entities"] == ["User"]
        assert cl["value_objects"] == ["Money"]
        assert cl["domain_events"] == ["OrderCreatedEvent"]
        assert cl["ports"] == ["UserRepository"]

    def test_no_l3_returns_empty(self) -> None:
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp/fake"),
            language=Language.PYTHON,
            previous_results={
                "L4_architecture": _make_l4(),
            },
        )
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        assert result.metadata["aggregate_count"] == 0

    def test_no_l4_returns_empty(self) -> None:
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp/fake"),
            language=Language.PYTHON,
            previous_results={
                "L3_metrics": _make_l3(),
            },
        )
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        assert result.metadata["aggregate_count"] == 0

    def test_value_objects_not_aggregates(self) -> None:
        ctx = _make_context(
            l1_nodes=[],
            l3_classes=[
                _make_class("User"),
                _make_class("Money"),
            ],
        )
        result = DDDAnalysisPlugin().analyze_ddd(context=ctx)
        assert result.metadata["aggregate_count"] == 1  # Only User, not Money
        assert result.metadata["value_object_count"] == 1
