"""Integration: a convention's identity is one of its own, against a real Neo4j (ADR-141).

The unit tests drive the decision with a stand-in repository, which cannot contradict the author
about the one thing that matters here — whether the Cypher writes over a node that already holds
the identity. Before ADR-141 create went through ``upsert_node`` (MERGE + SET), and production
lost eight rules on one identity that way: each create replaced the node before it. The
discriminating step below is "a refused create leaves the first rule EXACTLY as it was"; the old
writer fails it on the first assertion.
"""
from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from graph_service.domain.conventions import (
    ConventionAlreadyExists,
    create_convention,
    delete_convention,
    get_convention,
    rekey_unaddressable_conventions,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

_PID = "identity-proj"
_OTHER_PID = "identity-proj-2"
_OWNER = "user-1"

_ALPHA = "Проверка гейта: правило альфа"
_BETA = "Проверка гейта: правило бета"
_ALPHA_FQN = f"{_PID}::convention/proverka-geyta-pravilo-alfa"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def graph_repo(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        yield repo
    event_loop.run_until_complete(repo.close())


@pytest.fixture(autouse=True)
def _clean_neo4j(
    graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
) -> Generator[None, None, None]:
    yield
    event_loop.run_until_complete(graph_repo.query("MATCH (n) DETACH DELETE n"))


async def _create(repo: Neo4jRepository, name: str, description: str) -> str:
    result = await create_convention(
        repo, _PID, name=name, description=description, scope="project", author_ids=[_OWNER],
    )
    return str(result["fqn"])


async def _node(repo: Neo4jRepository, fqn: str) -> dict[str, object]:
    rows = await repo.query(
        "MATCH (c:Convention {fqn: $fqn}) RETURN properties(c) AS p", fqn=fqn,
    )
    assert len(rows) == 1, f"{len(rows)} nodes hold {fqn}"
    return dict(rows[0]["p"])


@pytest.mark.integration
class TestCreateNeverOverwrites:
    def test_two_names_with_no_latin_letter_are_two_rules(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            a = await _create(graph_repo, _ALPHA, "первое")
            b = await _create(graph_repo, _BETA, "второе")
            assert a == _ALPHA_FQN
            assert a != b
            assert (await _node(graph_repo, a))["description"] == "первое"
            assert (await _node(graph_repo, b))["description"] == "второе"

        event_loop.run_until_complete(scenario())

    def test_a_refused_create_leaves_the_first_rule_exactly_as_it_was(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            fqn = await _create(graph_repo, _ALPHA, "первое")
            before = await _node(graph_repo, fqn)
            with pytest.raises(ConventionAlreadyExists):
                await _create(graph_repo, _ALPHA, "попытка переписать")
            after = await _node(graph_repo, fqn)
            assert after == before

        event_loop.run_until_complete(scenario())

    def test_a_deleted_rule_stays_restorable_and_the_new_one_takes_a_suffix(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            fqn = await _create(graph_repo, _ALPHA, "первое")
            await delete_convention(graph_repo, _PID, fqn, caller_user_id=_OWNER)
            deleted = await _node(graph_repo, fqn)

            again = await _create(graph_repo, _ALPHA, "новое")

            assert again == f"{fqn}-2"
            assert await _node(graph_repo, fqn) == deleted
            assert deleted["deleted_at"]
            assert (await get_convention(graph_repo, _PID, again))["description"] == "новое"

        event_loop.run_until_complete(scenario())

    def test_create_node_if_absent_never_touches_a_node_it_did_not_create(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            fqn = f"{_PID}::convention/probe"
            assert await graph_repo.create_node_if_absent("Convention", fqn, {"name": "a"})
            assert not await graph_repo.create_node_if_absent("Convention", fqn, {"name": "b"})
            assert (await _node(graph_repo, fqn))["name"] == "a"

        event_loop.run_until_complete(scenario())


@pytest.mark.integration
class TestTheEmptyIdentityIsRepaired:
    def test_an_empty_slug_rule_moves_with_its_edges_and_the_repair_is_idempotent(
        self, graph_repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        async def scenario() -> None:
            # The state the pre-ADR-141 writer left: one rule per project on `…::convention/`,
            # one of them bound to a file.
            await graph_repo.query(
                "CREATE (c:Convention:Entity {fqn: $pid + '::convention/', project_id: $pid, "
                "name: $name, description: 'd'}) "
                "CREATE (f:File:Entity {fqn: $pid + '::file/a.ts', project_id: $pid}) "
                "CREATE (c)-[:APPLIES_TO]->(f) "
                "CREATE (:Convention:Entity {fqn: $other + '::convention/', project_id: $other, "
                "name: $name2, description: 'd2'})",
                pid=_PID, other=_OTHER_PID, name=_ALPHA, name2="Синхронизация с базой знаний",
            )

            moved = await rekey_unaddressable_conventions(graph_repo)

            assert sorted(m["new_fqn"] for m in moved) == sorted([
                _ALPHA_FQN, f"{_OTHER_PID}::convention/sinkhronizatsiya-s-bazoy-znaniy",
            ])
            edges = await graph_repo.query(
                "MATCH (c:Convention {fqn: $fqn})-[:APPLIES_TO]->(f) RETURN f.fqn AS f",
                fqn=_ALPHA_FQN,
            )
            assert [e["f"] for e in edges] == [f"{_PID}::file/a.ts"]
            left = await graph_repo.query(
                "MATCH (c:Convention) WHERE c.fqn ENDS WITH '::convention/' RETURN count(c) AS n",
            )
            assert left[0]["n"] == 0
            assert await rekey_unaddressable_conventions(graph_repo) == []

        event_loop.run_until_complete(scenario())
