"""The entity page and `explore_entity` mark a call drawn to candidates, as Find usages does.

A call the language could not pin to one declaration is drawn to each candidate (ADR-197), and the edge
says how many (`candidates`). The entity page lists the same calls: Dependents — who calls this one,
Dependencies — what it calls; `explore_entity` prints the same lists to an agent. Without the count all
of them listed a guess as a fact. One row is followed from the producer through the gateway's schema to
the agent's text, and the keys the gateway must declare are computed by running the producer.

## What it does not do

The query runs on a stand-in repository: these tests pin what the query ASKS for and what the producer
does with the answer, not how Neo4j aggregates. That half was checked once on the live graph (ADR-197).
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.schemas.entity_context import EntityContextResponse, EntityDependency
from graph_service.domain.entity import (
    ENTITY_DEPENDENTS_CYPHER,
    ENTITY_DEPS_CYPHER,
    ENTITY_PROPS_CYPHER,
    get_entity_context,
)
from mcp_server.tools.formatters import format_entity

_FQN = "p1::java_function/app.A.b@1a2b3c4d"
#: `resolve_fqn`'s first step, the exact match.
_RESOLVE_EXACT = "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) RETURN n.fqn AS fqn LIMIT 1"

_EXACT: dict[str, Any] = {
    "fqn": "p1::java_function/app.U.run", "name": "run", "edge_type": "CALLS", "internal": False,
    "file_path": "app/U.java", "start_line": 3, "candidates": None,
}
_GUESS: dict[str, Any] = {**_EXACT, "fqn": "p1::java_function/app.U.build", "name": "build", "candidates": 2}


class _Repo:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if cypher == _RESOLVE_EXACT:
            return [{"fqn": _FQN}]
        if cypher == ENTITY_PROPS_CYPHER:
            return [{"fqn": _FQN, "name": "b", "node_type": "Function"}]
        if cypher in (ENTITY_DEPENDENTS_CYPHER, ENTITY_DEPS_CYPHER):
            return self._rows
        return []


@pytest.mark.parametrize("cypher", [ENTITY_DEPENDENTS_CYPHER, ENTITY_DEPS_CYPHER], ids=["dependents", "dependencies"])
def test_every_branch_of_the_query_asks_for_the_count(cypher: str) -> None:
    # A UNION answers only with the columns every branch names; a branch without the count would make
    # the query fail, and a branch naming it from nothing would mark no row.
    branches = cypher.split(" UNION ")
    assert len(branches) == 2, "the query changed shape — re-read what each branch stands for"
    for branch in branches:
        assert "AS candidates" in branch and "r.candidates" in branch, branch


def test_a_row_standing_for_several_calls_is_a_guess_only_when_every_call_behind_it_is() -> None:
    # The second branch lists a class's members' calls under the class. One exact call behind the row
    # makes it a fact; otherwise the row is as close as the closest call — the fewest candidates.
    for cypher in (ENTITY_DEPENDENTS_CYPHER, ENTITY_DEPS_CYPHER):
        aggregated = cypher.split(" UNION ")[1]
        assert "min(coalesce(toInteger(r.candidates), 1))" in aggregated, aggregated


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["dependents", "dependencies"])
async def test_a_call_drawn_to_candidates_carries_its_count_to_the_reader(side: str) -> None:
    produced = await get_entity_context(_Repo([{**_GUESS, "candidates": "2"}, _EXACT]), "p1", _FQN)  # type: ignore[arg-type]

    assert [row["candidates"] for row in produced[side]] == [2, None]
    for row in produced[side]:
        assert set(row) <= set(EntityDependency.model_fields), sorted(set(row) - set(EntityDependency.model_fields))
    dumped = EntityContextResponse.model_validate(produced).model_dump()
    assert [row["candidates"] for row in dumped[side]] == [2, None], "declared, and carried through"


@pytest.mark.asyncio
async def test_an_agent_reading_the_entity_is_told_which_row_is_a_guess() -> None:
    produced = await get_entity_context(_Repo([{**_GUESS, "candidates": "2"}, _EXACT]), "p1", _FQN)  # type: ignore[arg-type]
    text = format_entity(EntityContextResponse.model_validate(produced).model_dump())

    lines = [line for line in text.splitlines() if line.lstrip().startswith("<dep ")]
    guessed = [line for line in lines if 'name="build"' in line]
    exact = [line for line in lines if 'name="run"' in line]
    assert len(guessed) == 2 and len(exact) == 2, text  # one row under dependencies, one under dependents
    assert all('candidates="2"' in line for line in guessed), guessed
    assert not any("candidates" in line for line in exact), exact
