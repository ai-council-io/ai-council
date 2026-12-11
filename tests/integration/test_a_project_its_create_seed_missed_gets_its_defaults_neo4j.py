"""A project the create-time seed never reached is found and seeded, against a real Neo4j
(ADR-048, amendment 2026-10-15).

The gateway seeds a new project's default conventions best-effort. When graph-service cannot take
that call — restarting, or its breaker open at the gateway — the project used to stay without a
single rule until graph-service next started, which on an installation can be weeks. Every minute
graph-service now lists the live projects, reads in ONE statement which of them lack a default
(`conventions.projects_missing_defaults`), and seeds those.

What grows: the projects of an installation (`PROJECTS_LARGEST`) times the defaults of the set.

WHAT TURNS IT RED: a check that names a project the real seed has completed, or one whose default
an operator deleted (a soft delete keeps the node, and seeding it back would undo the operator); a
check that misses a project with no rules, or one with a single default gone; the projects read one
statement each; a pass that seeds a project nothing is missing from.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, patch

import graph_service.main as main_mod
import pytest
import pytest_asyncio
from ai_council_shared.default_conventions import load_default_conventions
from graph_service.domain import conventions
from graph_service.domain.conventions import (
    PROJECTS_MISSING_DEFAULTS_CYPHER,
    _convention_fqn,
    delete_convention,
    projects_missing_defaults,
    seed_default_conventions,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import HEADROOM, PROJECTS_LARGEST

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

#: Seconds for one reconcile pass over ten times the largest installation, seeding the projects that
#: lack something. Taken well inside on a development machine (2026-10-15); a pass that seeds every
#: project, or reads them one statement each, does not end in it.
PASS_BOUND_S = 30

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def test_a_project_the_real_seed_completed_lacks_nothing(graph: Neo4jRepository) -> None:
    await seed_default_conventions(graph, "p-seeded")
    assert await projects_missing_defaults(graph, ["p-seeded"]) == []


async def test_a_project_with_no_rules_lacks_its_defaults(graph: Neo4jRepository) -> None:
    await seed_default_conventions(graph, "p-seeded")
    assert await projects_missing_defaults(graph, ["p-seeded", "p-bare"]) == ["p-bare"]


async def test_a_project_with_one_default_gone_lacks_it_until_the_seed_puts_it_back(
    graph: Neo4jRepository,
) -> None:
    await seed_default_conventions(graph, "p-one-gone")
    gone = _convention_fqn("p-one-gone", load_default_conventions()[-1].name)
    await graph.query("MATCH (c:Convention {fqn: $fqn}) DETACH DELETE c", fqn=gone)

    assert await projects_missing_defaults(graph, ["p-one-gone"]) == ["p-one-gone"]
    result = await seed_default_conventions(graph, "p-one-gone")
    assert result["created"] == 1
    assert await projects_missing_defaults(graph, ["p-one-gone"]) == []


async def test_a_default_the_operator_deleted_is_not_missing(graph: Neo4jRepository) -> None:
    """A deleted default keeps its node: the seed's MERGE matches it and leaves it deleted, so the
    check must not call it missing either — or every pass would ask for a seed that changes nothing."""
    await seed_default_conventions(graph, "p-deleted")
    fqn = _convention_fqn("p-deleted", load_default_conventions()[0].name)
    deleted = await delete_convention(graph, "p-deleted", fqn)
    assert deleted.get("deleted") is True

    assert await projects_missing_defaults(graph, ["p-deleted"]) == []


async def test_ten_times_the_largest_installation_is_read_in_one_statement_and_only_the_bare_is_seeded(
    graph: Neo4jRepository, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``PROJECTS_LARGEST`` x ``HEADROOM`` live projects, every tenth missing its rules — one with none
    at all, the rest with one default gone: one pass reads them in one statement and seeds exactly
    the ones missing something."""
    count = HEADROOM * PROJECTS_LARGEST
    pids = [f"p-{i:04d}" for i in range(count)]
    defaults = load_default_conventions()
    bare = pids[::10]
    # Every other project carries a node at each address the real seed writes (`_convention_fqn`).
    rows = [
        {"fqn": _convention_fqn(pid, dc.name), "pid": pid}
        for pid in pids if pid not in bare for dc in defaults
    ]
    rows += [
        {"fqn": _convention_fqn(pid, dc.name), "pid": pid}
        for pid in bare[1:] for dc in defaults[1:]
    ]
    await graph.query(
        "UNWIND $rows AS row CREATE (:Convention:Entity {fqn: row.fqn, project_id: row.pid, "
        "name: 'stand-in', enabled: 'true', scope: 'project'})",
        rows=rows,
    )
    monkeypatch.setattr(main_mod, "_list_all_project_ids", AsyncMock(return_value=pids))
    asked: list[str] = []
    real_query = graph.query

    async def counting(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        asked.append(cypher)
        return await real_query(cypher, **params)

    graph.query = counting  # type: ignore[method-assign]
    seed = AsyncMock(wraps=conventions.seed_default_conventions)
    monkeypatch.setattr(conventions, "seed_default_conventions", seed)
    started = time.monotonic()
    seeded = await main_mod._reconcile_default_conventions(graph)  # noqa: SLF001
    took = time.monotonic() - started
    graph.query = real_query  # type: ignore[method-assign]

    print(f"\n{count} projects reconciled in {took:.1f} s, {len(seeded)} seeded")  # noqa: T201
    assert asked.count(PROJECTS_MISSING_DEFAULTS_CYPHER) == 1, "the projects were read one at a time"
    assert sorted(seeded) == bare
    assert sorted(call.args[1] for call in seed.await_args_list) == bare, "a complete project was seeded"
    assert await projects_missing_defaults(graph, pids) == []
    assert took < PASS_BOUND_S
