"""R-KR-55 on every surface: an entry written over work its writer had not committed reaches its reader
with that said beside it — the commit the writer stood on and the files not on the line yet — on
`brief_me_on`, `get_knowledge`, `list_knowledge` and the Read hook, in one set of words.

The mark is built by graph-service's producer (`claim_delivery.uncommitted_payload`) and pushed through
the real hops: rag-service's constructor of the wire item, the gateway's mapper and its response
models, the renderers.

WHAT TURNS THESE RED: the mark said after the body, or not at all; an entry with nothing waiting
marked; rag-service, the gateway or a response model dropping it; the listing without a badge; the hook
and the MCP surfaces wording it apart; a hook render of a whole, titled or named entry without it.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from api_gateway.schemas.enforcement import BriefMeOnResponse
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain.claim_delivery import uncommitted_payload
from mcp_server.hook_delivery import file_context
from mcp_server.hook_delivery.file_context import FileContextRequest, render_file_context
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.formatters import uncommitted_sentence
from mcp_server.tools.knowledge_tool import _format_knowledge_entry, _format_knowledge_list

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
METHOD = "python_function/ai-council.services.api.routes.Router.get"

pytestmark = pytest.mark.requirement("R-KR-55")

WAITING = uncommitted_payload("read", "0123456789abcdef0123", ["ai-council/install.sh"], "2026-10-08T12:00:00+00:00")
OVERDUE = uncommitted_payload("overdue", "0123456789ab", ["a.py", "b.py", "c.py", "d.py"], "2026-10-01")
UNREAD = uncommitted_payload("unknown", "", [], "2026-10-08")

SAYS = ("Describes work not committed when it was written (on top of commit 0123456789ab): "
        "ai-council/install.sh — not on this line yet.")


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _entry(name: str, mark: dict[str, Any] | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "fqn": _fqn(name), "type": "note", "title": f"{name} title", "content": f"BODY-{name} text",
        "content_hash": f"h-{name}", "matched_by": ["Router.get"], "branches": ["main"],
    }
    if mark is not None:
        entry["uncommitted"] = mark
    return entry


def _brief(*entries: dict[str, Any]) -> str:
    data = BriefMeOnResponse.model_validate({
        "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": list(entries),
    }).model_dump()
    return _fmt_brief(data)


def _hook() -> ModuleType:
    """The Read hook's renderer — mcp-server's own since HK-1.2 (`hook_delivery.file_context`)."""
    return file_context


class TestTheBrief:
    def test_a_waiting_entry_says_so_above_its_body(self) -> None:
        out = _brief(_entry("work", WAITING), _entry("design"))

        assert SAYS in out and out.index(SAYS) < out.index("BODY-work"), "read before the body"
        assert out.count("Describes work not committed") == 1, "an entry with nothing waiting is not marked"

    def test_the_mark_crosses_rag_and_the_gateway_to_the_renderer(self) -> None:
        from api_gateway.routes.enforcement import _knowledge_item as gateway_item  # noqa: PLC0415
        from rag_service.servicer import _knowledge_item as rag_item  # noqa: PLC0415

        item = gateway_item(rag_item(_entry("work", WAITING)))
        data = BriefMeOnResponse.model_validate({
            "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": [item.model_dump()],
        }).model_dump()

        assert item.uncommitted == WAITING
        assert SAYS in _fmt_brief(data)
        assert gateway_item(rag_item(_entry("design"))).uncommitted is None


class TestGetKnowledge:
    def test_the_mark_is_said_above_the_whole_body(self) -> None:
        out = _format_knowledge_entry(_fqn("work"), _entry("work", WAITING))

        assert SAYS in out and out.index(SAYS) < out.index("BODY-work")
        assert '<uncommitted state="waiting" over="0123456789abcdef0123">' in out


class TestTheListing:
    def test_a_waiting_row_carries_a_badge_and_the_others_none(self) -> None:
        data = KnowledgeListResponse.model_validate({
            "entries": [_entry("work", WAITING), _entry("late", OVERDUE), _entry("unread", UNREAD), _entry("design")],
            "total": 4,
        }).model_dump()

        titles = {line.strip() for line in _format_knowledge_list(data).splitlines() if "<title>" in line}

        assert "<title> [WORK NOT ON LINE YET]work title</title>" in titles
        assert "<title> [WORK NOT ON LINE, 7 DAYS]late title</title>" in titles
        assert "<title>unread title</title>" in titles, "an unread tree is said by get_knowledge, not badged"
        assert "<title>design title</title>" in titles


@pytest.mark.parametrize(("mark", "says"), [
    (WAITING, SAYS),
    (OVERDUE, "Describes work not committed when it was written (on top of commit 0123456789ab): a.py, b.py, "
              "c.py and 1 more — still not on this line seven days later; review was asked."),
    (UNREAD, "Whether this describes work not committed yet is unknown: its writer's tree could not be read."),
    (uncommitted_payload("read", "", ["x.py"], ""), "Describes work not committed when it was written: x.py — "
                                                   "not on this line yet."),
])
def test_the_hook_and_the_mcp_surfaces_word_it_alike(mark: dict[str, Any], says: str) -> None:
    """One sentence over every shape the producer gives — and the Read hook's line is that sentence."""
    assert uncommitted_sentence(mark) == says
    assert _hook()._told({"uncommitted": mark}) == [says]  # noqa: SLF001


class TestTheHook:
    @pytest.mark.parametrize("where", ["whole", "titled", "named"])
    def test_every_way_the_hook_names_an_entry_says_it(self, where: str) -> None:
        hook = _hook()
        entry = _entry("work", WAITING)
        if where == "named":
            assert SAYS in hook._history_clause(entry)
        else:
            assert hook._mark_lines(entry) == [f"    {SAYS}"], where

    def test_an_entry_with_nothing_waiting_gets_nothing_beside_it(self) -> None:
        hook = _hook()
        assert hook._mark_lines(_entry("design")) == []
        assert hook._history_clause(_entry("design")) == ""


def test_the_real_hook_render_says_it_beside_every_entry_it_names(tmp_path: Path) -> None:
    """The whole render (mcp-server's, HK-1.2), on more entries than its knowledge budget holds whole: some
    shown, some titled, some only named — and every one says what it waits for."""
    short, long = "WHAT THE NEW SCRIPT DOES. ", "WHAT THE NEW SCRIPT DOES. " * 400
    payload = {"knowledge": [
        {"type": "note", "title": f"entry-{i}", "content": short if i < 3 else long,
         "fqn": f"knowledge/note/{i}", "target": "x.py", "uncommitted": WAITING}
        for i in range(30)
    ]}
    rendered = render_file_context(payload, FileContextRequest()).text
    lines = rendered.splitlines()

    named = [i for i, line in enumerate(lines) if line.startswith("  [Knowledge/note] entry-")]
    assert named, "the render named no entry"
    assert any("not shown here" in lines[i] for i in named), "the input reached no titled or named tier"
    assert any("not shown here" not in lines[i] for i in named), "the input reached no whole tier"
    for i in named:
        beside = lines[i] + (lines[i + 1] if i + 1 < len(lines) else "")
        assert "Describes work not committed when it was written (on top of commit 0123456789ab)" in beside, lines[i]
