"""Regression tests for ``entity.get_entity_context``.

Covers bugs where the function runs multiple Cypher queries in parallel and
a missing parameter on any single query poisons the whole gather(). The most
recent bite was the draft-filter migration: ``ENTITY_CONVENTIONS_CYPHER``
(and ``KNOWLEDGE_FOR_ENTITY_CYPHER``) started referencing ``$uid`` but this
call site was never updated to pass it — every UI click on a File node
returned HTTP 500 "Entity not found" instead of the file's context.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.conventions import ENTITY_CONVENTIONS_CYPHER
from graph_service.domain.entity import ENTITY_PROPS_CYPHER, get_entity_context
from graph_service.domain.knowledge.queries import KNOWLEDGE_FOR_ENTITY_CYPHER

#: `resolve_fqn`'s first step, the exact match.
_RESOLVE_EXACT = "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) RETURN n.fqn AS fqn LIMIT 1"
_FQN = "p1::file/ui/App.tsx"


@pytest.fixture
def mock_repo() -> AsyncMock:
    return AsyncMock()


def _stub_ten_queries(repo: AsyncMock) -> None:
    """Prime the repository for ``get_entity_context``, answering by QUERY, not by call order.

    The exact match of ``resolve_fqn`` finds the entity and ``ENTITY_PROPS_CYPHER`` describes it;
    every other query — the gather, what the entity speaks for (ADR-186), its knowledge, its place
    (ADR-148) — finds nothing. The positions the calls take are the producer's business: the
    first version of these tests pinned them, and broke the day the producer asked one query more.
    """

    async def query(cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if cypher == _RESOLVE_EXACT:
            return [{"fqn": _FQN}]
        if cypher == ENTITY_PROPS_CYPHER:
            return [{"fqn": _FQN, "name": "App.tsx", "node_type": "File"}]
        return []

    repo.query = AsyncMock(side_effect=query)


def _calls(repo: AsyncMock, cypher: str) -> list[Any]:
    calls = [c for c in repo.query.call_args_list if c.args and c.args[0] == cypher]
    assert calls, f"the producer never asked {cypher[:80]!r} — the test would assert nothing"
    return calls


def _uid_calls(repo: AsyncMock) -> list[Any]:
    """Every call whose query DECLARES ``$uid`` — derived from the query text, not listed."""
    calls = [c for c in repo.query.call_args_list if c.args and "$uid" in c.args[0]]
    assert calls, "no query declared $uid — the population the tests below judge is empty"
    return calls


class TestGetEntityContextDraftFilterParam:
    """Every sub-query that references ``$uid`` must receive it.

    Before the fix, callers that didn't pass ``caller_user_id`` caused a
    Neo4j ``ParameterMissing: uid`` error the moment a convention query
    was issued in the gather() — breaking the UI Code page for File nodes.
    """

    @pytest.mark.asyncio
    async def test_default_caller_user_id_is_empty_string(
        self, mock_repo: AsyncMock,
    ) -> None:
        """Without a caller_user_id, every query gets ``uid=""`` (non-draft-only)."""
        _stub_ten_queries(mock_repo)

        result = await get_entity_context(mock_repo, "p1", "file/ui/App.tsx")

        # Sanity: entity was resolved.
        assert result["entity"] is not None
        for call in _uid_calls(mock_repo):
            assert call.kwargs.get("uid") == "", f"query declared $uid and got none: {call}"

    @pytest.mark.asyncio
    async def test_caller_user_id_propagated(
        self, mock_repo: AsyncMock,
    ) -> None:
        """Explicit caller_user_id reaches every uid-using query."""
        _stub_ten_queries(mock_repo)

        await get_entity_context(mock_repo, "p1", "file/ui/App.tsx", caller_user_id="user-42")

        for call in _uid_calls(mock_repo):
            assert call.kwargs.get("uid") == "user-42", f"query called without uid: {call}"

    @pytest.mark.asyncio
    async def test_conventions_query_receives_uid(
        self, mock_repo: AsyncMock,
    ) -> None:
        """Locks in the specific regression: ENTITY_CONVENTIONS_CYPHER uses $uid.

        It asks about what the entity speaks for (ADR-186) — the entity itself at least.
        """
        _stub_ten_queries(mock_repo)

        await get_entity_context(mock_repo, "p1", "file/ui/App.tsx", caller_user_id="u-1")

        (conventions_call,) = _calls(mock_repo, ENTITY_CONVENTIONS_CYPHER)
        assert conventions_call.kwargs.get("uid") == "u-1"
        assert conventions_call.kwargs.get("pid") == "p1"
        assert _FQN in conventions_call.kwargs.get("fqns", [])

    @pytest.mark.asyncio
    async def test_knowledge_subquery_also_receives_uid(
        self, mock_repo: AsyncMock,
    ) -> None:
        """get_knowledge_for_entity must receive caller_user_id too."""
        _stub_ten_queries(mock_repo)

        await get_entity_context(mock_repo, "p1", "file/ui/App.tsx", caller_user_id="u-1")

        (knowledge_call,) = _calls(mock_repo, KNOWLEDGE_FOR_ENTITY_CYPHER)
        assert knowledge_call.kwargs.get("uid") == "u-1"
        assert _FQN in knowledge_call.kwargs.get("fqns", [])
