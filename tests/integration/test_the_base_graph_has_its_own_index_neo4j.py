"""The knowledge pattern count reads the BASE graph through an index that holds only the base.

Measured 2026-09-29 on the stand: 3.51 million ``:Entity`` nodes, 2.95 million of them branch
overlay copies (``<pid>::overlay/branch/…``), all in one TEXT index. ``CONTAINS 'mcp'`` walked
217 157 index entries to find the 3 487 of the base, and one pattern count cost up to 4.4 s — so
a knowledge rebind covered 184 of 1 949 entries inside its 100 s budget. Only the base can ever
be counted (the count is scoped to a base ``project_id``), so the overlays were pure cost.

``:BaseEntity`` marks a node of a base graph at the moment it is written, and
``idx_fqn_text_base`` indexes only those. What is pinned here, against a real Neo4j:

* the production writers mark a base node and leave an overlay copy of the same file alone;
* the startup migration marks what was written before the label existed, and only that;
* the count and link queries plan a ``NodeIndexContainsScan`` on the BASE index;
* the count answers exactly what the old ``:Entity`` count answered, overlays present.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.overlays import OVERLAY_MARK
from ai_council_shared.pattern_matching import mandatory_literal, normalize_pattern_for_match
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "22222222-2222-2222-2222-222222222222"
OVERLAY = f"{PID}{OVERLAY_MARK}branch/repo-1/feature-x"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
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


def _file(scope: str, path: str) -> dict[str, object]:
    return {
        "fqn": f"{scope}::file/repo/{path}",
        "properties": {"project_id": scope, "path": path, "name": path.rsplit("/", 1)[-1]},
    }


async def _labels(repo: Neo4jRepository, fqn: str) -> set[str]:
    rows = await repo.query("MATCH (n {fqn: $fqn}) RETURN labels(n) AS labels", fqn=fqn)
    assert rows, f"{fqn} was not written"
    return set(rows[0]["labels"])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_writers_mark_the_base_and_leave_an_overlay_alone(
    graph_repo: Neo4jRepository,
) -> None:
    await graph_repo.batch_upsert("File", [_file(PID, "svc/mcp_tools.py"), _file(OVERLAY, "svc/mcp_tools.py")])
    await graph_repo.upsert_node("File", f"{PID}::file/repo/one.py", {"project_id": PID})
    await graph_repo.upsert_node("File", f"{OVERLAY}::file/repo/one.py", {"project_id": OVERLAY})
    created = await graph_repo.create_node_if_absent(
        "File", f"{PID}::file/repo/two.py", {"project_id": PID},
    )
    assert created

    assert "BaseEntity" in await _labels(graph_repo, f"{PID}::file/repo/svc/mcp_tools.py")
    assert "BaseEntity" in await _labels(graph_repo, f"{PID}::file/repo/one.py")
    assert "BaseEntity" in await _labels(graph_repo, f"{PID}::file/repo/two.py")
    assert "BaseEntity" not in await _labels(graph_repo, f"{OVERLAY}::file/repo/svc/mcp_tools.py")
    assert "BaseEntity" not in await _labels(graph_repo, f"{OVERLAY}::file/repo/one.py")


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_startup_migration_marks_what_came_before_and_only_that(
    graph_repo: Neo4jRepository,
) -> None:
    # Written the way every node was written before the label existed.
    await graph_repo.query(
        "CREATE (:Entity:File {fqn: $b, project_id: $pid}), "
        "(:Entity:File {fqn: $o, project_id: $ov}), (:Entity:Thing {fqn: 'global'})",
        b=f"{PID}::file/repo/legacy.py", o=f"{OVERLAY}::file/repo/legacy.py", pid=PID, ov=OVERLAY,
    )

    await graph_repo._ensure_indexes()  # noqa: SLF001 — the product's own startup path

    assert "BaseEntity" in await _labels(graph_repo, f"{PID}::file/repo/legacy.py")
    assert "BaseEntity" not in await _labels(graph_repo, f"{OVERLAY}::file/repo/legacy.py")
    assert "BaseEntity" not in await _labels(graph_repo, "global"), "no project: not a base graph"
    marked = await graph_repo.migrate_base_entity_label()
    assert marked == 0, "a second start finds nothing left to mark"


async def _plan(repo: Neo4jRepository, cypher: str, **params: object) -> tuple[set[str], str]:
    """Operator names in the plan, and the whole plan as text for the index it names.

    The index an operator reads is in its arguments, whose key names differ between Neo4j
    versions — so the name is looked for in the plan's full text rather than under one key.
    """
    driver = repo._driver  # noqa: SLF001
    assert driver is not None
    async with driver.session(database="neo4j") as session:
        summary = await (await session.run(f"EXPLAIN {cypher}", **params)).consume()  # type: ignore[arg-type]
    names: set[str] = set()

    def walk(plan: object) -> None:
        if isinstance(plan, dict):
            op = plan.get("operatorType")
            if isinstance(op, str):
                names.add(op.split("@")[0])
            for child in plan.get("children") or []:
                walk(child)

    walk(summary.plan)
    return names, str(summary.plan)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_the_count_reads_the_base_index_and_answers_as_before(
    graph_repo: Neo4jRepository,
) -> None:
    base = [_file(PID, f"pkg/mcp_mod{i}.py") for i in range(40)] + [_file(PID, "pkg/other.py")]
    overlay = [_file(OVERLAY, f"pkg/mcp_mod{i}.py") for i in range(40)]
    await graph_repo.batch_upsert("File", base)
    await graph_repo.batch_upsert("File", overlay)
    await graph_repo._ensure_indexes()  # noqa: SLF001
    await graph_repo.query("CALL db.awaitIndexes(60000)")
    await graph_repo.query("CALL db.prepareForReplanning()")

    regex = normalize_pattern_for_match("mcp_mod")
    assert regex is not None
    lit = mandatory_literal(regex) or ""
    assert lit, "the fixture pattern must carry a literal, or the plan below proves nothing"

    ops, text = await _plan(
        graph_repo, knowledge_counting._COUNT_MATCHES_CYPHER, pid=PID, regexes=[regex], lits=[lit],
    )
    assert "NodeIndexContainsScan" in ops, sorted(ops)
    assert "BaseEntity" in text and "n:Entity(fqn)" not in text, text

    counted = await graph_repo.query(knowledge_counting._COUNT_MATCHES_CYPHER, pid=PID, regexes=[regex], lits=[lit])
    old = await graph_repo.query(
        "MATCH (n:Entity {project_id: $pid}) WHERE n.fqn =~ $rx RETURN count(n) AS cnt",
        pid=PID, rx=regex,
    )
    assert counted[0]["cnt"] == old[0]["cnt"] == 40, "the overlay copies were never the answer"
