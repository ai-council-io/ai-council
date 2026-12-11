"""`council-hooks knowledge-read` keys what the MCP tools ACTUALLY print, not what a fixture says they print.

KC-0.4: after `get_knowledge` or `brief_me_on`, the hook records the entries the answer handed over
whole, and the next Read sends them as `held`. Its parser (`council-hooks/src/tool_answer.rs`) leans on four
things the tools write — the project-scoped fqn and the version on a whole entry, the window marker
on a partial body, the draft marker in the body's place, and the separate element for an entry a
brief only names. Every one of those is written by mcp-server's renderers, so the fixture here is
their OUTPUT: `_format_knowledge_entry` and `_fmt_brief`, run on the rows graph-service sends.
The hand-built XML next door (`test_the_reader_holds_what_it_was_shown_whole.py`) could not see a
renderer that stopped writing one of them — it would keep passing on the author's belief.
"""

from __future__ import annotations

from ai_council_shared.knowledge_redelivery import delivery_key
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.knowledge_tool import KNOWLEDGE_BODY_WINDOW_CHARS, _format_knowledge_entry

from tests.council_hooks_program import held_after_read

PID = "5d0c7a4e-2b9f-4c61-8e3a-91f0b6d2c4a7"
FULL = f"{PID}::knowledge/decision/{'a' * 32}"
SHORT = FULL.split("::", 1)[1]
VERSION = "c" * 64


def _row(content: str = "the body", **extra: object) -> dict[str, object]:
    """A knowledge row as graph-service sends it to the gateway: full fqn and the body's version."""
    return {"fqn": FULL, "type": "decision", "format": "markdown", "title": "t", "content": content,
            "content_hash": VERSION, "tags": [], "affected_patterns": [], **extra}


def test_a_whole_get_knowledge_answer_is_keyed_by_the_entry_it_found() -> None:
    """Asked by the SHORT form — the one hooks print and agents pass — the answer must still name the
    full fqn, or the reader would hold a key the server never computes."""
    printed = _format_knowledge_entry(SHORT, _row())
    assert held_after_read("get_knowledge", printed) == [(FULL, delivery_key(FULL, VERSION))]


def test_a_window_of_a_long_body_is_not_a_whole_read() -> None:
    printed = _format_knowledge_entry(SHORT, _row("x" * (KNOWLEDGE_BODY_WINDOW_CHARS + 5_000)))
    assert "<body_window" in printed, "the control: the renderer must have windowed this body"
    assert held_after_read("get_knowledge", printed) == []


def test_the_draft_shown_in_the_body_s_place_is_not_the_entry() -> None:
    draft = {"content_hash": "d" * 64, "captured_at": "2026-09-01T00:00:00Z", "title": "draft",
             "content": "machine text"}
    printed = _format_knowledge_entry(SHORT, _row(promoted_from_hash="d" * 64, draft_history=[draft]),
                                      draft_history=True)
    assert "machine text" in printed, "the control: the renderer must have shown the draft"
    assert held_after_read("get_knowledge", printed) == []


def test_a_brief_keys_what_it_carried_whole_and_not_what_it_named() -> None:
    heavy = {**_row("y" * 600_000), "fqn": f"{PID}::knowledge/note/{'b' * 32}", "title": "heavy"}
    printed = _fmt_brief({"target_fqn": "file/services/x.py", "target_type": "File",
                          "knowledge": [_row(), heavy]})
    assert "<knowledge_omitted" in printed, "the control: the heavy entry must have been only named"
    assert held_after_read("brief_me_on", printed) == [(FULL, delivery_key(FULL, VERSION))]
