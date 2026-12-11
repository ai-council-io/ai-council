"""The BaseEntity pass holds the start only on a store where no node carries the mark, on a real Neo4j (KR-63).

`Neo4jRepository.connect` asks the label counter (`repository._BASE_MARKS_HELD`) before the gRPC server
starts. On a store where nothing carries ``:BaseEntity`` — the first start after an upgrade from a version
before the mark — `migrate_base_entity_label` runs there, so the readers of the mark never answer over a
store with no marked base node. On any other store the start sends no pass; the same pass runs
on an operator's request (`python -m graph_service.mark_base`), saying with a WARNING what it had to mark.

Pinned here against Neo4j's own answers:

* the upgrade arm — every base node is marked by `connect()` alone, an overlay copy is not;
* the ordinary arm — a base node left unmarked stays so through `connect()`, which sends no pass, and the
  operator command marks it and warns with the number;
* the counter reads Neo4j's count store: no node is read, and ten times the marks cost the same.

The unit side, the counter refusing and what `main` does around the pass, is in
`tests/unit/test_graph_service/test_the_base_pass_holds_the_start_only_on_a_store_without_the_mark.py` and
`tests/unit/test_graph_service/test_a_start_never_scans_for_unmarked_base_nodes.py`.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.overlays import OVERLAY_MARK
from graph_service import mark_base, repository
from graph_service.observed_session import ObservedSession
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

PID = "63636363-6363-6363-6363-636363636363"
OVERLAY = f"{PID}{OVERLAY_MARK}branch/repo-1/feature-x"
#: The pass's own write: the one statement that sets the mark on a node.
_SETS_THE_MARK = "SET n:BaseEntity"


async def _run(driver: AsyncDriver, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params
    async with driver.session(database="neo4j") as session:
        return await (await session.run(cypher, **params)).data()  # type: ignore[arg-type]


@pytest_asyncio.fixture
async def driver(neo4j_container: Neo4jContainer) -> AsyncGenerator[AsyncDriver, None]:
    url = neo4j_container.get_connection_url()
    graph = AsyncGraphDatabase.driver(url, auth=("neo4j", "password"))
    with patch("graph_service.repository.settings") as settings:
        settings.neo4j_database = "neo4j"
        settings.neo4j_uri = url
        await _run(graph, "MATCH (n) DETACH DELETE n")
        try:
            yield graph
        finally:
            await _run(graph, "MATCH (n) DETACH DELETE n")
            await graph.close()


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every statement a repository session sends from here on, in order."""
    statements: list[str] = []
    run = ObservedSession.run

    async def recording(self: ObservedSession, query: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401 — the driver's own signature
        statements.append(str(query))
        return await run(self, query, *args, **kwargs)

    monkeypatch.setattr(ObservedSession, "run", recording)
    return statements


async def _marked(driver: AsyncDriver, fqn: str) -> bool:
    rows = await _run(driver, "MATCH (n {fqn: $fqn}) RETURN n:BaseEntity AS marked", fqn=fqn)
    assert rows, f"{fqn} was not written"
    return bool(rows[0]["marked"])


async def _marks_held(driver: AsyncDriver) -> int:
    return int((await _run(driver, "MATCH (n:BaseEntity) RETURN count(n) AS n"))[0]["n"])


def _file(scope: str, path: str) -> dict[str, object]:
    return {"fqn": f"{scope}::file/repo/{path}", "properties": {"project_id": scope, "path": path}}


async def test_an_upgraded_store_is_marked_by_connect_alone(driver: AsyncDriver, sent: list[str]) -> None:
    base = [f"{PID}::file/repo/legacy.py", f"{PID}::function/repo/legacy.run"]
    overlay = f"{OVERLAY}::file/repo/legacy.py"
    # Written the way every node was written before the mark existed.
    await _run(
        driver,
        "CREATE (:Entity:File {fqn: $a, project_id: $pid}), (:Entity:Function {fqn: $b, project_id: $pid}), "
        "(:Entity:File {fqn: $o, project_id: $ov})",
        a=base[0], b=base[1], o=overlay, pid=PID, ov=OVERLAY,
    )
    assert await _marks_held(driver) == 0, "the control: nothing on this store carries the mark"

    repo = Neo4jRepository(driver=driver)
    await repo.connect()

    assert sum(_SETS_THE_MARK in statement for statement in sent) == 1
    for fqn in base:
        assert await _marked(driver, fqn), f"{fqn} is not marked after connect()"
    assert not await _marked(driver, overlay), "an overlay copy was marked"


async def test_a_store_that_carries_the_mark_starts_without_the_pass_and_the_command_marks_what_is_left(
    driver: AsyncDriver, sent: list[str], caplog: pytest.LogCaptureFixture,
) -> None:
    writer = Neo4jRepository(driver=driver)
    await writer.batch_upsert("File", [_file(PID, "a.py"), _file(PID, "b.py")])
    left = f"{PID}::file/repo/left.py"
    # A base node a writer left without the mark.
    await _run(driver, "CREATE (:Entity:File {fqn: $fqn, project_id: $pid})", fqn=left, pid=PID)
    assert await _marks_held(driver) == 2, "the control: the writer marked its two nodes"
    sent.clear()

    repo = Neo4jRepository(driver=driver)
    await repo.connect()

    assert repository._BASE_MARKS_HELD in sent, "the control: the start asked the counter"  # noqa: SLF001
    assert not [statement for statement in sent if _SETS_THE_MARK in statement], "connect() sent the pass"
    assert not await _marked(driver, left)

    with caplog.at_level(logging.INFO, logger=mark_base.logger.name):
        await mark_base.mark_unmarked_base(repo)

    assert await _marked(driver, left)
    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1 and "Marked 1 " in warned[0], caplog.text


def _operators(plan: object) -> list[str]:
    names: list[str] = []
    if isinstance(plan, dict):
        op = plan.get("operatorType")
        if isinstance(op, str):
            names.append(op.split("@")[0])
        for child in plan.get("children") or []:
            names.extend(_operators(child))
    return names


def _hits(plan: object) -> int:
    if not isinstance(plan, dict):
        return 0
    return int(plan.get("dbHits", 0)) + sum(_hits(child) for child in plan.get("children") or [])


async def _profiled(driver: AsyncDriver) -> tuple[list[str], int]:
    async with driver.session(database="neo4j") as session:
        summary = await (await session.run(f"PROFILE {repository._BASE_MARKS_HELD}")).consume()  # type: ignore[arg-type]  # noqa: SLF001
    return _operators(summary.profile), _hits(summary.profile)


async def _mark_up_to(driver: AsyncDriver, n: int) -> None:
    await _run(
        driver,
        "UNWIND range($from, $to) AS i "
        "CREATE (:Entity:File:BaseEntity {fqn: $pid + '::file/repo/f' + i, project_id: $pid})",
        pid=PID, **{"from": await _marks_held(driver) + 1, "to": n},
    )
    assert await _marks_held(driver) == n


async def test_the_counter_reads_the_count_store_and_ten_times_the_marks_cost_the_same(driver: AsyncDriver) -> None:
    await _mark_up_to(driver, 300)
    operators, hits = await _profiled(driver)
    await _mark_up_to(driver, 3_000)
    operators_at_ten_times, hits_at_ten_times = await _profiled(driver)

    assert "NodeCountFromCountStore" in operators, operators
    assert not [op for op in operators if "Scan" in op or "Seek" in op], operators
    assert operators_at_ten_times == operators
    assert hits_at_ten_times == hits, (hits, hits_at_ten_times)
