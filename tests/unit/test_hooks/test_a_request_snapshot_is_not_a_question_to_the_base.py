"""A knowledge tool NAMED in the transcript is not a question to the base; only the agent's own call is.

Claude Code 2.1.33x writes, beside the records of the turn, snapshots of every request it sends the
model: `api-request-shape` (the definitions of every tool, descriptions included) and
`api-request-blob` (whole messages). The KB-first gate used to take any line holding
`"name":"mcp__ai-council__<tool>"` for a call and look for the place's name anywhere in that line,
so a snapshot opened a place nobody had asked about. Measured 2026-11-27 on Windows
(`knowledge/note/6b507fa117124786ac251e08a0e38c4c`): with every MCP definition in each request, the
very first Grep of the session passed as "KB already consulted about scripts (transcript)".

The snapshot shapes below are those of real lines of a Claude Code 2.1.332 transcript (keys read off
the file; texts shortened to what the case needs).
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_hooks.gate_stand import GateStand, read_of, refused

PLACE = "services/api"


def _shape_naming_the_place() -> dict:
    """An `api-request-shape` line: the request's tools, a knowledge tool among them, its description
    naming the place."""
    return {"type": "api-request-shape", "sessionId": "s", "shapeHash": "h", "timestamp": "t",
            "version": "2.1.332", "shape": {
                "system": [{"type": "text", "text": f"Project rules: see {PLACE}/README"}],
                "tools": [{"name": "mcp__ai-council__brief_me_on",
                           "description": f"Answers what the base holds, e.g. {PLACE}/x.py.",
                           "input_schema": {"type": "object"}, "eager_input_streaming": True}]}}


def _blob_of_a_call_elsewhere() -> dict:
    """An `api-request-blob` line: a message of the history, a knowledge call about ANOTHER place
    beside text naming this one."""
    return {"type": "api-request-blob", "sessionId": "s", "hash": "b", "message": {
        "role": "assistant", "content": [
            {"type": "text", "text": f"Next I will read {PLACE}."},
            {"type": "tool_use", "id": "toolu_x", "name": "mcp__ai-council__brief_me_on",
             "input": {"target": "ui/x.tsx"}}]}}


def _the_agent_asked_about_the_place() -> dict:
    return {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_kb", "name": "mcp__ai-council__brief_me_on",
         "input": {"target": PLACE}}]}}


def _read(stand: GateStand) -> dict:
    return stand.run("Read", read_of(stand.proj / PLACE / "x.py"))


def test_a_snapshot_of_the_tools_does_not_open_the_place(tmp_path: Path) -> None:
    stand = GateStand(tmp_path)
    stand.write(stand.parent, _shape_naming_the_place())
    assert refused(_read(stand)), "a request's tool definitions opened the place as if the agent had asked"


def test_a_snapshot_of_a_message_does_not_open_the_place(tmp_path: Path) -> None:
    stand = GateStand(tmp_path)
    stand.write(stand.parent, _blob_of_a_call_elsewhere())
    assert refused(_read(stand)), "a request's copy of the history opened the place as if the agent had asked"


def test_the_agent_s_own_question_still_opens_it(tmp_path: Path) -> None:
    """The positive control: the same transcript plus the agent's own call about the place."""
    stand = GateStand(tmp_path)
    stand.write(stand.parent, _shape_naming_the_place(), _blob_of_a_call_elsewhere(),
                _the_agent_asked_about_the_place())
    assert not refused(_read(stand))


def test_a_snapshot_is_not_counted_as_a_question(tmp_path: Path) -> None:
    """The refusal tells the agent how many times it asked in this window; a snapshot is none.

    The snapshot here names no place, so the gate refuses either way and only its count can differ."""
    stand = GateStand(tmp_path)
    blob = _blob_of_a_call_elsewhere()
    blob["message"]["content"] = blob["message"]["content"][1:]
    stand.write(stand.parent, blob)
    out = _read(stand)
    assert refused(out)
    assert "You have asked the knowledge base" not in out["permissionDecisionReason"], out
