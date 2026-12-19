"""R-KR-47 on every surface: an entry a ticket's distillation wrote reaches its reader as history — the
ticket's number and date beside it — on `brief_me_on`, `get_knowledge`, `list_knowledge` and the Read
hook, in one set of words.

Since CD-1 its BODY travels only where the reader asked for it (`get_knowledge`): `brief_me_on` names it
with its ticket, and the Read hook counts every history about a file on one line carrying the mark
(`tests/unit/test_hooks/test_a_ticket_history_arrives_as_a_count.py` holds the rest of the hook).

The history is built by graph-service's producer (`claim_delivery.history_payload`, what
`ticket_history` returns) and pushed through the real hops: rag-service's constructor of the wire
item, the gateway's mapper of it and its response models, the renderers.

WHAT TURNS THESE RED: the history said after the body, or not at all; an entry a person wrote called
history; rag-service, the gateway or a response model dropping it; the brief carrying a history's body
or naming it without its ticket; the listing without a badge; the hook and the MCP surfaces wording it
apart; a hook render naming a history one by one, or counting them without the mark.
"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from api_gateway.schemas.enforcement import BriefMeOnResponse
from api_gateway.schemas.knowledge import KnowledgeListResponse
from graph_service.domain.claim_delivery import history_payload
from mcp_server.hook_delivery import file_context
from mcp_server.hook_delivery.file_context import FileContextRequest, render_file_context
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.formatters import history_sentence
from mcp_server.tools.knowledge_tool import _format_knowledge_entry, _format_knowledge_list

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
METHOD = "python_function/ai-council.services.api.routes.Router.get"

pytestmark = pytest.mark.requirement("R-KR-47")

ONE = history_payload([{"number": "4412", "url": "https://t/4412", "date": "2026-09-14T10:30:00Z"}], "2026-09-20")
UNLINKED = history_payload([{"number": "77"}], "2026-09-20T08:00:00+00:00")
ASSEMBLY = history_payload([{"number": "10", "date": "2026-08-01"}, {"number": "12", "date": "2026-08-03"}], "")
NONE_KNOWN = history_payload([], "2026-09-20")


def _fqn(name: str) -> str:
    return f"{PID}::knowledge/note/{name}"


def _entry(name: str, history: dict[str, Any] | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "fqn": _fqn(name), "type": "note", "title": f"{name} title", "content": f"BODY-{name} text",
        "content_hash": f"h-{name}", "matched_by": ["Router.get"], "branches": ["main"],
    }
    if history is not None:
        entry["history"] = history
    return entry


def _brief(*entries: dict[str, Any]) -> str:
    data = BriefMeOnResponse.model_validate({
        "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": list(entries),
    }).model_dump()
    return _fmt_brief(data)


def _hook() -> ModuleType:
    """The Read hook's renderer — mcp-server's own since HK-1.2 (`hook_delivery.file_context`)."""
    return file_context


SAYS = "History, not how the code works now: distilled from ticket #4412 (updated 2026-09-14)."


class TestTheBrief:
    def test_a_ticket_entry_is_named_with_its_ticket_and_never_carried_whole(self) -> None:
        """CD-1: the brief names it — title, ticket, address — and the body is one get_knowledge away."""
        out = _brief(_entry("fix", ONE), _entry("design"))

        assert "BODY-fix" not in out, "a history's body was carried"
        named = next(line for line in out.splitlines() if 'title="fix title"' in line)
        assert named.lstrip().startswith("<knowledge_omitted ") and 'history="4412"' in named, named
        assert 'read_with="get_knowledge"' in named
        assert "BODY-design" in out, "control: an entry a person wrote is carried whole"
        assert "history=" not in next(line for line in out.splitlines() if 'title="design title"' in line)

    def test_the_room_a_history_leaves_goes_to_no_other_body(self) -> None:
        """Decision β of CD-1: the budget is priced with the histories, so an entry a person wrote that
        did not fit beside them is still named, not carried — exactly as before."""
        from mcp_server.tools.response_budget import KNOWLEDGE_RESPONSE_BUDGET_CHARS  # noqa: PLC0415

        heavy = _entry("fix", ONE)
        heavy["content"] = "H" * (KNOWLEDGE_RESPONSE_BUDGET_CHARS - 100)
        written = _entry("design")
        written["content"] = "W" * 500

        out = _brief(heavy, written)

        line = next(line for line in out.splitlines() if 'title="design title"' in line)
        assert line.lstrip().startswith("<knowledge_omitted "), "the history's room was spent on a body"

    def test_the_history_crosses_rag_and_the_gateway_to_the_renderer(self) -> None:
        from api_gateway.routes.enforcement import _knowledge_item as gateway_item  # noqa: PLC0415
        from rag_service.servicer import _knowledge_item as rag_item  # noqa: PLC0415

        item = gateway_item(rag_item(_entry("fix", ONE)))
        data = BriefMeOnResponse.model_validate({
            "target_fqn": f"{PID}::{METHOD}", "target_type": "Function", "knowledge": [item.model_dump()],
        }).model_dump()

        assert item.history == ONE
        assert 'history="4412"' in _fmt_brief(data)
        assert gateway_item(rag_item(_entry("design"))).history is None


def test_the_ticket_status_and_age_warning_precede_a_contradictory_note_on_every_read() -> None:
    history = history_payload([{
        "number": "50168", "status": "Closed as not planned", "date": "2026-11-16T15:00:00Z",
        "secondary": True, "closed_with_proposed_tag": True,
    }], "2026-11-16T14:00:00Z")
    entry = _entry("old", history)
    entry["tags"] = ["state=proposed"]
    detail = _format_knowledge_entry(entry["fqn"], entry)
    listing = _format_knowledge_list({"entries": [entry], "total": 1})
    for surface in (listing, detail, _brief(entry)):
        assert "Closed as not planned" in surface and "ticket updated after note" in surface
        assert "not the primary note" in surface
        assert "closed ticket still tagged proposed" in surface
    assert detail.index("Closed as not planned") < detail.index("BODY-old")
    assert listing.index("Closed as not planned") < listing.index("state=proposed")


@pytest.mark.parametrize(("state", "label"), [
    ("pending", "note refresh pending"),
    ("stale", "ticket unavailable"),
])
def test_tracker_text_is_escaped_and_older_updates_are_not_marked_newer(state: str, label: str) -> None:
    history = history_payload([{
        "number": "5", "date": "2026-12-15T12:30:00+03:00", "status": "A < B & C",
        "distill_state": state,
    }], "2026-12-15T10:00:00Z")
    entry = _entry("past", history)
    for surface in (_brief(entry), _format_knowledge_entry(entry["fqn"], entry),
                    _format_knowledge_list({"entries": [entry], "total": 1})):
        assert "A &lt; B &amp; C" in surface and label in surface
        assert "ticket updated after note" not in surface


class TestGetKnowledge:
    def test_the_history_is_said_above_the_whole_body(self) -> None:
        out = _format_knowledge_entry(_fqn("fix"), _entry("fix", ONE))

        assert SAYS in out and out.index(SAYS) < out.index("BODY-fix")


class TestTheListing:
    def test_a_ticket_row_carries_its_ticket_and_a_row_a_person_wrote_none(self) -> None:
        data = KnowledgeListResponse.model_validate({
            "entries": [_entry("fix", ONE), _entry("design")], "total": 2,
        }).model_dump()

        out = _format_knowledge_list(data)

        titles = {line.strip() for line in out.splitlines() if "<title>" in line}
        assert "<title> [HISTORY #4412]fix title</title>" in titles
        assert "<title>design title</title>" in titles


@pytest.mark.parametrize(("history", "says"), [
    (ONE, SAYS),
    (UNLINKED, "History, not how the code works now: distilled from ticket #77."),
    (ASSEMBLY, "History, not how the code works now: distilled from tickets #10 (updated 2026-08-01), "
               "#12 (updated 2026-08-03)."),
    (NONE_KNOWN, "History, not how the code works now: distilled from a ticket, written 2026-09-20."),
])
def test_the_hook_and_the_mcp_surfaces_word_it_alike(history: dict[str, Any], says: str) -> None:
    """One mark over every shape the producer gives: the hook's count line opens with the words the
    MCP sentence opens with."""
    assert history_sentence(history) == says
    assert says.startswith(f"{_hook().HISTORY_MARK}: ")


class TestTheHook:
    def test_no_line_beside_an_entry_speaks_for_a_history(self) -> None:
        """CD-1: the render never reaches a history one by one, so nothing beside an entry says it."""
        hook = _hook()
        assert hook._mark_lines(_entry("fix", ONE)) == []
        assert hook._history_clause(_entry("fix", ONE)) == ""

    def test_an_entry_a_person_wrote_gets_nothing_beside_it(self) -> None:
        hook = _hook()
        assert hook._mark_lines(_entry("design")) == []
        assert hook._history_clause(_entry("design")) == ""


def test_the_real_hook_render_counts_them_with_the_mark(tmp_path: Path) -> None:
    """The whole render (mcp-server's, HK-1.2), on more histories than its knowledge budget holds whole:
    none is shown, titled or named — one line counts them all and says they are a ticket's history."""
    short, long = "WHAT WAS DONE FOR THE TICKET. ", "WHAT WAS DONE FOR THE TICKET. " * 400
    payload = {"knowledge": [
        {"type": "note", "title": f"entry-{i}", "content": short if i < 3 else long,
         "fqn": f"knowledge/note/{i}", "target": "x.py", "history": ONE}
        for i in range(30)
    ]}
    rendered = render_file_context(payload, FileContextRequest()).text
    lines = rendered.splitlines()

    assert not [line for line in lines if "entry-" in line or "WHAT WAS DONE" in line], "a history was shown"
    counts = [line for line in lines if line.startswith("  [Knowledge/history] 30 entries distilled from tickets")]
    assert len(counts) == 1 and "History, not how the code works now" in counts[0], rendered[:400]
