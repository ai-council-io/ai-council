"""An entity `explore_entity` cannot find is searched for by the name a person reads.

An overload carries the hash of its parameter types (`getPet@6a453e6b`) and a PHP global declaration
the hash of its file (`Popup_Picker@1a2b3c4d`) — node identity, 2026-10-01. A suggestion searched by
that suffix would match nothing the search index reads by name.
"""

from __future__ import annotations

from typing import cast

from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools.graph import _suggest_entities


class _Search:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def search_entities(self, project_id: str, query: str, limit: int = 5) -> dict[str, object]:
        self.queries.append(query)
        return {"results": [{"fqn": "p::java_function/app.Owner.getPet@6a453e6b", "name": "getPet"}]}


async def test_an_overload_and_a_global_php_name_are_searched_without_their_suffix() -> None:
    search = _Search()
    client = cast("AsyncHTTPClient", search)

    await _suggest_entities(client, "p", "p::java_function/app.Owner.getPet@deadbeef")
    await _suggest_entities(client, "p", "p::php_class/Popup_Picker@1a2b3c4d")
    await _suggest_entities(client, "p", "p::python_function/app.notify")

    assert search.queries == ["getPet", "Popup_Picker", "notify"]
