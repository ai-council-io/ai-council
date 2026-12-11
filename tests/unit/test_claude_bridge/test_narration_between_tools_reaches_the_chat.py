"""What the model says between tool calls reaches the chat even when the API returns it as narration.

With thinking on, claude (2.1.318+) asks the API for ``thinking.display: "updates"``; the server then
returns the prose the model writes between tool calls as a ``thinking`` block, and the CLI lists
those blocks in the frame's ``narration_block_indexes``. The bridge used to drop every ``thinking``
block, so a person's mid-turn "how is it going?" was answered and the answer never reached them
(conversation 67ee862c, 2026-11-12; ``knowledge/note/3456d30b406c4a5e8be1d506aef10df7``).

The stream was recorded from claude 2.1.323 in Mode 5
(``fixtures/claude_2_1_323_message_answered_as_narration.jsonl``): a six-step turn, and "Как
успехи?" written to stdin with our uuid after the second tool call. The CLI answered it as the turn's
only narration block. Only the subprocess is replaced; the parser, the session and the persister are
the real ones, and what counts as narration is read off the recording, not restated here.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, cast

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.main import _IncrementalTurnPersister
from claude_bridge.turn_lifecycle import QueuedMessage

from tests.unit.test_claude_bridge.test_a_message_said_into_a_running_turn import (
    _drive,
    _first,
    _session,
)
from tests.unit.test_claude_bridge.test_incremental_persist import _FakeOutbox

SAID_ID = "33333333-3333-4333-8333-333333333333"
SAID = "Как успехи?"
_FIXTURE = Path(__file__).parent / "fixtures" / "claude_2_1_323_message_answered_as_narration.jsonl"


def _lines() -> list[str]:
    return _FIXTURE.read_text().splitlines()


def _narrated(lines: list[str]) -> list[str]:
    """The texts the CLI itself marked as narration, in stream order."""
    out = []
    for line in lines:
        frame = json.loads(line)
        if frame.get("type") != "assistant":
            continue
        content = frame["message"]["content"]
        for i in frame.get("narration_block_indexes") or []:
            block = content[i]
            if block.get("type") == "thinking" and block.get("thinking", "").strip():
                out.append(block["thinking"])
    return out


def _without_the_verdict(lines: list[str]) -> list[str]:
    """The same stream from a CLI that does not mark narration: every thinking block is reasoning."""
    out = []
    for line in lines:
        frame = json.loads(line)
        frame.pop("narration_block_indexes", None)
        out.append(json.dumps(frame, ensure_ascii=False))
    return out


async def _persisted(lines: list[str]) -> list[dict[str, Any]]:
    session, reader, _ = _session()
    await session.open_turn("Прочитай n1.txt … n6.txt по одному и вычисли, что напечатает каждый")

    async def speak() -> None:
        assert await session.speak(SAID, SAID_ID)

    sink, _ = await _drive(session, reader, lines, {_first(lines, "command_lifecycle"): speak})
    outbox = _FakeOutbox()
    auth = AuthInfo(user_id="u1", email="u@e.test", company_id="co-1")
    persister = _IncrementalTurnPersister(cast("Any", outbox), "c1", auth, "prid-first", logging.getLogger("t"))
    persister.said = {SAID_ID: QueuedMessage(
        frame={"type": "user_message", "content": SAID, "prompt_request_id": SAID_ID}, ws=None, writer=auth,
    )}
    for event in sink:
        await persister.on_event(cast("Any", event))
    return outbox.rows


def _notes(rows: list[dict[str, Any]]) -> list[str]:
    return [r["content"] for r in rows if r["kind"] == "assistant_text" and (r.get("payload") or {}).get("narration")]


def test_the_recording_holds_the_case() -> None:
    """Positive control: the fixture really answers the message as narration, once."""
    assert len(_narrated(_lines())) == 1


@pytest.mark.asyncio
async def test_every_narration_block_becomes_one_note_row() -> None:
    rows = await _persisted(_lines())
    assert _notes(rows) == _narrated(_lines())
    for row in rows:
        if (row.get("payload") or {}).get("narration"):
            assert row["payload"] == {"interim": True, "narration": True}, "a note, never the answer"


@pytest.mark.asyncio
async def test_the_answer_to_the_message_said_mid_turn_stands_right_under_it() -> None:
    rows = await _persisted(_lines())
    kinds = [(r["kind"], r.get("content", ""), r.get("prompt_request_id")) for r in rows]
    said_at = kinds.index(("user_message", SAID, SAID_ID))
    notes_at = [i for i, r in enumerate(rows) if (r.get("payload") or {}).get("narration")]
    assert notes_at, "the answer to the message said mid-turn was not written"
    note_at = notes_at[0]
    next_tool = next(i for i, r in enumerate(rows) if i > said_at and r["kind"] == "tool_start")
    assert said_at < note_at < next_tool
    assert rows[note_at]["prompt_request_id"] == SAID_ID, "the note belongs to the message it answers"


@pytest.mark.asyncio
async def test_thinking_the_cli_did_not_mark_is_not_shown() -> None:
    rows = await _persisted(_without_the_verdict(_lines()))
    assert _notes(rows) == []
    shown = "".join(r.get("content", "") for r in rows)
    for text in _narrated(_lines()):
        assert text not in shown, "unmarked thinking is reasoning, and reasoning stays out of the chat"


@pytest.mark.asyncio
async def test_plain_text_between_tools_stays_an_interim_note() -> None:
    rows = await _persisted(_lines())
    texts = [r for r in rows if r["kind"] == "assistant_text" and not (r.get("payload") or {}).get("narration")]
    assert len(texts) >= 2
    *between, last = texts
    assert all(r.get("payload") == {"interim": True} for r in between)
    assert last.get("payload") is None, "the closing text is the answer"
