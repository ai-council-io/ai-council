"""`ask_question` and `find_similar_implementations` ask on the caller's MEASURED line (ADR-233, BR-4.5b).

Both answer with knowledge found by the vector index; graph-service names which texts the line gets. The line is
measured from the caller's tree once per call (`read_line`, the listing's reading) and travels in the body of the
gateway request as `branch`, `repo`, `base`, `task_id` — the names the gateway's body schemas declare. A line that
measured nothing sends empty fields, and the gateway reads it as no line.

WHAT TURNS THESE RED: a tool that does not measure the line, or measures and does not pass it; a client that drops a
field of it from the body.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.writer_line import NO_LINE, ReaderLine

_MEASURED = ReaderLine(branch="feat/x", repo_id="r1", task_id="t1", base="b" * 40)


def _client() -> AsyncMock:
    client = AsyncMock()
    client.query = AsyncMock(return_value={"answer": "", "sources": []})
    client.find_similar_implementations = AsyncMock(
        return_value={"results": [], "total_searched": 0, "matched_knowledge": []},
    )
    return client


@pytest.mark.asyncio
async def test_ask_question_asks_on_the_measured_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp_server.tools import search as search_tool

    client = _client()
    monkeypatch.setattr(search_tool, "get_client", lambda: client)
    monkeypatch.setattr(search_tool, "resolve_project", AsyncMock(return_value="p-1"))
    monkeypatch.setattr(search_tool, "read_line", AsyncMock(return_value=_MEASURED))
    await search_tool.ask_question(question="where is the ledger", project="p")
    assert client.query.await_args.kwargs["line"] == _MEASURED


@pytest.mark.asyncio
async def test_find_similar_asks_on_the_measured_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp_server.tools import enforcement as enforcement_tool

    client = _client()
    monkeypatch.setattr(enforcement_tool, "get_client", lambda: client)
    monkeypatch.setattr(enforcement_tool, "resolve_project", AsyncMock(return_value="p-1"))
    monkeypatch.setattr(enforcement_tool, "read_line", AsyncMock(return_value=_MEASURED))
    await enforcement_tool.find_similar_implementations(description="a ledger", project="p")
    assert client.find_similar_implementations.await_args.kwargs["line"] == _MEASURED


class _Answer:
    status_code = 200

    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("line", [_MEASURED, NO_LINE])
async def test_the_client_puts_the_line_in_the_body(line: ReaderLine) -> None:
    client = AsyncHTTPClient(base_url="http://test:8000")
    sent = AsyncMock(return_value=_Answer({}))
    with patch.object(client, "_request", sent):
        await client.query("p-1", "where is the ledger", line=line)
        await client.find_similar_implementations("p-1", "a ledger", line=line)
    for call in sent.await_args_list:
        body = call.kwargs["json"]
        assert (body["branch"], body["repo"], body["base"], body["task_id"]) == (
            line.branch, line.repo_id, line.base, line.task_id,
        ), call
