"""A search that FAILED an agent is read off its stream (ADR-195, KC-2.4, R-KR-12).

The knowledge reviewer finds what it needs with Council's tools. A tool that answers with an error
is a defect of the tool, and the reviewer cannot be trusted to say so — so the runner reads it
itself: every ``tool_result`` with ``is_error: true`` whose ``tool_use`` called an MCP tool, with
the call's arguments and what came back.

Kept apart from `refused_tools`: a tool the agent was not GIVEN is a request for the tool surface
("No such tool available"), a tool that was given and broke is a defect. A local ``Read`` of a
missing file is the agent's mistake, not a search tool's, and is not reported.
"""

from __future__ import annotations

import json

import pytest
from agent_job_worker.agent_runner import FailedToolCall, failed_tool_calls

pytestmark = pytest.mark.requirement("R-KR-12")


def _use(tool_id: str, name: str, arguments: dict[str, object]) -> str:
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": tool_id, "name": name, "input": arguments},
    ]}})


def _result(tool_id: str, content: object, *, is_error: bool | None) -> str:
    block: dict[str, object] = {"type": "tool_result", "tool_use_id": tool_id, "content": content}
    if is_error is not None:
        block["is_error"] = is_error
    return json.dumps({"type": "user", "message": {"content": [block]}})


def test_an_mcp_tool_that_answered_with_an_error_is_named_with_its_call() -> None:
    stdout = "\n".join([
        _use("t1", "mcp__ai-council__search_code", {"query": "parse_x"}),
        _result("t1", [{"type": "text", "text": "Error: gateway answered 500"}], is_error=True),
    ])

    assert failed_tool_calls(stdout) == (FailedToolCall(
        tool="mcp__ai-council__search_code", arguments='{"query": "parse_x"}',
        error="Error: gateway answered 500",
    ),)


def test_a_successful_call_a_local_read_and_a_removed_tool_are_not_defects() -> None:
    stdout = "\n".join([
        _use("ok", "mcp__ai-council__get_knowledge", {"fqn": "k"}),
        _result("ok", [{"type": "text", "text": "Error handling is described below"}], is_error=None),
        _use("read", "Read", {"file_path": "/nope"}),
        _result("read", "File does not exist.", is_error=True),
        _use("gone", "mcp__ai-council__store_knowledge", {}),
        _result(
            "gone",
            "<tool_use_error>Error: No such tool available: mcp__ai-council__store_knowledge"
            "</tool_use_error>",
            is_error=True,
        ),
    ])

    assert failed_tool_calls(stdout) == ()


def test_a_result_for_a_call_never_seen_and_a_garbled_line_are_skipped() -> None:
    stdout = "\n".join([
        "not json at all",
        _result("unknown", "Error: boom", is_error=True),
        _use("t2", "mcp__ai-council__grep_code", {"pattern": "a" * 1000}),
        _result("t2", "Error: " + "x" * 2000, is_error=True),
    ])

    [failed] = failed_tool_calls(stdout)
    assert failed.tool == "mcp__ai-council__grep_code"
    assert len(failed.arguments) <= 300 and len(failed.error) <= 300
