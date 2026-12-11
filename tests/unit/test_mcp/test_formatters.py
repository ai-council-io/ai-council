"""Unit tests for MCP XML formatters."""

from __future__ import annotations

from ai_council_shared.testness import is_test_fqn
from api_gateway.schemas.metrics import (
    ConventionsSummary,
    FitnessFunctionItem,
    MetricsDashboardResponse,
    QualityScore,
)
from mcp_server.tools.formatters import (
    format_answer,
    format_architecture,
    format_code_search,
    format_entity,
    format_graph,
    format_project_overview,
    format_projects,
    format_quality,
    format_search,
    format_usages,
)


class TestFormatArchitecture:
    def test_basic_structure(self) -> None:
        data = {
            "architecture_style": "microservices",
            "groups": [
                {
                    "name": "api_gateway",
                    "group_type": "module",
                    "layer_name": None,
                    "architecture_style": "microservices",
                    "members": ["proj::python_package/api_gateway"],
                },
            ],
            "violations": [],
            "patterns": [
                {
                    "fqn": "proj::pattern/repository:Repo",
                    "pattern_type": "repository",
                    "level": "design",
                    "confidence": 1.0,
                },
            ],
        }
        xml = format_architecture(data)
        assert xml.startswith('<architecture_overview style="microservices">')
        assert "<groups" in xml
        assert 'name="api_gateway"' in xml
        assert 'type="module"' in xml
        assert 'count="0"' in xml  # violations
        assert '<pattern type="repository"' in xml
        assert "repository:Repo</pattern>" in xml

    def test_empty_data(self) -> None:
        xml = format_architecture({})
        assert "<architecture_overview" in xml
        assert "</architecture_overview>" in xml

    def test_escapes_special_chars(self) -> None:
        data = {
            "groups": [{"name": "a<b", "group_type": "module", "members": []}],
            "violations": [],
            "patterns": [],
        }
        xml = format_architecture(data)
        assert "a<b" not in xml  # Should be escaped in attribute


class TestFormatQuality:
    def test_scores_and_fitness(self) -> None:
        """Built THROUGH the gateway's response schema, so the shape is what the API sends.

        This fixture was once typed by hand as "matching real API response" and carried a
        fitness `value` and a conventions LIST — neither of which the API sends — so the
        formatter read `value` for years and no check's measured value reached an agent.
        """
        data = MetricsDashboardResponse(
            quality_scores=[
                QualityScore(attribute="reliability", sub_attribute="overall", score=0.85),
                QualityScore(attribute="maintainability", sub_attribute="overall", score=0.72),
                QualityScore(attribute="maintainability", sub_attribute="modularity", score=0.8),
            ],
            fitness_functions=[
                FitnessFunctionItem(
                    name="no_cycles", quality_attribute="maintainability.modularity",
                    threshold="== 0", current_value="0", status="pass",
                ),
                FitnessFunctionItem(
                    name="coverage", quality_attribute="maintainability.analysability",
                    threshold=">= 0.8", current_value="0.62", status="warning",
                ),
            ],
            conventions=ConventionsSummary(naming_style_score=0.95, naming_judged=20),
        ).model_dump()
        xml = format_quality(data)
        assert "<quality_dashboard>" in xml
        assert '<attribute name="reliability"' in xml
        assert 'score="0.85"' in xml
        assert '<sub name="modularity"' in xml
        assert 'pass="1"' in xml
        assert 'warning="1"' in xml
        assert '<function name="coverage" status="warning" value="0.62" />' in xml
        assert '<convention name="naming_style_score" compliance="0.95" entities="20" />' in xml


class TestFormatEntity:
    def test_entity_with_all_sections(self) -> None:
        data = {
            "entity": {
                "fqn": "proj::class/MyClass",
                "name": "MyClass",
                "node_type": "Class",
                "properties": {"loc": 50, "cyclomatic_complexity": 3},
                "file_path": "src/my_module.py",
                "start_line": 42,
            },
            "breadcrumb": [{"name": "pkg"}, {"name": "mod"}],
            "dependencies": [
                {"fqn": "proj::class/Other", "name": "Other", "edge_type": "IMPORTS"},
                {"fqn": "proj::func/MyClass._helper", "name": "_helper", "edge_type": "CALLS", "internal": True},
            ],
            "dependents": [
                {"fqn": "proj::class/Consumer", "name": "Consumer", "edge_type": "IMPORTS",
                 "file_path": "src/consumer.py", "start_line": 5},
            ],
            "smells": [
                {"smell_type": "god_class", "severity": "high", "description": "God class: MyClass (methods=24)"},
            ],
            "patterns": [{"pattern_type": "repository", "confidence": 1.0}],
            "arch_group": "api_gateway",
            "source_snippet": "class MyClass:\n    pass",
        }
        xml = format_entity(data)
        assert '<entity fqn="proj::class/MyClass"' in xml
        assert '<location path="src/my_module.py" line="42"' in xml
        assert "<breadcrumb>pkg &gt; mod</breadcrumb>" in xml
        assert '<properties loc="50"' in xml
        assert '<dependencies count="2">' in xml
        assert 'name="Other"' in xml
        assert "<internal" in xml
        assert 'name="_helper"' in xml
        assert '<dependents count="1">' in xml
        assert 'name="Consumer"' in xml
        assert 'path="src/consumer.py"' in xml
        assert 'line="5"' in xml
        assert "<smells" in xml
        assert "God class: MyClass (methods=24)</smell>" in xml
        assert "<patterns" in xml
        assert "<architecture_group" in xml
        assert "<source>class MyClass:" in xml

    def test_entity_with_children(self) -> None:
        data = {
            "entity": {
                "fqn": "proj::class/MyClass",
                "name": "MyClass",
                "node_type": "Class",
            },
            "children": [
                {"fqn": "proj::method/MyClass.__init__", "name": "__init__", "node_type": "Function", "start_line": 5},
                {"fqn": "proj::method/MyClass.run", "name": "run", "node_type": "Function", "start_line": 10},
                {"fqn": "proj::method/MyClass.stop", "name": "stop", "node_type": "Function", "start_line": 25},
            ],
        }
        xml = format_entity(data)
        assert '<children count="3">' in xml
        assert 'name="__init__"' in xml
        assert 'name="run"' in xml
        assert 'line="10"' in xml
        assert "</children>" in xml

    def test_entity_arch_group_dict(self) -> None:
        data = {
            "entity": {"fqn": "x", "name": "X", "node_type": "Class"},
            "architecture_group": {"name": "core", "style": "layered"},
        }
        xml = format_entity(data)
        assert 'name="core"' in xml
        assert 'style="layered"' in xml


class TestFormatGraph:
    def test_nodes_and_edges(self) -> None:
        data = {
            "nodes": [{"fqn": "a", "name": "A", "node_type": "Module"}],
            "edges": [{"source": "a", "target": "b", "edge_type": "IMPORTS"}],
        }
        xml = format_graph(data, level="module", depth=2)
        assert '<dependency_graph level="module"' in xml
        assert '<nodes count="1">' in xml
        assert '<edges count="1">' in xml


class TestFormatSearch:
    def test_text_search(self) -> None:
        data = {
            "results": [
                {
                    "fqn": "pkg.Foo", "name": "Foo", "node_type": "Class",
                    "loc": 10, "file_path": "src/pkg/foo.py", "start_line": 42,
                },
            ],
            "query": "Foo",
            "total": 1,
        }
        xml = format_search(data, semantic=False)
        assert '<search_results query="Foo"' in xml
        assert 'source="neo4j"' in xml
        assert 'name="Foo"' in xml
        assert 'path="src/pkg/foo.py"' in xml
        assert 'line="42"' in xml

    def test_semantic_search(self) -> None:
        data = {
            "results": [
                {
                    "fqn": "pkg.Bar", "score": 0.95, "collection": "code_elements",
                    "text": "Bar class", "file_path": "src/pkg/bar.py",
                },
            ],
            "query": "find bars",
            "total": 1,
        }
        xml = format_search(data, semantic=True)
        assert 'source="qdrant"' in xml
        assert 'score="0.95"' in xml
        assert "Bar class</result>" in xml
        assert 'path="src/pkg/bar.py"' in xml


class TestFormatProjectOverview:
    def test_project_with_stats(self) -> None:
        data = {
            "project": {"id": "abc", "name": "myproj", "language": "python", "repository_url": "/projects/myproj"},
            "stats": {
                "node_counts": [{"label": "Class", "count": 50}],
                "edge_counts": [{"rel_type": "IMPORTS", "count": 100}],
            },
        }
        xml = format_project_overview(data)
        assert '<project id="abc"' in xml
        assert "<repository>/projects/myproj</repository>" in xml
        assert '<label name="Class" count="50"' in xml
        assert '<type name="IMPORTS" count="100"' in xml


class TestFqnCleaning:
    """FQNs should have UUID prefix stripped and filesystem noise removed."""

    def test_entity_fqn_stripped(self) -> None:
        data = {
            "entity": {
                "fqn": "852abb26-8904-47b8-a53b-810db85a206b::python_class/pkg.MyClass",
                "name": "MyClass",
                "node_type": "Class",
            },
        }
        xml = format_entity(data)
        assert 'fqn="python_class/pkg.MyClass"' in xml
        assert "852abb26" not in xml

    def test_entity_fqn_path_shortened(self) -> None:
        fqn = (
            "852abb26-8904-47b8-a53b-810db85a206b"
            "::python_class/services.mcp-server.src.mcp_server.client.Cls"
        )
        data = {
            "entity": {
                "fqn": fqn,
                "name": "Cls",
                "node_type": "Class",
            },
        }
        xml = format_entity(data)
        assert 'fqn="python_class/mcp_server.client.Cls"' in xml
        assert "services.mcp-server.src." not in xml

    def test_reference_project_path_shortened(self) -> None:
        data = {
            "entity": {
                "fqn": "python_package/tests.reference.projects.python_clean_arch.src.bookshop",
                "name": "bookshop",
                "node_type": "PythonPackage",
            },
        }
        xml = format_entity(data)
        assert 'fqn="python_package/bookshop"' in xml
        assert "tests.reference" not in xml

    def test_graph_fqn_stripped(self) -> None:
        proj = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        gw_fqn = f"{proj}::python_package/services.api-gw.src.api_gateway"
        shared_fqn = f"{proj}::python_package/packages.shared.src.ai_council_shared"
        data = {
            "nodes": [
                {
                    "fqn": gw_fqn,
                    "node_type": "PythonPackage",
                },
            ],
            "edges": [
                {
                    "source": gw_fqn,
                    "target": shared_fqn,
                    "edge_type": "DEPENDS_ON",
                },
            ],
        }
        xml = format_graph(data)
        assert "aaaaaaaa" not in xml
        assert 'fqn="python_package/api_gateway"' in xml
        assert 'source="python_package/api_gateway"' in xml
        assert 'target="python_package/ai_council_shared"' in xml

    def test_search_fqn_stripped(self) -> None:
        fqn = (
            "11111111-2222-3333-4444-555555555555"
            "::python_class/packages.plugins.src.ai_council_plugins.Foo"
        )
        data = {
            "results": [
                {
                    "fqn": fqn,
                    "name": "Foo",
                    "node_type": "Class",
                    "loc": 10,
                    "file_path": "packages/plugins/src/foo.py",
                    "start_line": 5,
                },
            ],
            "query": "Foo",
            "total": 1,
        }
        xml = format_search(data, semantic=False)
        assert "11111111" not in xml
        assert 'fqn="python_class/ai_council_plugins.Foo"' in xml
        assert 'path="packages/plugins/src/foo.py"' in xml

    def test_semantic_text_cleaned(self) -> None:
        fqn = (
            "11111111-2222-3333-4444-555555555555"
            "::python_function/packages.shared.src.ai_council_shared.resilience.circuit_breaker"
        )
        data = {
            "results": [
                {
                    "fqn": fqn,
                    "score": 0.82,
                    "collection": "code_elements",
                    "text": f"Function: {fqn}",
                },
            ],
            "query": "circuit breaker",
            "total": 1,
        }
        xml = format_search(data, semantic=True)
        assert "11111111" not in xml
        assert "packages.shared.src." not in xml
        assert "ai_council_shared.resilience.circuit_breaker" in xml


class TestFormatUsages:
    def test_basic_usages(self) -> None:
        data = {
            "target_fqn": "pkg.MyClass",
            "usages": [
                {
                    "fqn": "pkg.consumer.Handler",
                    "name": "Handler",
                    "node_type": "Class",
                    "edge_type": "IMPORTS",
                    "file_path": "src/consumer.py",
                    "start_line": 10,
                },
                {
                    "fqn": "pkg.other.call_it",
                    "name": "call_it",
                    "node_type": "Function",
                    "edge_type": "CALLS",
                    "file_path": "src/other.py",
                    "start_line": 25,
                },
            ],
            "total": 2,
        }
        xml = format_usages(data)
        assert '<usages target="pkg.MyClass" total="2">' in xml
        assert '<usage' in xml
        assert 'name="Handler"' in xml
        assert 'type="IMPORTS"' in xml
        assert 'path="src/consumer.py"' in xml
        assert 'line="10"' in xml
        assert 'name="call_it"' in xml
        assert "</usages>" in xml

    def test_empty_usages(self) -> None:
        data = {"target_fqn": "pkg.X", "usages": [], "total": 0}
        xml = format_usages(data)
        assert 'total="0"' in xml
        assert "</usages>" in xml


class TestFormatAnswer:
    def test_basic_answer(self) -> None:
        fqn = (
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
            "::python_class/packages.plugins.src.ai_council_plugins.Cls"
        )
        data = {
            "answer": "The project uses repository and factory patterns.",
            "sources": [
                {
                    "fqn": fqn,
                    "text": f"Class: {fqn}",
                    "score": 0.85,
                    "source_type": "hybrid",
                },
            ],
            "routing": {"path": "hybrid", "confidence": 0.5},
        }
        xml = format_answer(data)
        assert "<answer>" in xml
        assert 'path="hybrid"' in xml
        assert "repository and factory patterns" in xml
        assert "aaaaaaaa" not in xml
        assert 'fqn="python_class/ai_council_plugins.Cls"' in xml

    def test_no_llm_answer(self) -> None:
        data = {
            "answer": "[No LLM configured] Context contains 30 chunks",
            "sources": [],
            "routing": {"path": "hybrid", "confidence": 0.5},
        }
        xml = format_answer(data)
        assert "No LLM configured" in xml
        assert "<sources" not in xml

    def test_null_routing_and_sources(self) -> None:
        # rag-service returns these as null when no LLM is configured;
        # dict.get(key, default) does NOT substitute the default for an
        # explicit None value, so the formatter must coerce defensively.
        data = {
            "answer": "[no LLM] context here",
            "sources": None,
            "routing": None,
            "model": None,
        }
        xml = format_answer(data)
        assert "<answer>" in xml
        assert "no LLM" in xml
        assert "<routing" not in xml
        assert "<sources" not in xml


class TestFormatProjects:
    def test_deduplication(self) -> None:
        projects = [
            {"id": "aaa", "name": "myproj", "language": "python"},
            {"id": "bbb", "name": "smoke-test", "language": "python"},
            {"id": "ccc", "name": "smoke-test", "language": "python"},
        ]
        xml = format_projects(projects)
        assert 'count="2"' in xml
        assert 'name="myproj"' in xml
        assert 'id="aaa"' in xml
        assert 'id="bbb"' in xml
        assert 'id="ccc"' not in xml  # duplicate removed

    def test_surfaces_provider_and_canonical_url(self) -> None:
        projects = [
            {
                "id": "p-1",
                "name": "acme-alpha",
                "language": "python",
                "provider": "github",
                "canonical_url": "https://github.com/acme/alpha",
            },
            {
                "id": "p-2",
                "name": "acme-beta",
                "language": "typescript",
                "provider": "gitlab",
                "canonical_url": "https://gitlab.com/acme/beta",
            },
        ]
        xml = format_projects(projects)
        assert 'provider="github"' in xml
        assert 'canonical_url="https://github.com/acme/alpha"' in xml
        assert 'provider="gitlab"' in xml
        assert 'canonical_url="https://gitlab.com/acme/beta"' in xml

    def test_missing_provider_defaults_to_local(self) -> None:
        # Legacy rows predating T2.1 have no provider field in the api-gateway
        # JSON. The MCP formatter must still emit a value so the LLM can
        # reliably group by provider without defensive null checks.
        projects = [
            {"id": "legacy-1", "name": "old-proj", "language": "python"},
        ]
        xml = format_projects(projects)
        assert 'provider="local"' in xml

    def test_empty_provider_string_defaults_to_local(self) -> None:
        # api-gateway ProjectResponse ships provider="local" by default, but
        # defensively handle the empty-string wire case too — betterproto
        # stubs initialise string fields to "" when unset.
        projects = [
            {"id": "p", "name": "n", "provider": "", "canonical_url": "x"},
        ]
        xml = format_projects(projects)
        assert 'provider="local"' in xml


class TestGraphFiltering:
    def test_exclude_tests_default(self) -> None:
        data = {
            "nodes": [
                {"fqn": "uuid::python_package/services.api.src.api_gateway", "node_type": "PythonPackage"},
                {"fqn": "uuid::python_package/tests.unit.test_api", "node_type": "PythonPackage"},
            ],
            "edges": [
                {"source": "uuid::python_package/tests.unit.test_api",
                 "target": "uuid::python_package/services.api.src.api_gateway", "edge_type": "DEPENDS_ON"},
            ],
        }
        xml = format_graph(data, exclude_tests=True)
        assert 'nodes count="1"' in xml
        assert 'edges count="0"' in xml
        assert "test_api" not in xml

    def test_include_tests(self) -> None:
        data = {
            "nodes": [
                {"fqn": "python_package/api_gateway", "node_type": "PythonPackage"},
                {"fqn": "python_package/tests.unit.test_api", "node_type": "PythonPackage"},
            ],
            "edges": [],
        }
        xml = format_graph(data, exclude_tests=False)
        assert 'nodes count="2"' in xml


class TestTheFiltersReadTheSharedTestRule:
    """`exclude_tests` asks `ai_council_shared.testness.is_test_fqn` — the rule the graph is marked by.

    The formatter kept its own copy (a `tests.` or `test_` prefix only), so `find_usages`,
    `explore_entity` and `get_dependency_graph` showed Keycloak's test harness, `__tests__` modules and
    nested `….tests.…` packages as production while the graph, L4, L7 and L9 called them test code.
    """

    _FQNS = [
        "p::java_class/org.keycloak.services.managers.AuthenticationManager",
        "p::java_class/org.keycloak.testsuite.util.OAuthClient",
        "p::java_class/org.keycloak.testframework.realm.RealmBuilder",
        "p::ts_module/ui.src.__tests__.app",
        "p::python_module/services.api_gateway.tests.test_routes",
        "p::python_module/tests.unit.test_api",
        "p::python_class/api_gateway.main.App",
    ]

    def _production(self) -> list[str]:
        kept = [fqn for fqn in self._FQNS if not is_test_fqn(fqn)]
        assert len(kept) == 2, "the fixture holds two production FQNs and each kind of test FQN"
        return kept

    def test_usages_keep_exactly_what_the_shared_rule_calls_production(self) -> None:
        data = {"target_fqn": "pkg.MyClass",
                "usages": [{"fqn": fqn, "name": fqn.rsplit(".", 1)[-1], "edge_type": "CALLS"} for fqn in self._FQNS]}

        xml = format_usages(data, exclude_tests=True)

        assert f'total="{len(self._production())}"' in xml
        for fqn in self._FQNS:
            name = fqn.rsplit(".", 1)[-1]
            assert (f'name="{name}"' in xml) == (fqn in self._production()), name

    def test_graph_and_entity_filters_agree(self) -> None:
        graph = format_graph({"nodes": [{"fqn": fqn, "node_type": "Class"} for fqn in self._FQNS], "edges": []},
                             exclude_tests=True)
        entity = format_entity({"entity": {"fqn": "pkg.MyClass", "name": "MyClass", "node_type": "Class"},
                                "dependents": [{"fqn": fqn, "name": fqn.rsplit(".", 1)[-1], "edge_type": "CALLS"}
                                               for fqn in self._FQNS]},
                               exclude_tests=True)

        assert f'nodes count="{len(self._production())}"' in graph
        assert f'<dependents count="{len(self._production())}">' in entity


class TestUsagesTestFiltering:
    def test_exclude_tests_default(self) -> None:
        data = {
            "target_fqn": "pkg.MyClass",
            "usages": [
                {"fqn": "pkg.consumer.Handler", "name": "Handler", "edge_type": "IMPORTS"},
                {"fqn": "tests.unit.test_handler.TestHandler", "name": "TestHandler", "edge_type": "IMPORTS"},
                {"fqn": "test_integration.TestMyClass", "name": "TestMyClass", "edge_type": "IMPORTS"},
            ],
            "total": 3,
        }
        xml = format_usages(data, exclude_tests=True)
        assert 'total="1"' in xml
        assert 'name="Handler"' in xml
        assert "TestHandler" not in xml
        assert "TestMyClass" not in xml

    def test_include_tests(self) -> None:
        data = {
            "target_fqn": "pkg.MyClass",
            "usages": [
                {"fqn": "pkg.consumer.Handler", "name": "Handler", "edge_type": "IMPORTS"},
                {"fqn": "tests.unit.test_handler.TestHandler", "name": "TestHandler", "edge_type": "IMPORTS"},
            ],
            "total": 2,
        }
        xml = format_usages(data, exclude_tests=False)
        assert 'total="2"' in xml
        assert "TestHandler" in xml


class TestEntityDependentsFiltering:
    def test_exclude_test_dependents(self) -> None:
        data = {
            "entity": {"fqn": "pkg.MyClass", "name": "MyClass", "node_type": "Class"},
            "dependents": [
                {"fqn": "pkg.consumer.Handler", "name": "Handler", "edge_type": "IMPORTS",
                 "file_path": "src/handler.py", "start_line": 10},
                {"fqn": "tests.unit.test_handler.TestHandler", "name": "TestHandler",
                 "edge_type": "IMPORTS"},
                {"fqn": "test_integration.TestMyClass", "name": "TestMyClass",
                 "edge_type": "IMPORTS"},
            ],
        }
        xml = format_entity(data, exclude_tests=True)
        assert '<dependents count="1">' in xml
        assert 'name="Handler"' in xml
        assert "TestHandler" not in xml
        assert "TestMyClass" not in xml

    def test_include_test_dependents(self) -> None:
        data = {
            "entity": {"fqn": "pkg.MyClass", "name": "MyClass", "node_type": "Class"},
            "dependents": [
                {"fqn": "pkg.consumer.Handler", "name": "Handler", "edge_type": "IMPORTS"},
                {"fqn": "tests.unit.test_handler.TestHandler", "name": "TestHandler",
                 "edge_type": "IMPORTS"},
            ],
        }
        xml = format_entity(data, exclude_tests=False)
        assert '<dependents count="2">' in xml
        assert "TestHandler" in xml


class TestEntityWithKnowledge:
    def test_entity_with_knowledge_entries(self) -> None:
        data = {
            "entity": {"fqn": "x", "name": "X", "node_type": "Class"},
            "knowledge": [
                {
                    "fqn": "k1",
                    "type": "decision",
                    "title": "Use Repository Pattern",
                    "content": "We decided to use repository pattern for data access.",
                    "format": "markdown",
                },
                {
                    "fqn": "k2",
                    "type": "note",
                    "title": "Module Notes",
                    "content": "This module handles authentication.",
                    "format": "markdown",
                },
            ],
        }
        xml = format_entity(data)
        assert '<knowledge count="2">' in xml
        assert 'type="decision"' in xml
        assert "<title>Use Repository Pattern</title>" in xml
        # M8: knowledge bodies render as excerpts, not full <content>
        assert "<excerpt>We decided to use repository pattern for data access.</excerpt>" in xml
        assert 'type="note"' in xml
        assert "</knowledge>" in xml

    def test_entity_without_knowledge_says_so_rather_than_going_quiet(self) -> None:
        """Both of these asserted `"knowledge" not in xml` until audit AF-105.

        Silence was the defect, not the contract. `knowledge` also reaches an
        agent through `get_knowledge`, so nothing shown here reads just as
        plausibly as "this tool does not carry knowledge" — and an agent that
        concludes that stops asking. `count="0"` separates the two readings.
        """
        data = {
            "entity": {"fqn": "x", "name": "X", "node_type": "Class"},
        }
        xml = format_entity(data)
        assert '<knowledge count="0" />' in xml

    def test_entity_with_empty_knowledge(self) -> None:
        data = {
            "entity": {"fqn": "x", "name": "X", "node_type": "Class"},
            "knowledge": [],
        }
        xml = format_entity(data)
        assert '<knowledge count="0" />' in xml
        # And it is the EMPTY form, not a populated block with nothing in it.
        assert "<knowledge count=\"0\">" not in xml


class TestFormatCodeSearch:
    def test_basic_results(self) -> None:
        data = {
            "matches": [
                {"file_path": "src/main.py", "line_number": 42, "line_content": "# TODO: fix this"},
                {"file_path": "src/utils.py", "line_number": 10, "line_content": "# TODO: refactor"},
            ],
            "query": "TODO",
            "total": 2,
            "truncated": False,
        }
        xml = format_code_search(data)
        assert '<code_search query="TODO"' in xml
        assert 'total="2"' in xml
        assert 'truncated="false"' in xml
        assert 'path="src/main.py"' in xml
        assert 'line="42"' in xml
        assert "TODO: fix this</match>" in xml
        assert "</code_search>" in xml

    def test_truncated(self) -> None:
        data = {
            "matches": [{"file_path": "a.py", "line_number": 1, "line_content": "x"}],
            "query": "x",
            "total": 1,
            "truncated": True,
        }
        xml = format_code_search(data)
        assert 'truncated="true"' in xml

    def test_truncation_reason_surfaced(self) -> None:
        # Without ``truncation_reason`` the caller cannot tell "limit
        # reached, raise it" from "search bailed out because the
        # project was too large" — the formatter must pass it through.
        data = {
            "matches": [{"file_path": "a.py", "line_number": 1, "line_content": "x"}],
            "query": "x",
            "total": 1,
            "truncated": True,
            "truncation_reason": "max_files",
        }
        xml = format_code_search(data)
        assert 'truncated="true"' in xml
        assert 'truncation_reason="max_files"' in xml

    def test_truncation_reason_omitted_when_completed(self) -> None:
        data = {"matches": [], "query": "x", "total": 0, "truncated": False, "truncation_reason": ""}
        xml = format_code_search(data)
        assert "truncation_reason" not in xml

    def test_empty_results(self) -> None:
        data = {"matches": [], "query": "nonexistent", "total": 0, "truncated": False}
        xml = format_code_search(data)
        assert 'total="0"' in xml
        assert "</code_search>" in xml

    def test_escapes_special_chars(self) -> None:
        data = {
            "matches": [
                {"file_path": "a.py", "line_number": 1, "line_content": "x < 5 && y > 3"},
            ],
            "query": "<",
            "total": 1,
        }
        xml = format_code_search(data)
        assert "&lt;" in xml
        assert "&amp;" in xml

    def test_groups_matches_by_file(self) -> None:
        data = {
            "matches": [
                {"file_path": "src/main.py", "line_number": 1, "line_content": "a"},
                {"file_path": "src/main.py", "line_number": 9, "line_content": "b"},
                {"file_path": "src/utils.py", "line_number": 3, "line_content": "c"},
            ],
            "query": "x",
            "total": 3,
            "truncated": False,
        }
        xml = format_code_search(data)
        assert xml.count("<file ") == 2
        assert '<file path="src/main.py" matches="2">' in xml
        assert '<file path="src/utils.py" matches="1">' in xml
        assert xml.count("</file>") == 2

    def test_capped_file_annotated_with_total(self) -> None:
        data = {
            "matches": [
                {"file_path": "src/noisy.py", "line_number": 1, "line_content": "hit"},
                {"file_path": "src/noisy.py", "line_number": 2, "line_content": "hit"},
            ],
            "query": "hit",
            "total": 2,
            "truncated": False,
            "capped_files": [
                {"file_path": "src/noisy.py", "total_matches": 37, "shown_matches": 2},
            ],
        }
        xml = format_code_search(data)
        assert '<file path="src/noisy.py" matches="2" total="37">' in xml

    def test_context_lines_rendered(self) -> None:
        # Context used to be fetched from the server and silently dropped
        # by the formatter — this pins that it is actually rendered, with
        # the matched line marked among its neighbours.
        data = {
            "matches": [
                {
                    "file_path": "a.py",
                    "line_number": 42,
                    "line_content": "# TODO: fix",
                    "context": ["41: prev line", "43: next line"],
                },
            ],
            "query": "TODO",
            "total": 1,
            "truncated": False,
        }
        xml = format_code_search(data)
        assert "41: prev line" in xml
        assert "&gt; 42: # TODO: fix" in xml
        assert "43: next line" in xml
        # Ordering: prev < match < next.
        assert xml.index("41: prev") < xml.index("42: # TODO") < xml.index("43: next")



class TestFormatProjectsRepoComposition:
    """ADR-046 (M7.1): the project element carries its repo composition."""

    def test_repos_attribute_lists_name_and_provider(self) -> None:
        xml = format_projects([
            {
                "id": "p-1", "name": "shop", "provider": "gitlab",
                "canonical_url": "https://gl/x.git",
                "repositories": [
                    {"name": "api", "provider": "gitlab"},
                    {"name": "web", "provider": "local"},
                ],
            },
        ])
        assert 'repos="api(gitlab), web(local)"' in xml

    def test_zero_repo_project_says_none(self) -> None:
        xml = format_projects([
            {"id": "p-2", "name": "kb", "provider": "local",
             "canonical_url": "local://p-2", "repositories": []},
        ])
        assert 'repos="none"' in xml

    def test_legacy_response_without_field_omits_attribute(self) -> None:
        xml = format_projects([
            {"id": "p-3", "name": "old", "provider": "local",
             "canonical_url": "local://p-3"},
        ])
        assert "repos=" not in xml
