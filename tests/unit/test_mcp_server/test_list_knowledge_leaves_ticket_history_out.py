"""CD-1: `list_knowledge` lists no ticket history unless asked, and says how many it left out and how to
list them — on a full page and on an empty one, where a page of only histories otherwise reads as "the
project knows nothing about this".

The count is the producer's (`graph_service.domain.knowledge.list_knowledge`, `ticket_history_hidden`)
carried by the gateway's model; the request flag goes out through the real gateway client, whose query
string is what the gateway route reads.

Measured on keycloak-bench before this (`knowledge/note/1635132d283a4998b1b42301b36887d4`): 87 % of the
titles this tool showed agents were ticket histories (`CIMD` 36 of 36, `broker` 49 of 50), and 4 of
1 708 were opened.

WHAT TURNS THESE RED: the tool not asking to leave history out, or asking when told to include it; the
gateway client dropping the flag from the query string; the count missing from the header or the body;
an empty page opening with "No matching entries." while histories matched.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from api_gateway.schemas.knowledge import KnowledgeListResponse
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools.knowledge_tool import _format_knowledge_list, list_knowledge

from tests.unit.gateway_double import gateway_double

ENTRY: dict[str, Any] = {
    "fqn": "p::knowledge/note/aaa", "type": "note", "title": "Federation design", "format": "markdown",
}


def _listed(entries: list[dict[str, Any]], hidden: int) -> dict[str, Any]:
    """What the gateway hands the tool: the producer's envelope through the gateway's own model."""
    return KnowledgeListResponse.model_validate({
        "entries": entries, "total": len(entries), "has_more": False, "ticket_history_hidden": hidden,
    }).model_dump()


async def _call(**kwargs: Any) -> tuple[str, AsyncMock]:
    client = gateway_double(get_session_branch={"branch": ""}, list_knowledge=_listed([ENTRY], 0))
    with (
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        patch("mcp_server.tools.knowledge_tool.resolve_project", AsyncMock(return_value="pid")),
        patch("mcp_server.tools.knowledge_tool.resolve_repo", AsyncMock(return_value="")),
        patch("mcp_server.tools.knowledge_tool.current_task_id", return_value=""),
    ):
        return await list_knowledge(project="p", **kwargs), client


class TestTheRequest:
    @pytest.mark.asyncio
    async def test_by_default_the_tool_asks_for_history_to_be_left_out(self) -> None:
        _out, client = await _call()
        assert client.list_knowledge.await_args.kwargs["exclude_ticket_history"] is True

    @pytest.mark.asyncio
    async def test_asking_for_history_lists_it(self) -> None:
        _out, client = await _call(include_history=True)
        assert client.list_knowledge.await_args.kwargs["exclude_ticket_history"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("exclude", "sent"), [(True, "true"), (False, None)])
    async def test_the_gateway_client_puts_it_in_the_query_string(self, exclude: bool, sent: str | None) -> None:
        seen: list[httpx.Request] = []

        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json={"entries": [], "total": 0}, request=request)

        client = AsyncHTTPClient.__new__(AsyncHTTPClient)
        client._request = AsyncMock(  # type: ignore[method-assign]
            side_effect=lambda method, url, **kw: answer(
                httpx.Request(method, f"http://g{url}", params=kw.get("params")),
            ),
        )
        await client.list_knowledge("pid", exclude_ticket_history=exclude)

        assert seen[0].url.params.get("exclude_ticket_history") == sent


class TestTheAnswer:
    def test_a_full_page_says_how_many_it_left_out(self) -> None:
        out = _format_knowledge_list(_listed([ENTRY], 34))

        assert 'ticket_history_hidden="34"' in out.splitlines()[0]
        line = next(line for line in out.splitlines() if "<ticket_history>" in line)
        assert "34 entries distilled from tickets match this filter" in line
        assert "History, not how the code works now" in line and "include_history=True" in line

    def test_an_empty_page_of_only_histories_does_not_say_nothing_matches(self) -> None:
        out = _format_knowledge_list(_listed([], 36))

        assert 'ticket_history_hidden="36"' in out.splitlines()[0]
        assert "No matching entries" not in out
        assert "36 entries distilled from tickets match this filter" in out and "No other entry matches." in out

    def test_one_is_said_as_one(self) -> None:
        out = _format_knowledge_list(_listed([], 1))
        assert "1 entry distilled from tickets matches this filter and is not listed" in out

    def test_nothing_left_out_says_nothing(self) -> None:
        out = _format_knowledge_list(_listed([ENTRY], 0))
        assert "ticket_history" not in out
        assert "No matching entries." in _format_knowledge_list(_listed([], 0))
