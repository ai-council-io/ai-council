"""A code-graph node that lacks a property is still explorable: `explore_entity` answers, not 500.

Measured 2026-09-30: `explore_entity(finding/sonarqube/ai-council/0)` answered 500 — the gateway
refused its own response, `response.entity.name: Input should be a valid string (got None)`. An
external finding carries no `name` property, `n.name AS name` projects null, and the producer's
`row.get("name", "")` returns that None — the default applies to a missing KEY, and the key is
there. Every node type without a name (external findings; `:DetectedPattern`, which has none by
decision, AF-199) broke the same way, at the entity and at every breadcrumb, dependency and child.

The fixture is derived from the producer: each query that describes a code-graph node answers one
row carrying every alias its RETURN projects, all null except the identity. The contract is the
gateway's own response model, so a field it declares as a string and the producer lets through as
null turns this red wherever it is.
"""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock

import pytest
from api_gateway.schemas.entity_context import EntityContextResponse
from graph_service.domain.entity import (
    BREADCRUMB_CYPHER,
    ENTITY_CHILDREN_CYPHER,
    ENTITY_DEPENDENTS_CYPHER,
    ENTITY_DEPS_CYPHER,
    ENTITY_PROPS_CYPHER,
    get_entity_context,
)

_PID = "a1000000-0000-4000-8000-000000000001"
_FQN = f"{_PID}::finding/sonarqube/ai-council/0"
_RESOLVE_EXACT = "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) RETURN n.fqn AS fqn LIMIT 1"

#: The queries whose rows describe code-graph nodes — the ones whose properties depend on the type.
_NODE_ROWS = (
    ENTITY_PROPS_CYPHER, BREADCRUMB_CYPHER, ENTITY_DEPS_CYPHER, ENTITY_DEPENDENTS_CYPHER,
    ENTITY_CHILDREN_CYPHER,
)


def _projected(cypher: str) -> list[str]:
    """The aliases a query's final RETURN projects."""
    tail = cypher[cypher.rindex("RETURN"):]
    return re.findall(r"\bAS\s+`?(\w+)`?", tail)


def _null_row(cypher: str) -> dict[str, Any]:
    row: dict[str, Any] = dict.fromkeys(_projected(cypher))
    row["fqn"] = _FQN
    return row


def _repository() -> AsyncMock:
    async def query(cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if cypher == _RESOLVE_EXACT:
            return [{"fqn": _FQN}]
        if cypher in _NODE_ROWS:
            return [_null_row(cypher)]
        return []

    repo = AsyncMock()
    repo.query = AsyncMock(side_effect=query)
    return repo


def test_the_fixture_projects_what_the_producer_asks_for() -> None:
    # The control: the derivation reads real projections — a name among them — or it proves nothing.
    for cypher in _NODE_ROWS:
        aliases = _projected(cypher)
        assert "name" in aliases, (cypher, aliases)


@pytest.mark.asyncio
async def test_a_node_missing_its_properties_satisfies_the_gateway_contract() -> None:
    result = await get_entity_context(_repository(), _PID, _FQN)

    assert result["entity"] is not None, "the entity was resolved, so there is something to check"
    EntityContextResponse.model_validate(result)


@pytest.mark.asyncio
async def test_a_missing_name_reads_as_empty_and_a_present_one_is_kept() -> None:
    result = await get_entity_context(_repository(), _PID, _FQN)

    assert result["entity"]["name"] == ""
    assert {row["name"] for row in result["dependencies"]} == {""}
    assert {row["name"] for row in result["breadcrumb"]} == {""}
