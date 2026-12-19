"""Unit tests for L4 Architecture Pattern Detection plugin."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l4_architecture.common import (
    ArchitecturePatternPlugin,
    _build_component_deps,
    _classify_layer,
    _detect_style,
    _extract_components,
    _extract_from_dotted_hierarchy,
    _extract_monorepo_components,
    _map_to_component,
)

# ---------------------------------------------------------------------------
# Layer classification
# ---------------------------------------------------------------------------


class TestClassifyLayer:
    def test_domain_keywords(self) -> None:
        assert _classify_layer("domain") == 0
        assert _classify_layer("model") == 0
        assert _classify_layer("core") == 0
        assert _classify_layer("entity") == 0

    def test_application_keywords(self) -> None:
        assert _classify_layer("application") == 1
        assert _classify_layer("service") == 1
        assert _classify_layer("usecases") == 1

    def test_infrastructure_keywords(self) -> None:
        assert _classify_layer("infrastructure") == 2
        assert _classify_layer("persistence") == 2
        assert _classify_layer("adapter") == 2

    def test_presentation_keywords(self) -> None:
        assert _classify_layer("api") == 3
        assert _classify_layer("controller") == 3
        assert _classify_layer("ui") == 3
        assert _classify_layer("web") == 3

    def test_case_insensitive(self) -> None:
        assert _classify_layer("Domain") == 0
        assert _classify_layer("API") == 3
        assert _classify_layer("Infrastructure") == 2

    def test_unknown_returns_none(self) -> None:
        assert _classify_layer("utils") is None
        assert _classify_layer("helpers") is None
        assert _classify_layer("common") is None


# ---------------------------------------------------------------------------
# Component extraction
# ---------------------------------------------------------------------------


class TestExtractFromDottedHierarchy:
    def test_python_packages(self) -> None:
        fqn_map = {
            "src.bookshop": "proj::python_package/src.bookshop",
            "src.bookshop.domain": "proj::python_package/src.bookshop.domain",
            "src.bookshop.application": "proj::python_package/src.bookshop.application",
            "src.bookshop.infrastructure": "proj::python_package/src.bookshop.infrastructure",
            "src.bookshop.api": "proj::python_package/src.bookshop.api",
        }
        components: dict[str, str] = {}
        _extract_from_dotted_hierarchy(fqn_map, components)
        assert len(components) == 4
        assert components["proj::python_package/src.bookshop.domain"] == "domain"
        assert components["proj::python_package/src.bookshop.api"] == "api"

    def test_php_namespaces(self) -> None:
        fqn_map = {
            "Bookshop": "proj::php_namespace/Bookshop",
            "Bookshop.Domain": "proj::php_namespace/Bookshop.Domain",
            "Bookshop.Domain.Model": "proj::php_namespace/Bookshop.Domain.Model",
            "Bookshop.Application": "proj::php_namespace/Bookshop.Application",
            "Bookshop.Api": "proj::php_namespace/Bookshop.Api",
        }
        components: dict[str, str] = {}
        _extract_from_dotted_hierarchy(fqn_map, components)
        # Only direct children of root: Domain, Application, Api
        assert len(components) == 3
        assert components["proj::php_namespace/Bookshop.Domain"] == "Domain"
        assert components["proj::php_namespace/Bookshop.Application"] == "Application"
        assert components["proj::php_namespace/Bookshop.Api"] == "Api"

    def test_empty_map(self) -> None:
        components: dict[str, str] = {}
        _extract_from_dotted_hierarchy({}, components)
        assert len(components) == 0

    def test_single_root_only(self) -> None:
        fqn_map = {"root": "proj::pkg/root"}
        components: dict[str, str] = {}
        _extract_from_dotted_hierarchy(fqn_map, components)
        assert len(components) == 0  # no children


class TestExtractMonorepoComponents:
    def test_standard_monorepo_unique_names(self) -> None:
        """ai_council pattern: one root per service → use importable names."""
        fqn_map = {
            "services.api_gateway.src.api_gateway": "proj::python_package/services.api_gateway.src.api_gateway",
            "services.graph_service.src.graph_service": "proj::python_package/services.graph_service.src.graph_service",
            "services.rag_service.src.rag_service": "proj::python_package/services.rag_service.src.rag_service",
        }
        result = _extract_monorepo_components(fqn_map)
        assert result is not None
        names = set(result.values())
        assert names == {"api_gateway", "graph_service", "rag_service"}

    def test_microservice_sub_packages(self) -> None:
        """aishka pattern: multiple roots per service → group by service prefix."""
        fqn_map = {
            "stt_salute.src.processing": "proj::pkg/stt_salute.src.processing",
            "stt_salute.src.clients": "proj::pkg/stt_salute.src.clients",
            "stt_salute.src.models": "proj::pkg/stt_salute.src.models",
            "stt_vendor.src.processing": "proj::pkg/stt_vendor.src.processing",
            "stt_vendor.src.clients": "proj::pkg/stt_vendor.src.clients",
            "logic.src.workflow": "proj::pkg/logic.src.workflow",
            "logic.src.billing": "proj::pkg/logic.src.billing",
        }
        result = _extract_monorepo_components(fqn_map)
        assert result is not None
        # All stt_salute packages → "stt_salute"
        assert result["proj::pkg/stt_salute.src.processing"] == "stt_salute"
        assert result["proj::pkg/stt_salute.src.clients"] == "stt_salute"
        assert result["proj::pkg/stt_vendor.src.processing"] == "stt_vendor"
        assert result["proj::pkg/logic.src.workflow"] == "logic"

    def test_single_prefix_returns_none(self) -> None:
        """Not a monorepo: only one service prefix."""
        fqn_map = {
            "myapp.src.processing": "proj::pkg/myapp.src.processing",
            "myapp.src.clients": "proj::pkg/myapp.src.clients",
        }
        result = _extract_monorepo_components(fqn_map)
        assert result is None

    def test_microservice_dedup_arch_groups(self) -> None:
        """Microservice pattern: multiple packages map to same ArchGroup name."""
        fqn_map = {
            "svc_a.src.processing": "proj::pkg/svc_a.src.processing",
            "svc_a.src.clients": "proj::pkg/svc_a.src.clients",
            "svc_b.src.processing": "proj::pkg/svc_b.src.processing",
            "svc_b.src.clients": "proj::pkg/svc_b.src.clients",
        }
        result = _extract_monorepo_components(fqn_map)
        assert result is not None
        # Both svc_a packages should have same name
        assert result["proj::pkg/svc_a.src.processing"] == "svc_a"
        assert result["proj::pkg/svc_a.src.clients"] == "svc_a"
        assert result["proj::pkg/svc_b.src.processing"] == "svc_b"
        assert result["proj::pkg/svc_b.src.clients"] == "svc_b"


class TestExtractComponents:
    def test_python_via_package_fqns(self) -> None:
        l1 = AnalysisResult(
            layer="L1_structure",
            language=Language.PYTHON,
            metadata={
                "package_fqns": {
                    "src.app": "proj::python_package/src.app",
                    "src.app.domain": "proj::python_package/src.app.domain",
                    "src.app.api": "proj::python_package/src.app.api",
                },
            },
        )
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.PYTHON)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
        )
        components = _extract_components(ctx, l1, l2)
        assert len(components) == 2
        assert "domain" in components.values()
        assert "api" in components.values()

    def test_typescript_via_directories(self) -> None:
        l1 = AnalysisResult(
            layer="L1_structure",
            language=Language.TYPESCRIPT,
            nodes=[
                NodeData(fqn="proj::directory/src", label="Directory", properties={"path": "src"}),
                NodeData(fqn="proj::directory/src/domain", label="Directory", properties={"path": "src/domain"}),
                NodeData(fqn="proj::directory/src/api", label="Directory", properties={"path": "src/api"}),
                NodeData(
                    fqn="proj::directory/src/domain/model",
                    label="Directory",
                    properties={"path": "src/domain/model"},
                ),
            ],
        )
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.TYPESCRIPT)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.TYPESCRIPT,
        )
        components = _extract_components(ctx, l1, l2)
        assert len(components) == 2
        assert components["proj::directory/src/domain"] == "domain"
        assert components["proj::directory/src/api"] == "api"


# ---------------------------------------------------------------------------
# Map to component
# ---------------------------------------------------------------------------


class TestMapToComponent:
    def test_exact_match(self) -> None:
        components = {"proj::pkg/A": "A", "proj::pkg/B": "B"}
        assert _map_to_component("proj::pkg/A", components) == "proj::pkg/A"

    def test_prefix_match_dotted(self) -> None:
        components = {"proj::ns/Root.Domain": "Domain", "proj::ns/Root.Api": "Api"}
        assert _map_to_component("proj::ns/Root.Domain.Model", components) == "proj::ns/Root.Domain"

    def test_prefix_match_slash(self) -> None:
        components = {"proj::directory/src/domain": "domain"}
        assert _map_to_component("proj::directory/src/domain/model", components) == "proj::directory/src/domain"

    def test_no_match_returns_none(self) -> None:
        components = {"proj::pkg/A": "A"}
        assert _map_to_component("proj::pkg/X", components) is None

    def test_longest_prefix_wins(self) -> None:
        components = {
            "proj::ns/A": "A",
            "proj::ns/A.B": "B",
        }
        assert _map_to_component("proj::ns/A.B.C", components) == "proj::ns/A.B"


# ---------------------------------------------------------------------------
# Build component deps
# ---------------------------------------------------------------------------


class TestBuildComponentDeps:
    def test_maps_depends_on_to_components(self) -> None:
        components = {
            "proj::pkg/src.app.domain": "domain",
            "proj::pkg/src.app.api": "api",
            "proj::pkg/src.app.application": "application",
        }
        l2 = AnalysisResult(
            layer="L2_dependencies",
            language=Language.PYTHON,
            edges=[
                EdgeData(
                    source_fqn="proj::pkg/src.app.api",
                    target_fqn="proj::pkg/src.app.application",
                    edge_type="DEPENDS_ON",
                ),
                EdgeData(
                    source_fqn="proj::pkg/src.app.application",
                    target_fqn="proj::pkg/src.app.domain",
                    edge_type="DEPENDS_ON",
                ),
                EdgeData(
                    source_fqn="proj::mod/src.app.api.routes",
                    target_fqn="proj::mod/src.app.application.use_cases",
                    edge_type="IMPORTS",
                ),
            ],
        )
        deps = _build_component_deps(components, l2)
        assert len(deps) == 2
        assert ("proj::pkg/src.app.api", "proj::pkg/src.app.application") in deps
        assert ("proj::pkg/src.app.application", "proj::pkg/src.app.domain") in deps

    def test_ignores_self_deps(self) -> None:
        components = {"proj::pkg/A": "A"}
        l2 = AnalysisResult(
            layer="L2_dependencies",
            language=Language.PYTHON,
            edges=[
                EdgeData(source_fqn="proj::pkg/A", target_fqn="proj::pkg/A", edge_type="DEPENDS_ON"),
            ],
        )
        deps = _build_component_deps(components, l2)
        assert len(deps) == 0


# ---------------------------------------------------------------------------
# Style detection
# ---------------------------------------------------------------------------


class TestDetectStyle:
    def test_clean_architecture(self) -> None:
        classified = {
            "dom": 0,
            "app": 1,
            "infra": 2,
            "api": 3,
        }
        deps: set[tuple[str, str]] = {
            ("api", "app"),
            ("infra", "dom"),
            ("app", "dom"),
        }
        assert _detect_style(classified, deps) == "clean"

    def test_clean_requires_4_layers(self) -> None:
        classified = {"dom": 0, "app": 1, "api": 3}
        deps: set[tuple[str, str]] = set()
        assert _detect_style(classified, deps) == "layered"

    def test_clean_fails_if_domain_has_outgoing(self) -> None:
        classified = {"dom": 0, "app": 1, "infra": 2, "api": 3}
        deps: set[tuple[str, str]] = {("dom", "app")}
        assert _detect_style(classified, deps) == "layered"

    def test_layered_3_levels(self) -> None:
        classified = {"core": 0, "service": 1, "web": 3}
        deps: set[tuple[str, str]] = set()
        assert _detect_style(classified, deps) == "layered"

    def test_layered_2_levels(self) -> None:
        classified = {"domain": 0, "api": 3}
        deps: set[tuple[str, str]] = set()
        assert _detect_style(classified, deps) == "layered"

    def test_unclassified(self) -> None:
        classified = {"utils": 1}
        deps: set[tuple[str, str]] = set()
        assert _detect_style(classified, deps) == "unclassified"


# ---------------------------------------------------------------------------
# Full plugin
# ---------------------------------------------------------------------------


class TestArchitecturePatternPlugin:
    def _make_context(
        self,
        components: dict[str, str],
        deps: list[tuple[str, str]],
        *,
        use_packages: bool = True,
    ) -> AnalysisContext:
        """Build a context with L1+L2 results for testing."""
        if use_packages:
            pkg_fqns = {"root": "proj::pkg/root"}
            for fqn, name in components.items():
                dotted = f"root.{name.lower()}"
                pkg_fqns[dotted] = fqn
            l1 = AnalysisResult(
                layer="L1_structure",
                language=Language.PYTHON,
                metadata={"package_fqns": pkg_fqns},
            )
        else:
            l1 = AnalysisResult(
                layer="L1_structure",
                language=Language.TYPESCRIPT,
                nodes=[
                    NodeData(
                        fqn=fqn,
                        label="Directory",
                        properties={"path": f"src/{name.lower()}"},
                    )
                    for fqn, name in components.items()
                ],
            )

        dep_edges = [
            EdgeData(source_fqn=s, target_fqn=t, edge_type="DEPENDS_ON")
            for s, t in deps
        ]
        l2 = AnalysisResult(
            layer="L2_dependencies",
            language=Language.PYTHON,
            edges=dep_edges,
        )

        return AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={"L1_structure": l1, "L2_dependencies": l2},
        )

    def test_php_modules_without_recognized_layers_have_unclassified_style(self) -> None:
        module_names = ("Authentication", "Currency", "Data", "DateTime")
        namespaces = ("App", *(f"App.{name}" for name in module_names))
        l1 = AnalysisResult(
            layer="L1_structure",
            language=Language.PHP,
            metadata={"namespace_fqns": {name: f"proj::php_namespace/{name}" for name in namespaces}},
        )
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.PHP)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PHP,
            previous_results={"L1_structure": l1, "L2_dependencies": l2},
        )

        result = ArchitecturePatternPlugin().detect_architecture_patterns(ctx)

        assert result is not None
        assert result.metadata["architecture_style"] == "unclassified"
        groups = [node for node in result.nodes if node.label == "ArchGroup"]
        assert {group.properties["name"] for group in groups} == set(module_names)
        assert {group.properties["style"] for group in groups} == {"unclassified"}
        assert {group.properties["layer_level"] for group in groups} == {-1}

    def test_detects_clean_architecture(self) -> None:
        components = {
            "proj::pkg/root.domain": "domain",
            "proj::pkg/root.application": "application",
            "proj::pkg/root.infrastructure": "infrastructure",
            "proj::pkg/root.api": "api",
        }
        deps = [
            ("proj::pkg/root.api", "proj::pkg/root.application"),
            ("proj::pkg/root.application", "proj::pkg/root.domain"),
            ("proj::pkg/root.infrastructure", "proj::pkg/root.domain"),
        ]
        ctx = self._make_context(components, deps)
        plugin = ArchitecturePatternPlugin()
        result = plugin.detect_architecture_patterns(context=ctx)
        assert result is not None
        assert result.metadata["architecture_style"] == "clean"

    def test_creates_arch_group_nodes(self) -> None:
        components = {
            "proj::pkg/root.domain": "domain",
            "proj::pkg/root.api": "api",
        }
        ctx = self._make_context(components, [])
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None
        arch_nodes = [n for n in result.nodes if n.label == "ArchGroup"]
        assert len(arch_nodes) == 2
        names = {n.properties["name"] for n in arch_nodes}
        assert names == {"domain", "api"}

    def test_creates_belongs_to_edges(self) -> None:
        components = {
            "proj::pkg/root.domain": "domain",
            "proj::pkg/root.api": "api",
        }
        ctx = self._make_context(components, [])
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None
        belongs = [e for e in result.edges if e.edge_type == "BELONGS_TO"]
        assert len(belongs) == 2

    def test_creates_allowed_dependency_edges(self) -> None:
        components = {
            "proj::pkg/root.domain": "domain",
            "proj::pkg/root.application": "application",
            "proj::pkg/root.infrastructure": "infrastructure",
            "proj::pkg/root.api": "api",
        }
        ctx = self._make_context(components, [])
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None
        allowed = [e for e in result.edges if e.edge_type == "ALLOWED_DEPENDENCY"]
        # 4 layers → 4*3/2 = 6 directed pairs where src > tgt
        assert len(allowed) == 6

    def test_detects_violations(self) -> None:
        components = {
            "proj::pkg/root.domain": "domain",
            "proj::pkg/root.application": "application",
            "proj::pkg/root.infrastructure": "infrastructure",
            "proj::pkg/root.api": "api",
        }
        deps = [
            ("proj::pkg/root.application", "proj::pkg/root.infrastructure"),  # 1→2 violation!
            ("proj::pkg/root.infrastructure", "proj::pkg/root.domain"),       # 2→0 OK
        ]
        ctx = self._make_context(components, deps)
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None
        violations = [e for e in result.edges if e.edge_type == "VIOLATES_DEPENDENCY"]
        assert len(violations) == 1
        assert "application" in violations[0].properties["source_name"]
        assert "infrastructure" in violations[0].properties["target_name"]
        assert result.metadata["violation_count"] == 1

    def test_no_violations_clean_project(self) -> None:
        components = {
            "proj::pkg/root.domain": "domain",
            "proj::pkg/root.application": "application",
            "proj::pkg/root.infrastructure": "infrastructure",
            "proj::pkg/root.api": "api",
        }
        deps = [
            ("proj::pkg/root.api", "proj::pkg/root.application"),
            ("proj::pkg/root.application", "proj::pkg/root.domain"),
            ("proj::pkg/root.infrastructure", "proj::pkg/root.domain"),
        ]
        ctx = self._make_context(components, deps)
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None
        violations = [e for e in result.edges if e.edge_type == "VIOLATES_DEPENDENCY"]
        assert len(violations) == 0

    def test_missing_l1_returns_error(self) -> None:
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={},
        )
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None
        assert len(result.errors) > 0

    def test_no_components_returns_unknown(self) -> None:
        l1 = AnalysisResult(
            layer="L1_structure",
            language=Language.PYTHON,
            metadata={},
        )
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.PYTHON)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={"L1_structure": l1, "L2_dependencies": l2},
        )
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None
        assert result.metadata["architecture_style"] == "unknown"

    def test_microservice_deduplicates_arch_groups(self) -> None:
        """Microservice pattern: multiple packages per service → deduplicated ArchGroup nodes."""
        pkg_fqns = {
            "svc_a.src.processing": "proj::pkg/svc_a.src.processing",
            "svc_a.src.clients": "proj::pkg/svc_a.src.clients",
            "svc_b.src.processing": "proj::pkg/svc_b.src.processing",
            "svc_b.src.clients": "proj::pkg/svc_b.src.clients",
        }
        l1 = AnalysisResult(
            layer="L1_structure",
            language=Language.PYTHON,
            metadata={"package_fqns": pkg_fqns},
        )
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.PYTHON)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={"L1_structure": l1, "L2_dependencies": l2},
        )
        result = ArchitecturePatternPlugin().detect_architecture_patterns(context=ctx)
        assert result is not None

        arch_nodes = [n for n in result.nodes if n.label == "ArchGroup"]
        # Only 2 ArchGroups (svc_a, svc_b), not 4
        assert len(arch_nodes) == 2
        names = {n.properties["name"] for n in arch_nodes}
        assert names == {"svc_a", "svc_b"}

        # But 4 BELONGS_TO edges (one per package)
        belongs = [e for e in result.edges if e.edge_type == "BELONGS_TO"]
        assert len(belongs) == 4


# ---------------------------------------------------------------------------
# Merged (language-namespaced) L1 metadata — M4 regression
# ---------------------------------------------------------------------------


class TestExtractComponentsNamespacedMetadata:
    """L4 runs once over MERGED results on multi-language projects.

    The merge namespaces metadata by language value ({"python": {...}}),
    so the plain ``l1.metadata["package_fqns"]`` lookup found nothing and
    every multi-language project degenerated to style=unknown / 0 groups.
    """

    def _namespaced_l1(self) -> AnalysisResult:
        return AnalysisResult(
            layer="L1_structure",
            language=Language.PYTHON,
            metadata={
                "python": {
                    "package_fqns": {
                        "services.api.src.api_gateway": "proj::python_package/services.api.src.api_gateway",
                        "services.graph.src.graph_service": "proj::python_package/services.graph.src.graph_service",
                        "packages.shared.src.shared_lib": "proj::python_package/packages.shared.src.shared_lib",
                    },
                },
                "c": {
                    "file_fqns": {"lib/main.c": "proj::c_file/lib/main.c"},
                },
            },
        )

    def test_namespaced_package_fqns_extracted(self) -> None:
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.PYTHON)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
        )
        components = _extract_components(ctx, self._namespaced_l1(), l2)
        assert set(components.values()) == {"api_gateway", "graph_service", "shared_lib"}

    def test_plugin_builds_arch_groups_from_namespaced_metadata(self) -> None:
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.PYTHON)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PYTHON,
            previous_results={
                "L1_structure": self._namespaced_l1(),
                "L2_dependencies": l2,
            },
        )
        result = ArchitecturePatternPlugin().detect_architecture_patterns(ctx)
        assert result is not None
        arch_groups = [n for n in result.nodes if n.label == "ArchGroup"]
        assert len(arch_groups) == 3
        assert result.metadata["architecture_style"] != "unknown"

    def test_namespaced_namespace_fqns_extracted(self) -> None:
        l1 = AnalysisResult(
            layer="L1_structure",
            language=Language.PHP,
            metadata={
                "php": {
                    "namespace_fqns": {
                        "App.Domain": "proj::php_namespace/App.Domain",
                        "App.Api": "proj::php_namespace/App.Api",
                        "App": "proj::php_namespace/App",
                    },
                },
                "javascript": {},
            },
        )
        l2 = AnalysisResult(layer="L2_dependencies", language=Language.PHP)
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp"),
            language=Language.PHP,
        )
        components = _extract_components(ctx, l1, l2)
        assert "Domain" in components.values()
        assert "Api" in components.values()


# ---------------------------------------------------------------------------
# Components are the children of the package TRUNK, over production code (2026-09-23)
# ---------------------------------------------------------------------------


class TestComponentsHangFromTheTrunk:
    """Keycloak, measured: the root was `min(..., key=depth)` with ties by iteration order, so a
    TEST provider's parent (`com`, for `com.acme`) beat `org`, the parent of 1 100 production
    packages — one group, named "acme"."""

    @staticmethod
    def _keycloak_like() -> tuple[AnalysisResult, dict[str, str]]:
        dotted = ["com", "com.acme", "org", "org.keycloak", "org.jvnet", "org.jvnet.hudson", "org.keycloak.testing"]
        dotted += [f"org.keycloak.{m}" for m in ("models", "services", "protocol", "storage")]
        dotted += [f"org.keycloak.{m}.part{i}" for m in ("models", "services", "protocol", "storage") for i in range(6)]
        fqn_map = {d: f"proj::java_package/{d}" for d in dotted}
        l1 = AnalysisResult(
            layer="L1_structure", language=Language.JAVA,
            nodes=[NodeData(fqn=fqn_map[d], label="JavaPackage", properties={"is_test": True})
                   for d in ("com", "com.acme", "org.keycloak.testing")],
            metadata={"package_fqns": fqn_map},
        )
        return l1, fqn_map

    def test_the_groups_are_the_trunks_children(self) -> None:
        l1, fqn_map = self._keycloak_like()
        ctx = AnalysisContext(project_id="proj", project_path=Path("/tmp"), language=Language.JAVA)

        components = _extract_components(ctx, l1, AnalysisResult(layer="L2_dependencies", language=Language.JAVA))

        assert sorted(components.values()) == ["models", "protocol", "services", "storage"]
        assert fqn_map["com.acme"] not in components, "a test provider is not a component"
        assert fqn_map["org.keycloak.testing"] not in components, "test code under the trunk is no group"
        assert fqn_map["org.jvnet"] not in components, "vendored code outside the trunk is not a component"

    def test_empty_prefix_packages_do_not_stop_the_descent(self) -> None:
        """petclinic writes `org`, `org.springframework`, `org.springframework.samples` as packages:
        the old root `org` gave one group, "springframework"."""
        dotted = ["org", "org.springframework", "org.springframework.samples",
                  "org.springframework.samples.petclinic"]
        dotted += [f"org.springframework.samples.petclinic.{m}" for m in ("owner", "vet", "visit", "system", "model")]
        components: dict[str, str] = {}

        _extract_from_dotted_hierarchy({d: f"proj::java_package/{d}" for d in dotted}, components)

        assert sorted(components.values()) == ["model", "owner", "system", "vet", "visit"]
