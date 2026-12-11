"""A part of an answer that could not be read is declared, never left out (ADR-204).

2026-10-13, reported by a session analysing keycloak: during a redeploy `get_project_overview`
answered a well-formed document with no `<stats>` — "this project has no graph data" — because
the statistics read failed and `except Exception: stats = {}` swallowed it. Five more handlers
in the tool modules did the same (the gate `test_every_broad_except_in_a_tool_is_accounted_for`
names them). Each now builds a marker (`degraded_marker`) and the answer renders it through
`fmt_degraded`, first, in the words every degraded surface uses.

Each case below drives the real tool with a gateway double whose one read FAILS, and asserts the
marker reaches the text; its control drives the same tool with the read healthy and asserts
nothing is declared — a banner on every answer becomes furniture.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from mcp_server.tools import graph as graph_tool
from mcp_server.tools import projects as projects_tool
from mcp_server.tools import search as search_tool
from mcp_server.tools import tickets as tickets_tool
from mcp_server.tools.branch_anchors import AnchorResolution
from mcp_server.tools.knowledge_tool import _render_stored

from tests.unit.gateway_double import gateway_double

DOWN = RuntimeError("graph-service is restarting")
_PROJECT = {"id": "p", "name": "keycloak/keycloak", "repository_url": "/clones/p"}
_STATS = {"nodes_by_type": {"Table": 79}, "edges_by_type": {"MAPS_TO": 77},
          "total_nodes": 79, "total_edges": 77}


def _unread(out: str, kind: str) -> bool:
    return "<degraded" in out and f'kind="{kind}"' in out


async def _overview(**answers: Any) -> str:
    client = gateway_double(get_project=_PROJECT, **answers)
    with patch.object(projects_tool, "get_client", lambda: client), \
         patch.object(projects_tool, "resolve_project", AsyncMock(return_value="p")):
        return await projects_tool.get_project_overview(project="keycloak")


class TestTheProjectOverview:
    async def test_statistics_that_could_not_be_read_are_declared(self) -> None:
        out = await _overview(get_project_stats=DOWN)
        assert _unread(out, "stats"), out
        assert out.index("<degraded") < out.index("<repository>"), "declared first"

    async def test_healthy_statistics_declare_nothing(self) -> None:
        out = await _overview(get_project_stats=_STATS)
        assert "<degraded" not in out
        assert "<stats" in out


class TestAnEntityThatWasNotFound:
    async def test_a_failed_search_for_similar_names_is_not_no_similar_entities(self) -> None:
        client = gateway_double(search_entities=DOWN)
        out = await graph_tool._suggest_entities(client, "p", "p::java_class/a.RealmEntity")  # noqa: SLF001
        assert _unread(out, "similar_entities"), out
        assert "No similar entities found" not in out

    async def test_an_empty_search_still_says_no_similar_entities(self) -> None:
        client = gateway_double(search_entities={"results": []})
        out = await graph_tool._suggest_entities(client, "p", "p::java_class/a.RealmEntity")  # noqa: SLF001
        assert "No similar entities found" in out
        assert "<degraded" not in out


def _code_row(name: str) -> dict[str, Any]:
    return {"fqn": f"p::java_class/a.{name}", "name": name, "node_type": "Class"}


async def _search(**answers: Any) -> str:
    client = gateway_double(get_session_branch={"branch": ""}, **answers)
    with patch.object(search_tool, "get_client", lambda: client), \
         patch.object(search_tool, "resolve_project", AsyncMock(return_value="p")):
        return await search_tool.search_code(query="realm", project="keycloak")


class TestSearchCode:
    async def test_written_knowledge_that_could_not_be_looked_up_is_declared(self) -> None:
        out = await _search(
            search_entities={"results": [_code_row("RealmEntity")], "total": 1},
            token_search=DOWN,
        )
        assert "RealmEntity" in out, "the code answer survives whole"
        assert _unread(out, "written_knowledge"), out

    async def test_a_token_index_that_did_not_answer_is_not_nothing_found(self) -> None:
        out = await _search(search_entities={"results": [], "total": 0}, token_search=DOWN)
        assert _unread(out, "token_index"), out

    async def test_healthy_additions_declare_nothing(self) -> None:
        out = await _search(
            search_entities={"results": [_code_row("RealmEntity")], "total": 1},
            token_search={"results": []},
        )
        assert "<degraded" not in out


async def _receipt(similar: object) -> str:
    client = gateway_double(find_similar_knowledge=similar)
    return await _render_stored(
        client, "p", {"fqn": "p::knowledge/note/s", "type": "note", "title": "S",
                      "linked_count": 1},
        title="S", content="body", entry_type="note", patterns=[],
        resolution=AnchorResolution(anchors=[]),
    )


class TestTheStoreReceipt:
    async def test_a_duplicate_check_that_did_not_run_is_declared(self) -> None:
        out = await _receipt(DOWN)
        assert _unread(out, "similar_entries"), out

    async def test_a_duplicate_check_that_ran_declares_nothing(self) -> None:
        out = await _receipt({"results": []})
        assert "<degraded" not in out


async def _tickets(**answers: Any) -> str:
    client = gateway_double(
        list_tickets={"tickets": [{"external_id": "53368", "subject": "realm cache"}]},
        list_knowledge={"entries": []},
        **answers,
    )
    with patch.object(tickets_tool, "get_client", lambda: client), \
         patch.object(tickets_tool, "resolve_project", AsyncMock(return_value="p")):
        return await tickets_tool.find_tickets_for(query="realm", project="keycloak")


class TestFindTicketsFor:
    async def test_code_evidence_that_could_not_be_read_is_declared(self) -> None:
        out = await _tickets(search_entities=DOWN)
        assert _unread(out, "ticket_code_links"), out
        assert "53368" in out, "the subject layer still answers"

    async def test_healthy_code_evidence_declares_nothing(self) -> None:
        out = await _tickets(search_entities={"results": []})
        assert "<degraded" not in out
