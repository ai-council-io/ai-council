"""A second start of graph-service issues no index statement, on a real Neo4j (KR-61).

`Neo4jRepository.connect` reads the schema once and creates only the indexes the store does not hold;
a label whose fqn index that read already held gets no statement at its first write. The unit tests
(`tests/unit/test_graph_service/test_a_start_with_nothing_to_create_issues_no_schema_statement.py`)
judge that against a store of their own making; here the answer to `SHOW INDEXES` is Neo4j's.

The store is this file's own and starts EMPTY. The session's shared container is bootstrapped before
any test sees it (`conftest._bootstrap_graph_schema`), which is exactly the first start this file is
about — on it the first `connect()` would create nothing and prove nothing.

What is counted is every statement the repository's sessions send, recorded at `ObservedSession.run`,
the one door `_ensure_indexes` and `_ensure_label_index` go through.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Generator
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
from graph_service.observed_session import ObservedSession
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.integration.shipped_images import shipped_image

if TYPE_CHECKING:
    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_CREATES = re.compile(r"^CREATE\s+(?:\w+\s+)*?INDEX\s+(\w+)")
#: Labels of this file's own, so the indexes their writes make are nobody else's.
SEEN = "StartProbeSeen"
UNSEEN = "StartProbeUnseen"


@pytest.fixture(scope="module")
def empty_neo4j() -> Generator[Neo4jContainer, None, None]:
    from testcontainers.community.neo4j import Neo4jContainer

    with Neo4jContainer(shipped_image("neo4j")).with_env("NEO4J_AUTH", "neo4j/password") as neo4j:
        yield neo4j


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


def _created(statements: list[str]) -> list[str]:
    return [made.group(1) for made in map(_CREATES.match, statements) if made is not None]


async def _held(driver: AsyncDriver) -> set[str]:
    async with driver.session(database="neo4j") as session:
        result = await session.run("SHOW INDEXES YIELD name RETURN name")
        return {row["name"] for row in await result.data()}


async def _online(driver: AsyncDriver) -> None:
    async with driver.session(database="neo4j") as session:
        await (await session.run("CALL db.awaitIndexes(300)")).consume()


async def _declare(repo: Neo4jRepository, label: str) -> None:
    """What every writer of ``label`` does before its first node."""
    async with repo.write_transaction(label):
        pass


async def test_the_first_start_creates_every_index_and_the_second_issues_nothing(
    empty_neo4j: Neo4jContainer, sent: list[str], caplog: pytest.LogCaptureFixture,
) -> None:
    url = empty_neo4j.get_connection_url()
    driver = AsyncGraphDatabase.driver(url, auth=("neo4j", "password"))
    try:
        with patch("graph_service.repository.settings") as settings:
            settings.neo4j_database = "neo4j"
            settings.neo4j_uri = url
            before = await _held(driver)

            first = Neo4jRepository(driver=driver)
            await first.connect()
            await _declare(first, SEEN)

            listed = set(_created(sent)) - {f"idx_fqn_{SEEN.lower()}"}
            # The control: the first start had a list to create, on a store that held none of it.
            assert len(listed) > 30
            assert not listed & before
            assert listed | {f"idx_fqn_{SEEN.lower()}"} <= await _held(driver)

            await _online(driver)
            sent.clear()
            second = Neo4jRepository(driver=driver)
            with caplog.at_level(logging.INFO, logger="graph_service.repository"):
                await second.connect()

            assert _created(sent) == []
            assert sum("SHOW INDEXES" in statement for statement in sent) == 1
            assert f"Neo4j indexes ensured ({len(listed)}/{len(listed)}); index statements issued: 0" in caplog.text
            assert "NOT online" not in caplog.text

            sent.clear()
            await _declare(second, SEEN)
            assert _created(sent) == []
            # The control: a label the start did not see still gets its index from the write path.
            await _declare(second, UNSEEN)
            assert _created(sent) == [f"idx_fqn_{UNSEEN.lower()}"]
            assert f"idx_fqn_{UNSEEN.lower()}" in await _held(driver)
    finally:
        await driver.close()
