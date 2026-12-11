"""A brief for a file the graph has never seen still carries the rules of its place (ADR-148).

`brief_me_on` is the first call of an agent's turn (the KB-first gate asks for it), and it is
called for the file the agent is about to create more often than for any other. Such a target
resolves to no entity, and the brief answered "Could not resolve …" with an EMPTY rulebook — while
a path rule exists precisely to reach a file that does not exist yet, and the hook and
`check_conventions_before_editing` already delivered it.

An unresolved target is now read as a place: the brief asks graph-service for the rules of that
path (`GetConventionsForPath`, the same road the hook takes). Project rules on it follow the
brief's usual `entity_conventions_only` filter; path rules always stay. A failed read is declared,
never served as "this file has no rules".

Only the transport is a double: resolution answers "no such entity", the path road answers what
graph-service would.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from rag_service.enforcement import BriefingHandler
from rag_service.reader_line import ReaderLine

from tests.graph_query_doubles import query_reply
from tests.unit.test_rag.file_resolution import names_no_file

NEW_FILE = "services/mcp-server/src/mcp_server/tools/a_tool_not_written_yet.py"
PATH_RULE = {
    "fqn": "p::convention/tool-contract", "name": "Tool contract reaches the client",
    "description": "body", "severity": "must", "category": "code", "scope": "path",
}
PROJECT_RULE = {
    "fqn": "p::convention/kb-first", "name": "KB first", "description": "body",
    "severity": "must", "category": "architecture", "scope": "project",
}


def _graph(*, rules: list[dict[str, Any]] | None = None, fail: bool = False) -> MagicMock:
    graph = MagicMock()
    graph.resolve_file_paths = names_no_file()
    graph.query = AsyncMock(return_value=query_reply())
    if fail:
        graph.get_conventions_for_path = AsyncMock(side_effect=RuntimeError("graph-service down"))
    else:
        graph.get_conventions_for_path = AsyncMock(
            return_value=DomainJsonResponse(json_payload=json.dumps(rules or [])),
        )
    return graph


async def _brief(graph: MagicMock, target: str = NEW_FILE, **kwargs: Any) -> dict[str, Any]:  # noqa: ANN401
    stubs = iter([(graph, MagicMock()), (MagicMock(), MagicMock())])

    def _create_stub(*_a: Any, **_k: Any) -> tuple[Any, Any]:  # noqa: ANN401
        return next(stubs)

    with (
        patch("rag_service.enforcement.create_stub", _create_stub),
        patch("rag_service.enforcement.close_channel_safely", AsyncMock()),
    ):
        return await BriefingHandler().brief("p", target, **kwargs)


@pytest.mark.asyncio
async def test_a_new_file_receives_the_rules_of_its_path() -> None:
    graph = _graph(rules=[PATH_RULE, PROJECT_RULE])
    result = await _brief(graph, line=ReaderLine(branch="feature/x", repo_id="r1"))

    assert [c["name"] for c in result["conventions"]] == [PATH_RULE["name"], PROJECT_RULE["name"]]
    sent = graph.get_conventions_for_path.await_args.args[0]
    assert (sent.project_id, sent.file_path) == ("p", NEW_FILE)
    assert (sent.branch, sent.repo_id) == ("feature/x", "r1"), "the reader's branch travels too"
    assert result["degraded"] == []


@pytest.mark.asyncio
async def test_project_rules_follow_the_brief_filter_and_path_rules_stay() -> None:
    result = await _brief(_graph(rules=[PATH_RULE, PROJECT_RULE]), entity_conventions_only=True)

    assert [c["name"] for c in result["conventions"]] == [PATH_RULE["name"]]


@pytest.mark.asyncio
async def test_a_failed_read_is_declared_not_served_as_no_rules() -> None:
    result = await _brief(_graph(fail=True))

    assert result["conventions"] == []
    assert result["degraded"], "an unreadable rulebook must not look like a file with no rules"


@pytest.mark.asyncio
async def test_the_summary_says_the_file_is_not_analysed_yet() -> None:
    result = await _brief(_graph(rules=[PATH_RULE]))

    assert "not in the analysed graph" in result["summary"], result["summary"]
