"""Package dependency lookups accept the FQN the MCP graph prints (7af9a279)."""

from xml.etree import ElementTree

from graph_service.domain.graph_view import get_project_graph
from graph_service.repository import Neo4jRepository
from mcp_server.tools.formatters import format_graph

from tests.integration.test_every_query_rpc_site_plans_past_the_guard_neo4j import (  # noqa: PLC2701
    graph_repo,  # noqa: F401 — pytest fixture
)

PROJECT = "11111111-2222-4333-8444-555555555555"
PACKAGE = f"{PROJECT}::python_package/repo.services.api-gateway.src.api_gateway"
TEST_PACKAGE = f"{PROJECT}::python_package/repo.tests.unit.api_gateway"
DEPENDENCY = f"{PROJECT}::python_package/repo.packages.shared.src.shared"


async def test_package_graph_accepts_copied_and_bare_names(
    graph_repo: Neo4jRepository,  # noqa: F811
) -> None:
    await graph_repo.query(
        "CREATE (p:Entity:PythonPackage:CodePackage {project_id:$pid, fqn:$package}) "
        "CREATE (d:Entity:PythonPackage:CodePackage {project_id:$pid, fqn:$dependency}) "
        "CREATE (t:Entity:PythonPackage:CodePackage {project_id:$pid, fqn:$test, is_test:'true'}) "
        "CREATE (p)-[:DEPENDS_ON]->(d), (t)-[:DEPENDS_ON]->(p)",
        pid=PROJECT, package=PACKAGE, dependency=DEPENDENCY, test=TEST_PACKAGE,
    )
    canonical = await get_project_graph(graph_repo, PROJECT, start_fqn=PACKAGE, depth=1)
    [edge] = canonical["edges"]
    assert (edge["source"], edge["target"], edge["edge_type"]) == (PACKAGE, DEPENDENCY, "DEPENDS_ON")
    rendered = ElementTree.fromstring(format_graph(canonical, level="package", depth=1))
    [rendered_edge] = rendered.findall("./edges/edge")
    printed_fqn = rendered_edge.attrib["source"]
    assert printed_fqn == "python_package/repo.api_gateway"

    for start_fqn in (printed_fqn, "api_gateway"):
        focused = await get_project_graph(graph_repo, PROJECT, start_fqn=start_fqn, depth=1)
        assert focused["start_fqn"] == PACKAGE
        assert focused["edges"] == [edge]

    test_focus = await get_project_graph(
        graph_repo, PROJECT, start_fqn=TEST_PACKAGE, depth=1, include_tests=True,
    )
    assert [edge["source"] for edge in test_focus["edges"]] == [TEST_PACKAGE]

    await graph_repo.query(
        "CREATE (:Entity:PythonPackage:CodePackage {project_id:$pid, fqn:$fqn})",
        pid=PROJECT, fqn=f"{PROJECT}::python_package/repo.other.api_gateway",
    )
    ambiguous = await get_project_graph(graph_repo, PROJECT, start_fqn="api_gateway", depth=1)
    assert ambiguous["nodes"] == ambiguous["edges"] == []
