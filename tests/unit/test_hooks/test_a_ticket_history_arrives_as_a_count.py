"""CD-1: an entry a ticket's distillation wrote reaches the Read/Edit hook as ONE count line — never as a
body, a title or a name — and the entries a person wrote arrive exactly as they did.

The history is the producer's own (`graph_service.domain.claim_delivery.history_payload`, what
`ticket_history` puts beside an entry); the render is mcp-server's (`hook_delivery.file_context`,
HK-1.2) asked the way `context.sh` asks — the wide channel with the inline cap beside it.

Measured on keycloak-bench before this (`knowledge/note/572982348c904182ac21d13f6d6f807c`): the hooks
carried 894 history bodies over nine runs and the agent named the ticket of 11; 139 of the 148 refused
calls that delivered a queued render would have fitted inline without those bodies.

WHAT TURNS THESE RED: a history body, title or name in the render; no count line, or one without the
history mark or the instrument's "named" marker; a written entry raised to a better tier with the room
the histories left (the room is not spent — decision β of CD-1, as KC-1.1 did); a render that went to
the queue only for its histories still over the inline cap; the header's arithmetic left open; the
render report or the shown-ledger filing a history as delivered whole.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from graph_service.domain.claim_delivery import history_payload
from mcp_server.hook_delivery import file_context
from mcp_server.hook_delivery.file_context import FileContextRequest, ReportAddress

from tests.unit.test_hooks.file_context_route import Laid, rendered

REPO = Path(__file__).resolve().parents[3]
PID = "8d1f2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
INLINE = 8000

TICKET = history_payload([{"number": "4412", "url": "https://t/4412", "date": "2026-09-14T10:30:00Z"}], "2026-09-20")


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"cd1_{name}", REPO / "scripts" / "internal" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _entry(name: str, size: int, *, history: dict[str, Any] | None = None) -> dict[str, Any]:
    marker = f"BODY-{name} "
    entry: dict[str, Any] = {
        "fqn": f"{PID}::knowledge/note/{name}", "type": "note", "title": f"{name} title",
        "content": (marker * (size // len(marker) + 1))[:size], "content_hash": f"h-{name}",
        "matched_by": ["src/x.py"],
    }
    if history is not None:
        entry["history"] = history
    return entry


#: Three histories ranked first and heavy enough to take the knowledge budget, then a written entry
#: the budget cannot also carry whole, then a small written one it can.
HISTORIES = [_entry(f"a{i}", 3900, history=TICKET) for i in range(1, 5)]
WRITTEN_LONG = _entry("b1", 3400)
WRITTEN_SHORT = _entry("b2", 200)
PAYLOAD = [*HISTORIES, WRITTEN_LONG, WRITTEN_SHORT]


def _laid(knowledge: list[dict[str, Any]], *, reader: ReportAddress | None = None) -> Laid:
    """The server's render (HK-1.2) as `context.sh` asks for it: the wide channel, with the inline
    channel's cap beside it; its accounts laid out as the hook keeps them."""
    request = FileContextRequest(budget=180_000, total=180_000, inline=INLINE, reader=reader)
    return rendered({"knowledge": knowledge, "delivery_id": "d-1"}, request)


def _render(tmp_path: Path, knowledge: list[dict[str, Any]]) -> str:  # noqa: ARG001
    text = _laid(knowledge).text
    return text + "\n" if text else ""


class TestTheRender:
    def test_no_history_arrives_as_a_body_a_title_or_a_name(self, tmp_path: Path) -> None:
        out = _render(tmp_path, PAYLOAD)

        assert "BODY-a" not in out, "a history body was delivered"
        for history in HISTORIES:
            assert history["title"] not in out, "a history was named by its title"
            assert history["fqn"].split("::", 1)[1] not in out, "a history was named by its address"

    def test_one_line_counts_them_and_says_they_are_history(self, tmp_path: Path) -> None:
        hook = file_context
        out = _render(tmp_path, PAYLOAD)

        counts = [line for line in out.splitlines() if line.startswith("  [Knowledge/history] ")]
        assert len(counts) == 1, out[:600]
        line = counts[0]
        assert line.startswith("  [Knowledge/history] 4 entries distilled from tickets apply here")
        assert "History, not how the code works now" in line, "R-KR-47: the count carries the mark"
        assert hook.NAMED_MARK in line, "the instrument files it by this marker"
        assert "brief_me_on" in line and "get_knowledge" in line, "it says how to read them"

    def test_the_header_accounts_for_them(self, tmp_path: Path) -> None:
        out = _render(tmp_path, PAYLOAD)

        header = next(line for line in out.splitlines() if line.startswith("  Knowledge: "))
        assert header.startswith("  Knowledge: 6 entries apply here — 1 in full, 1 named below."), header
        assert " 4 of them are ticket history, counted on the line below." in header, header

    def test_a_person_s_entries_arrive_as_they_did(self, tmp_path: Path) -> None:
        """Decision β: the tiers are allocated over every entry, histories included, exactly as before
        — the room the histories leave is not given to other bodies."""
        # The budget `_render`'s channel gives the tiers: knowledge's own share, less the header's reserve.
        hook = file_context
        before_whole, before_middle, _ = hook._by_tier(PAYLOAD, 11500)  # noqa: SLF001
        alone_whole, _, _ = hook._by_tier([WRITTEN_LONG, WRITTEN_SHORT], 11500)  # noqa: SLF001
        # The input discriminates: allocated without the histories, the long entry would arrive whole.
        assert WRITTEN_LONG in alone_whole
        assert WRITTEN_LONG in [k for k, _ in before_middle] and WRITTEN_SHORT in before_whole

        out = _render(tmp_path, PAYLOAD)

        assert "BODY-b2" in out, "the short written entry arrives whole, as before"
        assert "BODY-b1" not in out, "the long written entry was raised with the histories' room"
        long_line = next(line for line in out.splitlines() if "b1 title" in line)
        assert hook.NAMED_MARK in long_line, "it stays named by title and address, as before"

    def test_a_render_queued_only_for_its_histories_fits_the_inline_channel(self, tmp_path: Path) -> None:
        with_bodies = sum(len(k["content"]) for k in HISTORIES)
        assert with_bodies > INLINE, "the input must have gone to the queue for its histories"

        out = _render(tmp_path, PAYLOAD)

        assert len(out.rstrip("\n")) <= INLINE, len(out)

    def test_nothing_changes_where_there_is_no_history(self, tmp_path: Path) -> None:
        out = _render(tmp_path, [WRITTEN_LONG, WRITTEN_SHORT])

        assert "[Knowledge/history]" not in out
        assert "ticket history" not in out
        assert "BODY-b1" in out and "BODY-b2" in out


class TestWhatIsRecorded:
    def test_the_instrument_files_the_count_line_as_named(self, tmp_path: Path) -> None:
        audit = _load("delivery_audit")
        out = _render(tmp_path, PAYLOAD)

        items = audit.knowledge_items(out)
        count = [item for item in items if item[3].startswith("[Knowledge/history] ")]
        assert len(count) == 1 and count[0][0] == "named", items
        assert all(item[0] != "whole" or "BODY-a" not in item[3] for item in items)

    def test_the_render_report_files_no_history_as_whole(self, tmp_path: Path) -> None:  # noqa: ARG002
        report = _laid(PAYLOAD, reader=ReportAddress(session_id="s-cd1", project_id=PID)).report
        assert report is not None, "control: the render reports"

        tiers = report["payload"]
        histories = {k["fqn"] for k in HISTORIES}
        assert not histories & set(tiers["whole"].split(",")), tiers
        assert histories <= set(tiers["not_shown"].split(",")), tiers
        assert WRITTEN_SHORT["fqn"] in tiers["whole"].split(","), "control: a written body is filed whole"

    def test_the_ledger_of_what_was_shown_holds_no_history(self, tmp_path: Path) -> None:  # noqa: ARG002
        shown = _laid(PAYLOAD).knowledge
        assert not any(k["fqn"] in shown for k in HISTORIES), shown
        assert WRITTEN_SHORT["fqn"] in shown, "control: a written body is recorded"


@pytest.mark.parametrize("n", [1, 2])
def test_the_count_is_said_in_the_right_number(tmp_path: Path, n: int) -> None:
    out = _render(tmp_path, [_entry(f"c{i}", 100, history=TICKET) for i in range(n)])

    line = next(line for line in out.splitlines() if line.startswith("  [Knowledge/history] "))
    expected = (
        "1 entry distilled from tickets applies here" if n == 1 else "2 entries distilled from tickets apply here"
    )
    assert line.startswith(f"  [Knowledge/history] {expected}"), line
