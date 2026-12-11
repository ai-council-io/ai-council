"""A question or plan the CLI asks through a control-surface tool leaves no tool rows.

``AskUserQuestion`` and ``ExitPlanMode`` reach the person as a question / plan
card (``question_raised``). Their ``tool_use`` was already kept out of the
stream; their ``tool_result`` was not, so every answered question and every
approved plan left a bare "1 lines" / "106 lines" row under its card (task
6a5c67d4, 2026-11-16: rows 100 and 108 of its transcript).
"""

from __future__ import annotations

import json

from claude_bridge.claude_code_runner import StreamLineParser, parse_stream_line
from claude_bridge.protocol import ServerMessage


def _assistant(*blocks: dict[str, object]) -> str:
    return json.dumps({"type": "assistant", "message": {"content": list(blocks)}})


def _tool_use(tool_id: str, name: str) -> dict[str, object]:
    return {"type": "tool_use", "id": tool_id, "name": name, "input": {}}


def _results(*tool_ids: str) -> str:
    return json.dumps({
        "type": "user",
        "message": {"content": [
            {"type": "tool_result", "tool_use_id": tid, "content": "ok"}
            for tid in tool_ids
        ]},
    })


def _types_and_ids(msgs: list[ServerMessage] | None) -> list[tuple[object, object]]:
    return [(m.get("type"), m.get("tool_use_id")) for m in msgs or []]


def test_the_result_of_a_hidden_tool_is_hidden_too() -> None:
    parse = StreamLineParser()
    started = parse(_assistant(
        _tool_use("q1", "AskUserQuestion"),
        _tool_use("p1", "ExitPlanMode"),
        _tool_use("b1", "Bash"),
    ))
    assert _types_and_ids(started) == [("tool_start", "b1")]

    finished = parse(_results("q1", "p1", "b1"))
    assert _types_and_ids(finished) == [("tool_result", "b1")]


def test_an_ordinary_tool_keeps_both_rows() -> None:
    # Control: the parser must not swallow results it was never told to hide.
    parse = StreamLineParser()
    parse(_assistant(_tool_use("e1", "Edit")))
    assert _types_and_ids(parse(_results("e1"))) == [("tool_result", "e1")]


def test_each_parser_remembers_only_its_own_session() -> None:
    first = StreamLineParser()
    first(_assistant(_tool_use("q1", "AskUserQuestion")))
    second = StreamLineParser()
    assert _types_and_ids(second(_results("q1"))) == [("tool_result", "q1")]


def test_the_stateless_parser_still_reads_a_line_on_its_own() -> None:
    assert parse_stream_line("") == []
    assert parse_stream_line("{not json") is None
    assert _types_and_ids(parse_stream_line(_results("x1"))) == [("tool_result", "x1")]
