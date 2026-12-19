"""E2E: brief_me_on 1-hop dependencies against a REAL Neo4j.

This is the only test that can actually catch the empty-dependencies bug the
mock-based unit tests structurally cannot: the defect lived in the Cypher and
the graph topology, not in Python parsing. A fake ``graph.query`` that returns
canned records by substring match never executes the Cypher, so it can neither
reproduce nor prevent it.

Here the FULL rag-service path runs — ``BriefingHandler.brief()`` →
``_resolve_target`` → ``_fetch_dependencies`` / ``_fetch_dependents`` → real
Cypher → real Neo4j. The only mocked seams are the genuine externals that are
NOT part of this bug: the gRPC transport (``create_stub``, the one seam enforcement opens its
stubs through since 2026-08-19), the vector-service ``search`` (similar implementations), and
graph-service's rule and knowledge RPCs — ``get_entity_conventions`` and
``get_knowledge_for_briefing`` (the brief's knowledge moved behind that RPC, ADR-061 B2.4.c.2).
Everything that touches the graph through ``query`` goes to a live Neo4j container, and so does
the path: the brief reads a file path through graph-service's ``ResolveFilePaths`` (ADR-186), which
here is graph-service's own servicer on the same container. The graph is written in the FQNs the
product writes (`FQN`, ``<project>::file/<repository>/<path>``); a seed of bare ``file/p/…``
names, which no analysis produces, is what let this file keep passing a resolver that no longer
existed.

The bug: a file-path brief resolves to a physical ``:File`` node, which carries
no dependency edges — they hang off the ``:CodeModule`` mapped to the file via
``MAPPED_TO``, and modules relate via ``IMPORTS`` (packages via ``DEPENDS_ON``).
The old Cypher matched only ``(:File)-[:DEPENDS_ON]->`` and returned nothing for
every file target.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import QueryResponse
from ai_council_shared.fqn import FQN
from graph_service.domain.claim_delivery import briefing_payload
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from rag_service.enforcement import _DEPENDENCIES_CYPHER, BriefingHandler

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

_PID = "p-brief-e2e"
#: The repository the seeded files live in — the first segment of every stored path.
_REPO = "p"
_CLONE_FILE = str(FQN.for_file(_PID, f"{_REPO}/app/clone.py"))
_ORPHAN_FILE = str(FQN.for_file(_PID, f"{_REPO}/app/orphan.py"))


def _module(name: str) -> str:
    return str(FQN(project_id=_PID, layer="python_module", path=name))


def _package(name: str) -> str:
    return str(FQN.for_python_package(_PID, name))


# ---------------------------------------------------------------------------
# Fakes mirroring graph-service / vector-service contracts
# ---------------------------------------------------------------------------

@dataclass
class _FakeDomainJsonResponse:
    json_payload: str = "[]"


class _Neo4jBackedGraphStub:
    """GraphServiceStub whose ``.query`` executes against a REAL Neo4j driver, and whose
    ``resolve_file_paths`` is graph-service's own servicer on it.

    The rule and knowledge RPCs used by ``brief`` return empty payloads — they are not part of
    the dependency bug under test.
    """

    def __init__(self, driver: AsyncDriver) -> None:
        self._driver = driver
        self._graph_service = GraphServiceImpl(repository=Neo4jRepository(driver=driver))

    async def resolve_file_paths(self, req: Any, **_kw: Any) -> Any:  # noqa: ANN401
        async def _roots(*_a: Any, **_k: Any) -> tuple[str, ...]:  # noqa: ANN401
            return (_REPO,)

        with (
            patch("graph_service.domain.repo_roots.repo_roots", _roots),
            patch("graph_service.repository.settings") as graph_settings,
        ):
            graph_settings.neo4j_database = "neo4j"
            return await self._graph_service.resolve_file_paths(req)

    async def query(self, req: Any, **_kw: Any) -> QueryResponse:  # noqa: ANN401
        # graph-service's own handler on the real driver: its guards, its access mode and the
        # reply codec every reader reads (ADR-218).
        with patch("graph_service.repository.settings") as graph_settings:
            graph_settings.neo4j_database = "neo4j"
            return await self._graph_service.query(req)

    async def get_entity_conventions(self, *_a: Any, **_kw: Any) -> _FakeDomainJsonResponse:
        return _FakeDomainJsonResponse(json_payload="[]")

    async def get_knowledge_for_briefing(self, *_a: Any, **_kw: Any) -> _FakeDomainJsonResponse:
        return _FakeDomainJsonResponse(json_payload=json.dumps(briefing_payload([], [])))


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def neo4j_driver(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[AsyncDriver, None]:
    """Async driver on the shared Neo4j container, clean keyspace per test."""
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    async with driver.session() as s:
        await s.run("MATCH (n) DETACH DELETE n")
    try:
        yield driver
    finally:
        async with driver.session() as s:
            await s.run("MATCH (n) DETACH DELETE n")
        await driver.close()


async def _seed(driver: AsyncDriver, cypher: LiteralString) -> None:
    async with driver.session() as s:
        await s.run(cypher, {
            "pid": _PID, "clone_file": _CLONE_FILE, "orphan_file": _ORPHAN_FILE,
            "clone_path": f"{_REPO}/app/clone.py", "orphan_path": f"{_REPO}/app/orphan.py",
            "clone": _module("clone"), "git_http": _module("git_http"),
            "sonarqube_scan": _module("sonarqube_scan"), "test_clone": _module("test_clone"),
            "pkg_a": _package("pkg_a"), "pkg_b": _package("pkg_b"),
        })


async def _run_brief(driver: AsyncDriver, target: str) -> dict[str, Any]:
    """Drive the real BriefingHandler.brief() with only externals mocked."""
    handler = BriefingHandler()
    vec_stub = AsyncMock()
    vec_stub.search = AsyncMock(return_value=SimpleNamespace(results=[]))

    stubs: dict[str, Any] = {
        "GraphServiceStub": _Neo4jBackedGraphStub(driver),
        "VectorServiceStub": vec_stub,
    }

    def create_stub(stub_cls: type, _host: str, **_kw: Any) -> tuple[Any, AsyncMock]:
        return stubs[stub_cls.__name__], AsyncMock()

    with (
        patch("rag_service.enforcement.create_stub", side_effect=create_stub),
        patch("rag_service.enforcement.close_channel_safely", AsyncMock()),
    ):
        return await handler.brief(_PID, target, scope="explore")


def _dep_fqns(result: dict[str, Any], relationship: str) -> set[str]:
    return {
        d["fqn"]
        for d in result["dependencies"]
        if d.get("relationship") == relationship
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

@pytest.mark.integration
class TestBriefDependenciesE2E:
    @pytest_asyncio.fixture(autouse=True)
    async def _seed_graph(self, neo4j_driver: AsyncDriver) -> None:
        # Physical file + its Python module (mapped) + neighbours.
        #   clone (module) --IMPORTS--> git_http           (dependency)
        #   sonarqube_scan --IMPORTS--> clone              (dependent)
        #   test_clone     --IMPORTS--> clone   is_test    (dependent, filtered)
        #   pkg_a          --DEPENDS_ON--> pkg_b           (package-level dep)
        await _seed(
            neo4j_driver,
            """
            CREATE (f:File:Entity {project_id:$pid,
                fqn:$clone_file, path:$clone_path, name:'clone.py'})
            CREATE (clone:PythonModule:CodeModule:Entity {project_id:$pid,
                fqn:$clone, name:'clone'})
            CREATE (git:PythonModule:CodeModule:Entity {project_id:$pid,
                fqn:$git_http, name:'git_http'})
            CREATE (sonar:PythonModule:CodeModule:Entity {project_id:$pid,
                fqn:$sonarqube_scan, name:'sonarqube_scan'})
            CREATE (tst:PythonModule:CodeModule:Entity {project_id:$pid,
                fqn:$test_clone, name:'test_clone', is_test:'true'})
            CREATE (pkgA:PythonPackage:CodePackage:Entity {project_id:$pid,
                fqn:$pkg_a, name:'pkg_a'})
            CREATE (pkgB:PythonPackage:CodePackage:Entity {project_id:$pid,
                fqn:$pkg_b, name:'pkg_b'})
            CREATE (clone)-[:MAPPED_TO]->(f)
            CREATE (clone)-[:IMPORTS]->(git)
            CREATE (sonar)-[:IMPORTS]->(clone)
            CREATE (tst)-[:IMPORTS]->(clone)
            CREATE (pkgA)-[:DEPENDS_ON]->(pkgB)
            """,
        )

    @pytest.mark.asyncio
    async def test_file_target_surfaces_module_imports(
        self, neo4j_driver: AsyncDriver,
    ) -> None:
        """The core bug: a file path resolves to :File, and 1-hop deps must be
        read from the mapped :CodeModule's IMPORTS edges (not the File's)."""
        result = await _run_brief(neo4j_driver, "app/clone.py")

        assert (result["target_type"], result["target_fqn"]) == ("File", _CLONE_FILE)
        assert _dep_fqns(result, "depends_on") == {_module("git_http")}
        assert _dep_fqns(result, "depended_by") == {_module("sonarqube_scan")}

    @pytest.mark.asyncio
    async def test_file_target_excludes_test_dependents(
        self, neo4j_driver: AsyncDriver,
    ) -> None:
        """test_clone imports clone but is is_test → must not appear as dependent
        (matches explore_entity / graph-service default)."""
        result = await _run_brief(neo4j_driver, "app/clone.py")
        all_fqns = {d["fqn"] for d in result["dependencies"]}
        assert _module("test_clone") not in all_fqns

    @pytest.mark.asyncio
    async def test_module_target_surfaces_imports_directly(
        self, neo4j_driver: AsyncDriver,
    ) -> None:
        """A module target (non-File) reads its own IMPORTS — proves the edge set
        was broadened beyond DEPENDS_ON (module deps are IMPORTS)."""
        result = await _run_brief(neo4j_driver, "python_module/clone")

        assert result["target_type"] == "PythonModule"
        assert _dep_fqns(result, "depends_on") == {_module("git_http")}
        assert _dep_fqns(result, "depended_by") == {_module("sonarqube_scan")}

    @pytest.mark.asyncio
    async def test_package_target_surfaces_depends_on(
        self, neo4j_driver: AsyncDriver,
    ) -> None:
        """A package target reads DEPENDS_ON — proves the non-File branch of the
        Cypher is preserved for package-level aggregated deps."""
        result = await _run_brief(neo4j_driver, "python_package/pkg_a")

        assert result["target_type"] == "PythonPackage"
        assert _dep_fqns(result, "depends_on") == {_package("pkg_b")}

    @pytest.mark.asyncio
    async def test_file_without_mapped_module_is_empty_not_error(
        self, neo4j_driver: AsyncDriver,
    ) -> None:
        """A File with no MAPPED_TO module yields empty deps gracefully."""
        await _seed(
            neo4j_driver,
            "CREATE (:File:Entity {project_id:$pid, "
            "fqn:$orphan_file, path:$orphan_path, name:'orphan.py'})",
        )
        result = await _run_brief(neo4j_driver, "app/orphan.py")

        assert (result["target_type"], result["target_fqn"]) == ("File", _ORPHAN_FILE)
        assert result["dependencies"] == []

    @pytest.mark.asyncio
    async def test_old_cypher_pattern_proves_the_bug(
        self, neo4j_driver: AsyncDriver,
    ) -> None:
        """RED anchor: the pre-fix pattern ``(:File)-[:DEPENDS_ON]->`` returns
        nothing for the file, documenting exactly why deps were always empty —
        while the shipped Cypher returns the real imports on the same graph."""
        async with neo4j_driver.session() as s:
            old = await s.run(
                "MATCH (n:File {fqn:$fqn, project_id:$pid})"
                "-[:DEPENDS_ON]->(d) RETURN d.fqn AS fqn",
                {"pid": _PID, "fqn": _CLONE_FILE},
            )
            old_rows = [r["fqn"] async for r in old]

            # Trusted module constant, not user input — the LiteralString guard
            # exists precisely for this case.
            new = await s.run(
                cast("LiteralString", _DEPENDENCIES_CYPHER),
                {"pid": _PID, "fqn": _CLONE_FILE},
            )
            new_rows = [r["fqn"] async for r in new]

        assert old_rows == []                       # the bug
        assert new_rows == [_module("git_http")]  # the fix
