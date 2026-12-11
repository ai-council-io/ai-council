"""Integration tests: unit-scoped external-findings cleanup against real Neo4j.

The unit tests in ``tests/unit/test_analysis_worker/test_external_findings.py``
assert the cleanup's parameters through a mocked graph stub — the Cypher
predicate itself never executes there. The predicate's PREVIOUS version was the
multi-repo wipe bug (each per-repo pull erased every sibling repo's findings),
so the scoping expression is exactly the kind of code that must run for real:
these tests execute the exact production Cypher strings from
``analysis_worker.external_findings`` through the real repository and assert
which nodes survive an "api"-unit pull.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING

import pytest
from analysis_worker.external_findings import (
    _CLEANUP_CYPHER,
    _OLD_FINDING_FQNS_CYPHER,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    yield repo
    event_loop.run_until_complete(repo.close())


@pytest.fixture(autouse=True)
def _clean_neo4j(
    graph_repo: Neo4jRepository,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[None, None, None]:
    yield
    event_loop.run_until_complete(
        graph_repo.query("MATCH (n) DETACH DELETE n"),
    )


def _params(unit: str, known_units: list[str]) -> dict[str, str]:
    # The production path sends parameters through the graph Query RPC, whose
    # proto is map<string, string> — mirror that: strings only, newline-join.
    return {
        "pid": "proj1",
        "source": "sonarqube",
        "unit": unit,
        "known_units": "\n".join(known_units),
    }


async def _seed(graph_repo: Neo4jRepository) -> None:
    """One project, one source, nodes across every scoping class."""
    rows = [
        # (label, fqn, scan_unit or None, project_id, source)
        ("Finding", "proj1::finding/sonarqube/api/0", "api", "proj1", "sonarqube"),
        ("Finding", "proj1::finding/sonarqube/web/0", "web", "proj1", "sonarqube"),
        # A unit whose repo was removed from the project this run.
        ("Finding", "proj1::finding/sonarqube/gone/0", "gone", "proj1", "sonarqube"),
        # Legacy unit-less scheme (pre-fix node).
        ("Finding", "proj1::finding/sonarqube/0", None, "proj1", "sonarqube"),
        # Prefix trap: exact matching must not conflate api / api-gateway.
        ("Finding", "proj1::finding/sonarqube/api-gateway/0", "api-gateway",
         "proj1", "sonarqube"),
        ("Measure", "proj1::measure/sonarqube/api/0", "api", "proj1", "sonarqube"),
        ("Measure", "proj1::measure/sonarqube/web/0", "web", "proj1", "sonarqube"),
        # Another SOURCE and another PROJECT must never be touched.
        ("Finding", "proj1::finding/semgrep/0", None, "proj1", "semgrep"),
        ("Finding", "proj2::finding/sonarqube/api/0", "api", "proj2", "sonarqube"),
    ]
    for label, fqn, scan_unit, pid, source in rows:
        properties: dict[str, object] = {"project_id": pid, "source": source}
        if scan_unit is not None:
            properties["scan_unit"] = scan_unit
        await graph_repo.upsert_node(label=label, fqn=fqn, properties=properties)


async def _fqns(graph_repo: Neo4jRepository) -> set[str]:
    rows = await graph_repo.query(
        "MATCH (n) WHERE n:Finding OR n:Measure RETURN n.fqn AS fqn")
    return {row["fqn"] for row in rows}


@pytest.mark.integration
class TestUnitScopedCleanupNeo4j:
    def test_api_unit_pull_replaces_own_unit_and_prunes_dead_units(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """An 'api' pull with known units {api, api-gateway, web} deletes its
        own nodes (replace), the removed unit, and the legacy scheme — and
        keeps siblings, other sources, and other projects untouched."""

        async def _run() -> set[str]:
            await _seed(graph_repo)
            await graph_repo.query(
                _CLEANUP_CYPHER,
                **_params("api", ["api", "api-gateway", "web"]),
            )
            return await _fqns(graph_repo)

        survivors = event_loop.run_until_complete(_run())
        assert survivors == {
            "proj1::finding/sonarqube/web/0",         # sibling unit kept
            "proj1::finding/sonarqube/api-gateway/0", # exact match, no prefix bleed
            "proj1::measure/sonarqube/web/0",
            "proj1::finding/semgrep/0",               # other source kept
            "proj2::finding/sonarqube/api/0",         # other project kept
        }

    def test_legacy_call_shape_replaces_the_whole_source(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """unit='' + known_units=[''] must be byte-identical to the pre-fix
        full-source replace: every sonarqube node of the project goes."""

        async def _run() -> set[str]:
            await _seed(graph_repo)
            await graph_repo.query(_CLEANUP_CYPHER, **_params("", [""]))
            return await _fqns(graph_repo)

        survivors = event_loop.run_until_complete(_run())
        assert survivors == {
            "proj1::finding/semgrep/0",
            "proj2::finding/sonarqube/api/0",
        }

    def test_vector_fqn_query_selects_exactly_the_deleted_findings(
        self,
        graph_repo: Neo4jRepository,
        event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The vector-cleanup feed shares the scope predicate with the graph
        cleanup: the FQNs it returns are precisely the Finding nodes the
        cleanup would delete (Measures are not vectorized)."""

        async def _run() -> set[str]:
            await _seed(graph_repo)
            # One page holds them all (`_OLD_FINDINGS_PAGE_ROWS`), so the first page is the whole answer.
            rows = await graph_repo.query(
                _OLD_FINDING_FQNS_CYPHER,
                after="",
                **_params("api", ["api", "api-gateway", "web"]),
            )
            return {row["fqn"] for row in rows}

        fetched = event_loop.run_until_complete(_run())
        assert fetched == {
            "proj1::finding/sonarqube/api/0",   # own unit (replace)
            "proj1::finding/sonarqube/gone/0",  # removed unit (prune)
            "proj1::finding/sonarqube/0",       # legacy scheme (migrate)
        }
