"""HK-D25 rule 8 on every surface an agent reads: an entry whose writer's branch was not measured says so where it is
read — `brief_me_on`, `get_knowledge`, `list_knowledge` and the Read hook, in one set of words — and a held entry
read by its address says it is held, why, and (when it offers lines) how its agent chooses one.

The mark is the producer's (`graph_service.domain.claim_delivery.beside_entries` puts ``line_unmeasured`` beside the
entry; `held.held_props` gives the hold) pushed through the real hops: rag-service's constructor of the wire item, the
gateway's mapper and its response models, the renderers; the listing filter goes out through the real gateway client
and route.

WHAT TURNS THESE RED: the mark said after the body, or not at all; an entry its writer measured marked; rag-service,
the gateway or a response model dropping it; the listing without a badge; the hook and the MCP surfaces wording it
apart; a held entry read by its address without its reason or without the call that chooses its line; the listing's
filter not reaching graph-service.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from api_gateway.listing_layers import LayersAsked
from api_gateway.routes.knowledge import list_knowledge as list_route
from api_gateway.schemas.enforcement import BriefMeOnResponse
from api_gateway.schemas.knowledge import KnowledgeListResponse
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.hook_delivery import file_context
from mcp_server.hook_delivery.file_context import FileContextRequest, render_file_context
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.knowledge_tool import _format_knowledge_entry, _format_knowledge_list, list_knowledge
from mcp_server.tools.line_marks import unmeasured_sentence

from tests.unit.gateway_double import gateway_double

PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
METHOD = "python_function/ai-council.services.api.routes.Router.get"
REASON = "this client names no session, so no reading of a working tree can be tied to it"
HELD = "this session read knowledge of branches that are not one line (feat/a, feat/b)"
SAYS = unmeasured_sentence(REASON)


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _entry(name: str, **marks: Any) -> dict[str, Any]:
    return {
        "fqn": _fqn(name), "type": "note", "title": f"{name} title", "content": f"BODY-{name} text",
        "content_hash": f"h-{name}", "matched_by": ["Router.get"], "branches": ["main"], **marks,
    }


def test_the_sentence_names_the_reason_and_what_council_did() -> None:
    assert REASON in SAYS
    assert "not measured" in SAYS
    assert "knowledge of the project" in SAYS


class TestTheBrief:
    def test_an_unmeasured_entry_says_so_above_its_body(self) -> None:
        data = BriefMeOnResponse.model_validate({
            "target_fqn": f"{PID}::{METHOD}", "target_type": "Function",
            "knowledge": [_entry("plan", line_unmeasured=REASON), _entry("design")],
        }).model_dump()
        out = _fmt_brief(data)

        assert SAYS in out and out.index(SAYS) < out.index("BODY-plan"), "read before the body"
        assert out.count("not measured") == 1, "an entry its writer measured is not marked"

    def test_the_mark_crosses_rag_and_the_gateway_to_the_renderer(self) -> None:
        from api_gateway.routes.enforcement import _knowledge_item as gateway_item  # noqa: PLC0415
        from rag_service.servicer import _knowledge_item as rag_item  # noqa: PLC0415

        item = gateway_item(rag_item(_entry("plan", line_unmeasured=REASON)))
        data = BriefMeOnResponse.model_validate({
            "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": [item.model_dump()],
        }).model_dump()

        assert item.line_unmeasured == REASON
        assert SAYS in _fmt_brief(data)
        assert gateway_item(rag_item(_entry("design"))).line_unmeasured is None


class TestGetKnowledge:
    def test_the_mark_is_said_above_the_whole_body(self) -> None:
        out = _format_knowledge_entry(_fqn("plan"), _entry("plan", line_unmeasured=REASON))

        assert f'<line_unmeasured reason="{REASON}">' in out
        assert SAYS in out and out.index(SAYS) < out.index("BODY-plan")

    def test_a_held_entry_says_why_and_how_its_line_is_chosen(self) -> None:
        entry = _entry(
            "held", line_unmeasured=REASON, held_reason=HELD, held_at="2026-12-08T10:00:00+00:00",
            held_lines=["feat/a", "feat/b"],
        )
        out = _format_knowledge_entry(_fqn("held"), entry)

        held = next(line for line in out.splitlines() if "<held " in line)
        assert out.index(held) < out.index("BODY-held"), "read before the body"
        assert HELD in held
        assert 'lines="feat/a, feat/b"' in held
        assert f'update_knowledge(fqn="{_fqn("held")}", choose_line=' in held
        assert "not delivered" in held or "do not deliver" in held

    def test_a_hold_offering_no_lines_offers_no_choice(self) -> None:
        out = _format_knowledge_entry(_fqn("held"), _entry("held", held_reason=HELD))

        assert "<held " in out
        assert "choose_line" not in out

    def test_an_entry_its_writer_measured_carries_neither(self) -> None:
        out = _format_knowledge_entry(_fqn("design"), _entry("design"))

        assert "<line_unmeasured" not in out and "<held" not in out


class TestTheListing:
    def test_the_rows_carry_their_badge_through_the_gateway_model(self) -> None:
        data = KnowledgeListResponse.model_validate({
            "entries": [
                _entry("plan", line_unmeasured=REASON),
                _entry("held", line_unmeasured=REASON, held_reason=HELD, held_lines=["feat/a", "feat/b"]),
                _entry("design"),
            ],
            "total": 3,
        }).model_dump()

        held_row = next(e for e in data["entries"] if e["title"] == "held title")
        assert (held_row["held_reason"], held_row["held_lines"]) == (HELD, ["feat/a", "feat/b"])
        titles = {line.strip() for line in _format_knowledge_list(data).splitlines() if "<title>" in line}

        assert "<title> [BRANCH NOT MEASURED]plan title</title>" in titles
        assert "<title> [HELD]held title</title>" in titles, "a held row says held, not only unmeasured"
        assert "<title>design title</title>" in titles

    @pytest.mark.asyncio
    async def test_the_tool_asks_for_the_unmeasured_set_with_the_held_among_it(self) -> None:
        client = gateway_double(
            get_session_branch={"branch": ""},
            list_knowledge=KnowledgeListResponse.model_validate({"entries": [], "total": 0}).model_dump(),
        )
        with (
            patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
            patch("mcp_server.tools.knowledge_tool.resolve_project", AsyncMock(return_value="pid")),
            patch("mcp_server.tools.knowledge_tool.resolve_repo", AsyncMock(return_value="")),
            patch("mcp_server.tools.knowledge_tool.current_task_id", return_value=""),
        ):
            await list_knowledge(project="p", line_unmeasured=True)
            asked = client.list_knowledge.await_args.kwargs
            await list_knowledge(project="p")
            default = client.list_knowledge.await_args.kwargs

        assert asked["line_unmeasured"] is True
        assert default["line_unmeasured"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("asked", "sent"), [(True, "true"), (False, None)])
    async def test_the_gateway_client_puts_both_in_the_query_string(self, asked: bool, sent: str | None) -> None:
        seen: list[httpx.Request] = []
        client = AsyncHTTPClient.__new__(AsyncHTTPClient)

        def answer(method: str, url: str, **kw: Any) -> httpx.Response:
            request = httpx.Request(method, f"http://g{url}", params=kw.get("params"))
            seen.append(request)
            return httpx.Response(200, json={"entries": [], "total": 0}, request=request)

        client._request = AsyncMock(side_effect=answer)  # type: ignore[method-assign]
        await client.list_knowledge("pid", line_unmeasured=asked)

        assert seen[0].url.params.get("only_line_unmeasured") == sent
        assert seen[0].url.params.get("include_held") == sent

    @pytest.mark.asyncio
    async def test_the_gateway_route_puts_both_on_the_wire(self) -> None:
        body = {"entries": [], "total": 0, "by_type": {}, "base_total": 0}
        request = MagicMock()
        request.app.state.grpc_pool.graph.list_knowledge = AsyncMock(
            return_value=type("R", (), {"json_payload": json.dumps(body)})(),
        )
        request.app.state.grpc_pool.state = AsyncMock()
        request.state.user_id = "u-1"

        await list_route(request, PID, layers=LayersAsked(include_held=True, only_line_unmeasured=True), limit=50)
        asked = request.app.state.grpc_pool.graph.list_knowledge.await_args
        assert asked is not None, "the route never reached graph-service"
        sent = asked.args[0]
        await list_route(request, PID, limit=50)
        unasked = request.app.state.grpc_pool.graph.list_knowledge.await_args
        assert unasked is not None
        control = unasked.args[0]

        assert (sent.include_held, sent.only_line_unmeasured) == (True, True)
        assert (control.include_held, control.only_line_unmeasured) == (False, False)


class TestTheHook:
    def test_the_hook_says_the_sentence_the_mcp_surfaces_say(self) -> None:
        assert file_context._told({"line_unmeasured": REASON}) == [SAYS]  # noqa: SLF001
        assert file_context._told({"line_unmeasured": ""}) == []  # noqa: SLF001

    @pytest.mark.parametrize("where", ["whole", "titled", "named"])
    def test_every_way_the_hook_names_an_entry_says_it(self, where: str) -> None:
        entry = _entry("plan", line_unmeasured=REASON)
        if where == "named":
            assert SAYS in file_context._history_clause(entry)  # noqa: SLF001
        else:
            assert file_context._mark_lines(entry) == [f"    {SAYS}"], where  # noqa: SLF001


def test_the_real_hook_render_says_it_beside_every_entry_it_names(tmp_path: Path) -> None:
    """The whole render, on more entries than its budget holds whole: shown, titled, named — each says it."""
    short, long = "WHAT THE PLAN SAYS. ", "WHAT THE PLAN SAYS. " * 400
    payload = {"knowledge": [
        {"type": "note", "title": f"entry-{i}", "content": short if i < 3 else long,
         "fqn": f"knowledge/note/{i}", "target": "x.py", "line_unmeasured": REASON}
        for i in range(30)
    ]}
    lines = render_file_context(payload, FileContextRequest()).text.splitlines()

    named = [i for i, line in enumerate(lines) if line.startswith("  [Knowledge/note] entry-")]
    assert any("not shown here" in lines[i] for i in named), "the input reached no titled or named tier"
    assert any("not shown here" not in lines[i] for i in named), "the input reached no whole tier"
    for i in named:
        beside = lines[i] + (lines[i + 1] if i + 1 < len(lines) else "")
        assert SAYS in beside, lines[i]
