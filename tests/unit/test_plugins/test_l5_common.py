"""Unit tests for L5 Design Pattern Detection plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import (
    AffectedScope,
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l5_patterns.common import (
    DesignPatternPlugin,
    _build_class_map,
    _build_config,
    _build_inheritance_map,
    _build_method_map,
    _count_repo_methods,
    _get_children,
    _is_repository_name,
    _name_from_fqn,
)

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _make_class(
    fqn: str,
    name: str,
    *,
    is_abstract: bool = False,
    is_interface: bool = False,
    methods_count: int = 0,
    loc: int = 20,
) -> NodeData:
    return NodeData(
        fqn=fqn,
        label="Class",
        properties={
            "name": name,
            "is_abstract": is_abstract,
            "is_interface": is_interface,
            "is_enum": False,
            "methods_count": methods_count,
            "loc": loc,
        },
    )


def _make_method(
    fqn: str,
    name: str,
    *,
    is_static: bool = False,
    params_count: int = 0,
) -> NodeData:
    return NodeData(
        fqn=fqn,
        label="Function",
        properties={
            "name": name,
            "is_method": True,
            "is_static": is_static,
            "is_async": False,
            "is_private": name.startswith("_") and not name.startswith("__"),
            "params_count": params_count,
            "loc": 5,
            "cyclomatic_complexity": 1,
        },
    )


def _make_context(
    *,
    l3_nodes: list[NodeData] | None = None,
    l3_edges: list[EdgeData] | None = None,
    config: dict | None = None,
) -> AnalysisContext:
    """Build context with L3 results for testing L5."""
    previous: dict[str, AnalysisResult] = {}
    if l3_nodes is not None or l3_edges is not None:
        previous["L3_metrics"] = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            nodes=l3_nodes or [],
            edges=l3_edges or [],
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
        assert cfg["l5_confidence_threshold"] == 0.5
        assert cfg["l5_strategy_min_implementations"] == 2

    def test_override(self) -> None:
        cfg = _build_config({"l5_confidence_threshold": 0.8})
        assert cfg["l5_confidence_threshold"] == 0.8

    def test_ignores_unknown(self) -> None:
        cfg = _build_config({"unknown_key": 42})
        assert "unknown_key" not in cfg


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_is_repository_name(self) -> None:
        assert _is_repository_name("UserRepository") is True
        assert _is_repository_name("BookRepo") is True
        assert _is_repository_name("InMemoryBookRepository") is True
        assert _is_repository_name("BookService") is False
        assert _is_repository_name("User") is False

    def test_count_repo_methods(self) -> None:
        assert _count_repo_methods(["findById", "findAll", "save", "delete"]) == 4
        assert _count_repo_methods(["get_by_id", "list_all"]) == 2
        assert _count_repo_methods(["execute", "run"]) == 0
        assert _count_repo_methods(["find_by_name", "save", "process"]) == 2

    def test_name_from_fqn(self) -> None:
        assert _name_from_fqn("proj::python_class/mod.UserRepository") == "UserRepository"
        assert _name_from_fqn("proj::class/User") == "User"
        assert _name_from_fqn("simple.Name") == "Name"
        assert _name_from_fqn("proj::php_class/Popup_Picker@1a2b3c4d") == "Popup_Picker"

    def test_build_class_map(self) -> None:
        l3 = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            nodes=[
                _make_class("proj::class/A", "A"),
                _make_method("proj::func/f", "f"),
            ],
        )
        result = _build_class_map(l3)
        assert "proj::class/A" in result
        assert "proj::func/f" not in result

    def test_build_method_map(self) -> None:
        l3 = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            nodes=[
                _make_class("proj::class/A", "A"),
                _make_method("proj::func/A.foo", "foo"),
            ],
            edges=[
                EdgeData(source_fqn="proj::class/A", target_fqn="proj::func/A.foo", edge_type="HAS_METHOD"),
            ],
        )
        result = _build_method_map(l3)
        assert len(result["proj::class/A"]) == 1
        assert result["proj::class/A"][0].properties["name"] == "foo"

    def test_build_inheritance_map(self) -> None:
        l3 = AnalysisResult(
            layer="L3_metrics",
            language=Language.PYTHON,
            edges=[
                EdgeData(source_fqn="Child", target_fqn="Parent", edge_type="INHERITS"),
            ],
        )
        result = _build_inheritance_map(l3)
        assert result["Child"] == ["Parent"]

    def test_get_children(self) -> None:
        classes = {
            "Parent": _make_class("Parent", "Parent", is_abstract=True),
            "Child1": _make_class("Child1", "Child1"),
            "Child2": _make_class("Child2", "Child2"),
            "Other": _make_class("Other", "Other"),
        }
        inheritance = {
            "Child1": ["Parent"],
            "Child2": ["Parent"],
        }
        children = _get_children("Parent", classes, inheritance)
        assert set(children) == {"Child1", "Child2"}


# ---------------------------------------------------------------------------
# Repository pattern
# ---------------------------------------------------------------------------


class TestRepositoryDetection:
    @pytest.mark.parametrize(
        ("name", "methods", "has_implementation", "expected"),
        [
            ("ActionTokenHandler", ["getId", "getTokenClass"], True, False),
            ("ClientFactory", ["getConfig", "createClient"], True, False),
            ("SessionProvider", ["findById", "savepoint"], True, False),
            ("PreferencesEditor", ["getConfig", "save"], True, False),
            ("ReportFormatter", [], False, False),
            ("RepostHandler", [], False, False),
            ("REPORT", [], False, False),
            ("UserRepository", ["findById", "save"], True, True),
            ("SQLRepository", [], False, True),
            ("user_repo", [], False, True),
            ("DataStore", ["find_by_id", "save"], True, True),
        ],
    )
    def test_requires_repository_name_or_persistence_methods(
        self, name: str, methods: list[str], has_implementation: bool, expected: bool,
    ) -> None:
        interface = f"proj::class/{name}"
        nodes = [_make_class(interface, name, is_interface=True)]
        edges = []
        for method in methods:
            method_fqn = f"proj::func/{name}.{method}"
            nodes.append(_make_method(method_fqn, method))
            edges.append(EdgeData(interface, method_fqn, "HAS_METHOD"))
        if has_implementation:
            implementation = f"{name}Impl"
            implementation_fqn = f"proj::class/{implementation}"
            nodes.append(_make_class(implementation_fqn, implementation))
            edges.append(EdgeData(implementation_fqn, interface, "IMPLEMENTS"))

        ctx = _make_context(l3_nodes=nodes, l3_edges=edges)
        result = DesignPatternPlugin().detect_design_patterns(ctx)
        assert result is not None
        repositories = [node for node in result.nodes if node.properties["type"] == "repository"]
        assert bool(repositories) is expected

    def test_detects_abstract_repository(self) -> None:
        """Abstract class with Repository name → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/BookRepository", "BookRepository", is_abstract=True, methods_count=2),
                _make_method("proj::func/BookRepository.find_by_id", "find_by_id"),
                _make_method("proj::func/BookRepository.save", "save"),
                _make_class("proj::class/InMemoryBookRepo", "InMemoryBookRepo", methods_count=2),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/BookRepository",
                    target_fqn="proj::func/BookRepository.find_by_id",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::class/BookRepository",
                    target_fqn="proj::func/BookRepository.save",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::class/InMemoryBookRepo",
                    target_fqn="proj::class/BookRepository",
                    edge_type="INHERITS",
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        repos = [n for n in result.nodes if n.properties["type"] == "repository"]
        assert len(repos) == 1
        assert repos[0].properties["confidence"] >= 0.7

    def test_detects_interface_repository(self) -> None:
        """Interface with Repository name → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserRepoInterface", "UserRepoInterface", is_interface=True),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        repos = [n for n in result.nodes if n.properties["type"] == "repository"]
        assert len(repos) == 1

    def test_no_repository_for_concrete_class(self) -> None:
        """Concrete class named Repository but not abstract → not detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserRepository", "UserRepository"),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        repos = [n for n in result.nodes if n.properties["type"] == "repository"]
        assert len(repos) == 0

    def test_abstract_with_repo_methods_no_name(self) -> None:
        """Abstract class with CRUD methods but no Repository name → detected if enough methods."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/DataStore", "DataStore", is_abstract=True, methods_count=3),
                _make_method("proj::func/DataStore.find_by_id", "find_by_id"),
                _make_method("proj::func/DataStore.save", "save"),
                _make_method("proj::func/DataStore.delete", "delete"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/DataStore",
                    target_fqn="proj::func/DataStore.find_by_id",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::class/DataStore", target_fqn="proj::func/DataStore.save", edge_type="HAS_METHOD"
                ),
                EdgeData(
                    source_fqn="proj::class/DataStore", target_fqn="proj::func/DataStore.delete", edge_type="HAS_METHOD"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        repos = [n for n in result.nodes if n.properties["type"] == "repository"]
        # Only methods, no name → confidence ≥ 0.3 (above default 0.5 threshold? No, 0.3 < 0.5)
        # Actually with 3 methods we get 0.3, below 0.5 threshold
        assert len(repos) == 0

    def test_creates_implements_pattern_edges(self) -> None:
        """Verify IMPLEMENTS_PATTERN edges with roles."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/OrderRepo", "OrderRepo", is_abstract=True),
                _make_class("proj::class/InMemoryOrderRepo", "InMemoryOrderRepo"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/InMemoryOrderRepo", target_fqn="proj::class/OrderRepo", edge_type="INHERITS"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        impl_edges = [e for e in result.edges if e.edge_type == "IMPLEMENTS_PATTERN"]
        assert len(impl_edges) == 2
        roles = {e.properties["role"] for e in impl_edges}
        assert "repository_interface" in roles
        assert "repository_impl" in roles


# ---------------------------------------------------------------------------
# Factory pattern
# ---------------------------------------------------------------------------


class TestFactoryDetection:
    def test_detects_by_naming(self) -> None:
        """Class named *Factory → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserFactory", "UserFactory", methods_count=1),
                _make_method("proj::func/UserFactory.create_user", "create_user"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/UserFactory",
                    target_fqn="proj::func/UserFactory.create_user",
                    edge_type="HAS_METHOD",
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        factories = [n for n in result.nodes if n.properties["type"] == "factory"]
        assert len(factories) == 1
        assert factories[0].properties["confidence"] >= 0.7

    def test_detects_by_methods(self) -> None:
        """Class with create_* methods → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/Builder", "Builder", methods_count=2),
                _make_method("proj::func/Builder.create_order", "create_order"),
                _make_method("proj::func/Builder.build_item", "build_item"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Builder",
                    target_fqn="proj::func/Builder.create_order",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::class/Builder", target_fqn="proj::func/Builder.build_item", edge_type="HAS_METHOD"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        factories = [n for n in result.nodes if n.properties["type"] == "factory"]
        assert len(factories) == 1

    def test_no_factory_for_plain_class(self) -> None:
        """Regular class with no factory signals → not detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserService", "UserService", methods_count=2),
                _make_method("proj::func/UserService.process", "process"),
                _make_method("proj::func/UserService.validate", "validate"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/UserService",
                    target_fqn="proj::func/UserService.process",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::class/UserService",
                    target_fqn="proj::func/UserService.validate",
                    edge_type="HAS_METHOD",
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        factories = [n for n in result.nodes if n.properties["type"] == "factory"]
        assert len(factories) == 0


# ---------------------------------------------------------------------------
# Strategy pattern
# ---------------------------------------------------------------------------


class TestStrategyDetection:
    def test_detects_strategy_with_2_impls(self) -> None:
        """Abstract class with 2+ implementations → Strategy."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/PaymentStrategy", "PaymentStrategy", is_abstract=True),
                _make_class("proj::class/CreditCard", "CreditCard"),
                _make_class("proj::class/PayPal", "PayPal"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/CreditCard", target_fqn="proj::class/PaymentStrategy", edge_type="INHERITS"
                ),
                EdgeData(
                    source_fqn="proj::class/PayPal", target_fqn="proj::class/PaymentStrategy", edge_type="INHERITS"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        strategies = [n for n in result.nodes if n.properties["type"] == "strategy"]
        assert len(strategies) == 1
        assert strategies[0].properties["confidence"] >= 0.7

    def test_no_strategy_with_1_impl(self) -> None:
        """Only 1 implementation → not Strategy."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/Sorter", "Sorter", is_abstract=True),
                _make_class("proj::class/QuickSort", "QuickSort"),
            ],
            l3_edges=[
                EdgeData(source_fqn="proj::class/QuickSort", target_fqn="proj::class/Sorter", edge_type="INHERITS"),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        strategies = [n for n in result.nodes if n.properties["type"] == "strategy"]
        assert len(strategies) == 0

    def test_repository_not_double_tagged_as_strategy(self) -> None:
        """Repository with 2+ impls should not also be tagged as Strategy."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/BookRepository", "BookRepository", is_abstract=True),
                _make_class("proj::class/InMemoryBookRepo", "InMemoryBookRepo"),
                _make_class("proj::class/SqlBookRepo", "SqlBookRepo"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/InMemoryBookRepo",
                    target_fqn="proj::class/BookRepository",
                    edge_type="INHERITS",
                ),
                EdgeData(
                    source_fqn="proj::class/SqlBookRepo", target_fqn="proj::class/BookRepository", edge_type="INHERITS"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        repos = [n for n in result.nodes if n.properties["type"] == "repository"]
        strategies = [n for n in result.nodes if n.properties["type"] == "strategy"]
        assert len(repos) == 1
        assert len(strategies) == 0

    def test_strategy_naming_boosts_confidence(self) -> None:
        """'Strategy' in name boosts confidence."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/PricingStrategy", "PricingStrategy", is_abstract=True),
                _make_class("proj::class/FlatRate", "FlatRate"),
                _make_class("proj::class/Discount", "Discount"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/FlatRate", target_fqn="proj::class/PricingStrategy", edge_type="INHERITS"
                ),
                EdgeData(
                    source_fqn="proj::class/Discount", target_fqn="proj::class/PricingStrategy", edge_type="INHERITS"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        strategies = [n for n in result.nodes if n.properties["type"] == "strategy"]
        assert len(strategies) == 1
        assert strategies[0].properties["confidence"] >= 0.9


# ---------------------------------------------------------------------------
# Observer pattern
# ---------------------------------------------------------------------------


class TestObserverDetection:
    def test_detects_by_naming(self) -> None:
        """Class named *Handler → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/OrderHandler", "OrderHandler"),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        observers = [n for n in result.nodes if n.properties["type"] == "observer"]
        assert len(observers) == 1

    def test_detects_event_class(self) -> None:
        """Class named *Event → detected as event role."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/OrderCreatedEvent", "OrderCreatedEvent"),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        observers = [n for n in result.nodes if n.properties["type"] == "observer"]
        assert len(observers) == 1
        impl_edges = [e for e in result.edges if e.edge_type == "IMPLEMENTS_PATTERN"]
        assert impl_edges[0].properties["role"] == "event"

    def test_detects_by_methods(self) -> None:
        """Class with subscribe/notify methods → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/EventBus", "EventBus", methods_count=3),
                _make_method("proj::func/EventBus.subscribe", "subscribe"),
                _make_method("proj::func/EventBus.notify", "notify"),
                _make_method("proj::func/EventBus.unsubscribe", "unsubscribe"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/EventBus",
                    target_fqn="proj::func/EventBus.subscribe",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::class/EventBus", target_fqn="proj::func/EventBus.notify", edge_type="HAS_METHOD"
                ),
                EdgeData(
                    source_fqn="proj::class/EventBus",
                    target_fqn="proj::func/EventBus.unsubscribe",
                    edge_type="HAS_METHOD",
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        observers = [n for n in result.nodes if n.properties["type"] == "observer"]
        assert len(observers) == 1

    def test_no_observer_plain_class(self) -> None:
        """Regular class → not detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserService", "UserService"),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        observers = [n for n in result.nodes if n.properties["type"] == "observer"]
        assert len(observers) == 0


# ---------------------------------------------------------------------------
# Singleton pattern
# ---------------------------------------------------------------------------


class TestSingletonDetection:
    def test_detects_static_get_instance(self) -> None:
        """Class with static get_instance → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/Config", "Config", methods_count=1),
                _make_method("proj::func/Config.get_instance", "get_instance", is_static=True),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Config", target_fqn="proj::func/Config.get_instance", edge_type="HAS_METHOD"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        singletons = [n for n in result.nodes if n.properties["type"] == "singleton"]
        assert len(singletons) == 1

    def test_no_singleton_non_static(self) -> None:
        """Non-static get_instance → not detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/Config", "Config", methods_count=1),
                _make_method("proj::func/Config.get_instance", "get_instance", is_static=False),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Config", target_fqn="proj::func/Config.get_instance", edge_type="HAS_METHOD"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        singletons = [n for n in result.nodes if n.properties["type"] == "singleton"]
        assert len(singletons) == 0

    def test_no_singleton_no_static_method(self) -> None:
        """Class without static methods → not detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/Service", "Service", methods_count=2),
                _make_method("proj::func/Service.process", "process"),
                _make_method("proj::func/Service.validate", "validate"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Service", target_fqn="proj::func/Service.process", edge_type="HAS_METHOD"
                ),
                EdgeData(
                    source_fqn="proj::class/Service", target_fqn="proj::func/Service.validate", edge_type="HAS_METHOD"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        singletons = [n for n in result.nodes if n.properties["type"] == "singleton"]
        assert len(singletons) == 0


# ---------------------------------------------------------------------------
# Dependency Injection
# ---------------------------------------------------------------------------


class TestDependencyInjectionDetection:
    def test_detects_constructor_injection(self) -> None:
        """Constructor with USES_TYPE to abstract classes → detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/BookRepo", "BookRepo", is_abstract=True),
                _make_class("proj::class/OrderService", "OrderService", methods_count=1),
                _make_method("proj::func/OrderService.__init__", "__init__", params_count=1),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/OrderService",
                    target_fqn="proj::func/OrderService.__init__",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::func/OrderService.__init__",
                    target_fqn="proj::class/BookRepo",
                    edge_type="USES_TYPE",
                    properties={"role": "param"},
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        di = [n for n in result.nodes if n.properties["type"] == "dependency_injection"]
        assert len(di) == 1
        assert di[0].properties["confidence"] >= 0.6

    def test_no_di_without_abstract_deps(self) -> None:
        """Constructor with concrete class deps → not detected as DI."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/Config", "Config"),
                _make_class("proj::class/Service", "Service", methods_count=1),
                _make_method("proj::func/Service.__init__", "__init__", params_count=1),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Service", target_fqn="proj::func/Service.__init__", edge_type="HAS_METHOD"
                ),
                EdgeData(
                    source_fqn="proj::func/Service.__init__",
                    target_fqn="proj::class/Config",
                    edge_type="USES_TYPE",
                    properties={"role": "param"},
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        di = [n for n in result.nodes if n.properties["type"] == "dependency_injection"]
        assert len(di) == 0

    def test_di_multiple_deps_higher_confidence(self) -> None:
        """Multiple abstract deps → higher confidence."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/BookRepo", "BookRepo", is_abstract=True),
                _make_class("proj::class/UserRepo", "UserRepo", is_abstract=True),
                _make_class("proj::class/OrderService", "OrderService", methods_count=1),
                _make_method("proj::func/OrderService.__init__", "__init__", params_count=2),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/OrderService",
                    target_fqn="proj::func/OrderService.__init__",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::func/OrderService.__init__",
                    target_fqn="proj::class/BookRepo",
                    edge_type="USES_TYPE",
                    properties={"role": "param"},
                ),
                EdgeData(
                    source_fqn="proj::func/OrderService.__init__",
                    target_fqn="proj::class/UserRepo",
                    edge_type="USES_TYPE",
                    properties={"role": "param"},
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        di = [n for n in result.nodes if n.properties["type"] == "dependency_injection"]
        assert len(di) == 1
        assert di[0].properties["confidence"] >= 0.7

    def test_no_di_without_constructor(self) -> None:
        """Class without constructor → not detected."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/Service", "Service", methods_count=1),
                _make_method("proj::func/Service.process", "process"),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/Service", target_fqn="proj::func/Service.process", edge_type="HAS_METHOD"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        di = [n for n in result.nodes if n.properties["type"] == "dependency_injection"]
        assert len(di) == 0


# ---------------------------------------------------------------------------
# Full plugin integration
# ---------------------------------------------------------------------------


class TestDesignPatternPlugin:
    def test_missing_l3_returns_error(self) -> None:
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={},
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        assert len(result.errors) > 0
        assert "L3_metrics" in result.errors[0]

    def test_empty_l3_returns_no_patterns(self) -> None:
        ctx = _make_context(l3_nodes=[], l3_edges=[])
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        assert result.metadata["pattern_count"] == 0

    def test_metadata_pattern_types(self) -> None:
        """Verify metadata contains pattern type counts."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserRepo", "UserRepo", is_abstract=True),
                _make_class("proj::class/OrderHandler", "OrderHandler"),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        assert "pattern_types" in result.metadata
        assert isinstance(result.metadata["pattern_types"], dict)

    def test_confidence_threshold_config(self) -> None:
        """High threshold filters out low-confidence patterns."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserRepo", "UserRepo", is_abstract=True),
            ],
            config={"l5_confidence_threshold": 0.99},
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        assert result.metadata["pattern_count"] == 0

    def test_multiple_patterns_detected(self) -> None:
        """Complex setup with multiple pattern types."""
        ctx = _make_context(
            l3_nodes=[
                # Repository
                _make_class("proj::class/BookRepository", "BookRepository", is_abstract=True),
                _make_class("proj::class/InMemoryBookRepo", "InMemoryBookRepo"),
                # Factory
                _make_class("proj::class/OrderFactory", "OrderFactory", methods_count=1),
                _make_method("proj::func/OrderFactory.create", "create"),
                # Singleton
                _make_class("proj::class/Config", "Config", methods_count=1),
                _make_method("proj::func/Config.get_instance", "get_instance", is_static=True),
            ],
            l3_edges=[
                EdgeData(
                    source_fqn="proj::class/InMemoryBookRepo",
                    target_fqn="proj::class/BookRepository",
                    edge_type="INHERITS",
                ),
                EdgeData(
                    source_fqn="proj::class/OrderFactory",
                    target_fqn="proj::func/OrderFactory.create",
                    edge_type="HAS_METHOD",
                ),
                EdgeData(
                    source_fqn="proj::class/Config", target_fqn="proj::func/Config.get_instance", edge_type="HAS_METHOD"
                ),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        types = result.metadata["pattern_types"]
        assert "repository" in types
        assert "factory" in types
        assert "singleton" in types
        assert result.metadata["pattern_count"] >= 3

    def test_all_nodes_are_detected_pattern(self) -> None:
        """All created nodes should have label DetectedPattern."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserRepository", "UserRepository", is_abstract=True),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        for node in result.nodes:
            assert node.label == "DetectedPattern"

    def test_all_edges_are_implements_pattern(self) -> None:
        """All created edges should be IMPLEMENTS_PATTERN."""
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::class/UserRepository", "UserRepository", is_abstract=True),
            ],
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        for edge in result.edges:
            assert edge.edge_type == "IMPLEMENTS_PATTERN"


# ---------------------------------------------------------------------------
# Incremental analysis (affected_scope)
# ---------------------------------------------------------------------------


def _make_scope(
    affected_class_fqns: set[str] | None = None,
    affected_function_fqns: set[str] | None = None,
) -> AffectedScope:
    return AffectedScope(
        changed_file_paths=frozenset(),
        changed_module_fqns=frozenset(),
        changed_package_fqns=frozenset(),
        affected_class_fqns=frozenset(affected_class_fqns or set()),
        affected_function_fqns=frozenset(affected_function_fqns or set()),
        structural_change=False,
    )


class TestIncrementalScope:
    """Tests that affected_scope filters L5 to process only affected classes."""

    def test_scope_filters_classes(self) -> None:
        """Only classes in affected_scope should be checked for patterns."""
        affected_fqn = "proj::class/UserFactory"
        unaffected_fqn = "proj::class/OrderFactory"

        nodes = [
            _make_class(affected_fqn, "UserFactory"),
            _make_class(unaffected_fqn, "OrderFactory"),
        ]
        methods = [
            _make_method(f"{affected_fqn}.create_user", "create_user"),
            _make_method(f"{unaffected_fqn}.create_order", "create_order"),
        ]
        edges = [
            EdgeData(source_fqn=affected_fqn, target_fqn=f"{affected_fqn}.create_user", edge_type="HAS_METHOD"),
            EdgeData(source_fqn=unaffected_fqn, target_fqn=f"{unaffected_fqn}.create_order", edge_type="HAS_METHOD"),
        ]

        ctx = _make_context(l3_nodes=nodes + methods, l3_edges=edges)
        # Without scope — both detected
        result_full = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result_full is not None
        full_pattern_classes = {
            e.source_fqn for e in result_full.edges if e.edge_type == "IMPLEMENTS_PATTERN"
        }
        assert affected_fqn in full_pattern_classes
        assert unaffected_fqn in full_pattern_classes

        # With scope — only affected
        ctx_scoped = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results=ctx.previous_results,
            affected_scope=_make_scope(affected_class_fqns={affected_fqn}),
        )
        result_inc = DesignPatternPlugin().detect_design_patterns(context=ctx_scoped)
        assert result_inc is not None
        inc_pattern_classes = {
            e.source_fqn for e in result_inc.edges if e.edge_type == "IMPLEMENTS_PATTERN"
        }
        assert affected_fqn in inc_pattern_classes
        assert unaffected_fqn not in inc_pattern_classes

    def test_scope_none_is_full_analysis(self) -> None:
        """affected_scope=None should produce same result as no scope."""
        nodes = [_make_class("proj::class/UserFactory", "UserFactory")]
        methods = [_make_method("proj::class/UserFactory.create_user", "create_user")]
        edges = [
            EdgeData(
                source_fqn="proj::class/UserFactory",
                target_fqn="proj::class/UserFactory.create_user",
                edge_type="HAS_METHOD",
            ),
        ]
        ctx = _make_context(l3_nodes=nodes + methods, l3_edges=edges)
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        assert result.nodes  # Factory pattern detected

    def test_empty_scope_produces_no_patterns(self) -> None:
        """Empty affected set should detect no patterns."""
        nodes = [_make_class("proj::class/UserFactory", "UserFactory")]
        methods = [_make_method("proj::class/UserFactory.create_user", "create_user")]
        edges = [
            EdgeData(
                source_fqn="proj::class/UserFactory",
                target_fqn="proj::class/UserFactory.create_user",
                edge_type="HAS_METHOD",
            ),
        ]
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={
                "L3_metrics": AnalysisResult(
                    layer="L3_metrics", language=Language.PYTHON,
                    nodes=nodes + methods, edges=edges,
                ),
            },
            affected_scope=_make_scope(affected_class_fqns=set()),
        )
        result = DesignPatternPlugin().detect_design_patterns(context=ctx)
        assert result is not None
        assert len(result.nodes) == 0
