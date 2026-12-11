"""Tests for Claude CLI subprocess management and stream parsing."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from claude_bridge.chat_policy import ANALYST, OPERATOR, ChatPolicy, FriendlyProject
from claude_bridge.claude_code_runner import (
    _MCP_KNOWN_OK_STATUSES,
    _MCP_TERMINAL_FAILURE_STATUSES,
    ClaudeCodeRunner,
    ExecTarget,
    build_claude_command,
    parse_stream_line,
)
from claude_bridge.config import BridgeSettings
from claude_bridge.protocol import ServerMessage, ToolStartResponse
from claude_bridge.runner_protocol import CancelOutcome


class MockStdout:
    """Mock asyncio subprocess stdout supporting `readline()` + async iter.

    Real ``StreamReader.readline()`` returns ``b""`` at EOF.  The runner
    now consumes the stream via ``readline()`` so the watchdog timeout
    can wrap each read in ``asyncio.wait_for``; we keep the iterator
    protocol for completeness so legacy tests of the iterator path
    still pass if a future change reintroduces it.
    """

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = lines
        self._index = 0

    def __aiter__(self) -> MockStdout:
        return self

    async def __anext__(self) -> bytes:
        if self._index >= len(self._lines):
            raise StopAsyncIteration
        line = self._lines[self._index]
        self._index += 1
        return line

    async def readline(self) -> bytes:
        if self._index >= len(self._lines):
            return b""  # EOF — matches StreamReader.readline() contract
        line = self._lines[self._index]
        self._index += 1
        return line


class MockStderr:
    """Mock asyncio subprocess stderr supporting chunked ``read(n)`` drain.

    The runner reads stderr in 64 KiB chunks in a background task so the
    subprocess pipe never fills.  Tests build a ``MockStderr`` from one
    or more byte chunks; the mock returns them in order, then returns
    ``b""`` to signal EOF.  Single-chunk constructions match the real
    ``StreamReader.read(64*1024)`` semantics for tiny stderr payloads.
    """

    def __init__(self, chunks: list[bytes] | bytes) -> None:
        if isinstance(chunks, (bytes, bytearray)):
            chunks = [bytes(chunks)] if chunks else []
        self._chunks = list(chunks)
        self._index = 0

    async def read(self, _n: int = -1) -> bytes:
        if self._index >= len(self._chunks):
            return b""  # EOF
        chunk = self._chunks[self._index]
        self._index += 1
        return chunk


# -- Fixture data: real stream-json lines from Claude CLI --


SYSTEM_INIT_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "cwd": "/home/user/project",
    "session_id": "d4edebf9-1d96-4bbe-b76b-6d77856c9bc6",
    "tools": ["Bash", "Read", "mcp__ai-council__explore_entity"],
    "model": "claude-haiku-4-5-20251001",
    "permissionMode": "plan",
})

SYSTEM_INIT_MCP_CONNECTED_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-ok",
    "model": "claude-sonnet-4-5",
    "mcp_servers": [{"name": "ai-council", "status": "connected"}],
})

SYSTEM_INIT_MCP_FAILED_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-broken",
    "model": "claude-sonnet-4-5",
    "mcp_servers": [{"name": "ai-council", "status": "failed"}],
})

# The status an HTTP-transport MCP server has in the init frame whenever the
# endpoint is more than a few ms away: MCP startup is non-blocking, so init is
# emitted before a ~800ms connect to the public endpoint settles, and no second
# init frame is ever emitted. (A ~4ms localhost connect makes it in time and
# reads "connected" — see SYSTEM_INIT_MCP_CONNECTED_LINE.) Treating pending as a
# failure warned on every healthy chat session.
SYSTEM_INIT_MCP_PENDING_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-pending",
    "model": "claude-sonnet-4-5",
    "mcp_servers": [{"name": "ai-council", "status": "pending"}],
})

SYSTEM_INIT_MCP_NEEDS_AUTH_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-needs-auth",
    "model": "claude-sonnet-4-5",
    "mcp_servers": [{"name": "ai-council", "status": "needs-auth"}],
})

SYSTEM_INIT_MCP_DISABLED_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-disabled",
    "model": "claude-sonnet-4-5",
    "mcp_servers": [{"name": "ai-council", "status": "disabled"}],
})

SYSTEM_INIT_MCP_MIXED_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-mixed",
    "model": "claude-sonnet-4-5",
    "mcp_servers": [
        {"name": "ai-council", "status": "pending"},
        {"name": "playwright", "status": "failed"},
    ],
})

# A status outside the CLI's documented enum (vocabulary drifts between
# versions) — stay silent rather than invent a failure.
SYSTEM_INIT_MCP_UNKNOWN_STATUS_LINE = json.dumps({
    "type": "system",
    "subtype": "init",
    "session_id": "sess-unknown",
    "model": "claude-sonnet-4-5",
    "mcp_servers": [{"name": "ai-council", "status": "reconnecting"}],
})

HOOK_STARTED_LINE = json.dumps({
    "type": "system",
    "subtype": "hook_started",
    "hook_id": "abc-123",
    "hook_name": "SessionStart:startup",
    "hook_event": "SessionStart",
})

HOOK_RESPONSE_LINE = json.dumps({
    "type": "system",
    "subtype": "hook_response",
    "hook_id": "abc-123",
    "hook_name": "SessionStart:startup",
    "hook_event": "SessionStart",
    "exit_code": 0,
    "outcome": "success",
})

MESSAGE_START_LINE = json.dumps({
    "type": "stream_event",
    "event": {
        "type": "message_start",
        "message": {"model": "claude-haiku-4-5-20251001", "id": "msg_123"},
    },
    "session_id": "sess-1",
})

THINKING_DELTA_LINE = json.dumps({
    "type": "stream_event",
    "event": {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "thinking_delta", "thinking": "Let me think..."},
    },
    "session_id": "sess-1",
})

TEXT_BLOCK_START_LINE = json.dumps({
    "type": "stream_event",
    "event": {
        "type": "content_block_start",
        "index": 1,
        "content_block": {"type": "text", "text": ""},
    },
    "session_id": "sess-1",
})

TEXT_DELTA_LINE = json.dumps({
    "type": "stream_event",
    "event": {
        "type": "content_block_delta",
        "index": 1,
        "delta": {"type": "text_delta", "text": "Hello world"},
    },
    "session_id": "sess-1",
})

TOOL_USE_START_LINE = json.dumps({
    "type": "stream_event",
    "event": {
        "type": "content_block_start",
        "index": 2,
        "content_block": {"type": "tool_use", "id": "tool_abc", "name": "mcp__ai-council__explore_entity"},
    },
    "session_id": "sess-1",
})

TOOL_INPUT_DELTA_LINE = json.dumps({
    "type": "stream_event",
    "event": {
        "type": "content_block_delta",
        "index": 2,
        "delta": {"type": "input_json_delta", "partial_json": '{"fqn": "my.module"}'},
    },
    "session_id": "sess-1",
})

ASSISTANT_WITH_TOOL_USE_LINE = json.dumps({
    "type": "assistant",
    "message": {
        "role": "assistant",
        "content": [
            {"type": "text", "text": "Let me check."},
            {
                "type": "tool_use", "id": "tool_abc",
                "name": "mcp__ai-council__explore_entity", "input": {"fqn": "my.module"},
            },
        ],
    },
    "session_id": "sess-1",
})

USER_TOOL_RESULT_LINE = json.dumps({
    "type": "user",
    "message": {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "tool_abc", "content": "Entity: my.module (Package)"},
        ],
    },
    "session_id": "sess-1",
})

USER_TOOL_RESULT_ERROR_LINE = json.dumps({
    "type": "user",
    "message": {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "tool_abc", "content": "Error: not found", "is_error": True},
        ],
    },
    "session_id": "sess-1",
})

# A 1x1 PNG, base64 — clean bytes from a structured image block (recoverable).
_PNG_1PX_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)

USER_TOOL_RESULT_IMAGE_LINE = json.dumps({
    "type": "user",
    "message": {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "tool_img",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": _PNG_1PX_B64,
                        },
                    },
                ],
            },
        ],
    },
    "session_id": "sess-1",
})

USER_TOOL_RESULT_TEXT_AND_IMAGE_LINE = json.dumps({
    "type": "user",
    "message": {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "tool_mix",
                "content": [
                    {"type": "text", "text": "here is the shot"},
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": _PNG_1PX_B64,
                        },
                    },
                ],
            },
        ],
    },
    "session_id": "sess-1",
})

# A tool that stuffed raw binary into the string content (the prod incident):
# already lossily decoded (NUL + replacement chars), unrecoverable as an image.
USER_TOOL_RESULT_BINARY_STRING_LINE = json.dumps({
    "type": "user",
    "message": {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "tool_bin",
                "content": "�PNG\r\n\x1a\n" + ("\x00" * 20) + "IHDR" + ("�" * 20),
            },
        ],
    },
    "session_id": "sess-1",
})

RESULT_SUCCESS_LINE = json.dumps({
    "type": "result",
    "subtype": "success",
    "is_error": False,
    "duration_ms": 2422,
    "session_id": "sess-1",
    "total_cost_usd": 0.05,
    "result": "Hello world",
})

RESULT_ERROR_LINE = json.dumps({
    "type": "result",
    "subtype": "error",
    "is_error": True,
    "session_id": "sess-1",
    "total_cost_usd": 0,
    "error": "Rate limit exceeded",
})

RATE_LIMIT_LINE = json.dumps({
    "type": "rate_limit_event",
    "rate_limit_info": {"status": "allowed", "resetsAt": 1774522800},
})


class TestParseStreamLine:
    """Test individual stream line parsing."""

    def test_system_init_returns_session_started(self) -> None:
        msgs = parse_stream_line(SYSTEM_INIT_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "session_started"
        assert msg["session_id"] == "d4edebf9-1d96-4bbe-b76b-6d77856c9bc6"
        assert msg["model"] == "claude-haiku-4-5-20251001"

    def test_system_init_no_warning_when_no_mcp_servers(self) -> None:
        # A frame without an mcp_servers key must NOT invent a warning.
        msgs = parse_stream_line(SYSTEM_INIT_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "session_started"

    def test_system_init_no_warning_when_mcp_connected(self) -> None:
        msgs = parse_stream_line(SYSTEM_INIT_MCP_CONNECTED_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "session_started"

    def test_system_init_warns_on_failed_mcp_server(self) -> None:
        # A terminally-broken MCP server means zero council tools this session —
        # surface it (not silent) so a broken endpoint/token is diagnosable.
        msgs = parse_stream_line(SYSTEM_INIT_MCP_FAILED_LINE)
        assert msgs is not None
        assert len(msgs) == 2
        assert msgs[0]["type"] == "session_started"
        warning = msgs[1]
        assert warning["type"] == "warning"
        assert warning["code"] == "mcp_server_unavailable"
        assert "ai-council" in warning["message"]
        assert "failed" in warning["message"]

    def test_system_init_no_warning_when_mcp_pending(self) -> None:
        # Regression: "pending" is where every HTTP-transport server sits when
        # the init frame is emitted — the connection settles afterwards and the
        # CLI never re-emits init. Warning on it fired on healthy sessions and
        # pushed the assistant into the code-reading fallback it was meant to
        # prevent.
        msgs = parse_stream_line(SYSTEM_INIT_MCP_PENDING_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "session_started"

    def test_system_init_warns_on_needs_auth_mcp_server(self) -> None:
        # Terminal: the CLI caches needs-auth and skips connecting entirely,
        # so the tools really are absent (expired per-user JWT).
        msgs = parse_stream_line(SYSTEM_INIT_MCP_NEEDS_AUTH_LINE)
        assert msgs is not None
        assert len(msgs) == 2
        warning = msgs[1]
        assert warning["type"] == "warning"
        assert warning["code"] == "mcp_server_unavailable"
        assert "needs-auth" in warning["message"]

    def test_system_init_warns_on_disabled_mcp_server(self) -> None:
        msgs = parse_stream_line(SYSTEM_INIT_MCP_DISABLED_LINE)
        assert msgs is not None
        assert len(msgs) == 2
        warning = msgs[1]
        assert warning["type"] == "warning"
        assert warning["code"] == "mcp_server_unavailable"
        assert "disabled" in warning["message"]

    def test_system_init_warns_only_about_terminal_servers(self) -> None:
        # A pending server alongside a failed one must not be named as broken,
        # and a healthy ai-council must not be described as missing just because
        # some OTHER server died.
        msgs = parse_stream_line(SYSTEM_INIT_MCP_MIXED_LINE)
        assert msgs is not None
        assert len(msgs) == 2
        warning = msgs[1]
        assert warning["type"] == "warning"
        assert "playwright" in warning["message"]
        assert "ai-council" not in warning["message"]
        assert "knowledge base" not in warning["message"]

    def test_system_init_silent_on_unknown_mcp_status(self) -> None:
        # Status vocabulary drifts between CLI versions; an unrecognized status
        # is not turned into a user-facing failure claim.
        msgs = parse_stream_line(SYSTEM_INIT_MCP_UNKNOWN_STATUS_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "session_started"

    def test_mcp_status_sets_cover_the_cli_vocabulary(self) -> None:
        # Pin the CLI 2.1.220 enum (bundle: status: v.enum([...])). If a status
        # ever moves between the two sets — notably "pending" back into the
        # terminal set, which is the bug this suite guards — this fails loudly.
        assert _MCP_TERMINAL_FAILURE_STATUSES.isdisjoint(_MCP_KNOWN_OK_STATUSES)
        covered = _MCP_TERMINAL_FAILURE_STATUSES | _MCP_KNOWN_OK_STATUSES
        assert covered == {"connected", "failed", "needs-auth", "pending", "disabled"}

    @pytest.mark.parametrize("raw", [" FAILED ", "Needs-Auth", "DISABLED"])
    def test_system_init_normalizes_mcp_status_before_matching(
        self, raw: str,
    ) -> None:
        # Set membership (not an equality compare) now depends on the strip/lower
        # normalization — a differently-cased terminal status must still warn.
        line = json.dumps({
            "type": "system", "subtype": "init", "session_id": "s", "model": "m",
            "mcp_servers": [{"name": "ai-council", "status": raw}],
        })
        msgs = parse_stream_line(line)
        assert msgs is not None
        assert len(msgs) == 2
        assert msgs[1]["type"] == "warning"

    @pytest.mark.parametrize("entry", [
        {"name": "ai-council"},                    # status key absent
        {"name": "ai-council", "status": ""},      # empty status
        {"name": "ai-council", "status": None},    # explicit null
        "ai-council",                              # not a dict at all
    ])
    def test_system_init_no_warning_on_shapeless_mcp_entry(
        self, entry: object,
    ) -> None:
        # Fail-safe: a shape we cannot read is not evidence of a broken server.
        line = json.dumps({
            "type": "system", "subtype": "init", "session_id": "s", "model": "m",
            "mcp_servers": [entry],
        })
        msgs = parse_stream_line(line)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "session_started"

    def test_system_init_no_warning_when_mcp_servers_not_a_list(self) -> None:
        line = json.dumps({
            "type": "system", "subtype": "init", "session_id": "s", "model": "m",
            "mcp_servers": {"ai-council": "failed"},
        })
        msgs = parse_stream_line(line)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "session_started"

    def test_hook_events_ignored(self) -> None:
        assert parse_stream_line(HOOK_STARTED_LINE) == []
        assert parse_stream_line(HOOK_RESPONSE_LINE) == []

    def test_message_start_ignored(self) -> None:
        assert parse_stream_line(MESSAGE_START_LINE) == []

    def test_thinking_delta_ignored(self) -> None:
        assert parse_stream_line(THINKING_DELTA_LINE) == []

    def test_text_block_start_ignored(self) -> None:
        assert parse_stream_line(TEXT_BLOCK_START_LINE) == []

    def test_text_delta_returns_text_delta(self) -> None:
        msgs = parse_stream_line(TEXT_DELTA_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "text_delta"
        assert msg["text"] == "Hello world"

    def test_tool_use_block_start_emits_nothing(self) -> None:
        """The partial content_block_start (empty input) must NOT emit a
        tool_start — only the complete assistant message does. Emitting both
        persisted two tool_start rows per tool_use_id, producing duplicate React
        keys that corrupted chat order on task switch."""
        assert parse_stream_line(TOOL_USE_START_LINE) == []

    def test_tool_input_delta_ignored(self) -> None:
        """Input deltas are partial JSON — we wait for the full assistant message."""
        assert parse_stream_line(TOOL_INPUT_DELTA_LINE) == []

    def test_assistant_with_tool_use_returns_tool_start_with_input(self) -> None:
        msgs = parse_stream_line(ASSISTANT_WITH_TOOL_USE_LINE)
        assert msgs is not None
        # Should return tool_start messages for tool_use blocks with full input.
        tool_msgs: list[ToolStartResponse] = [
            m for m in msgs if m["type"] == "tool_start"
        ]
        assert len(tool_msgs) == 1
        assert tool_msgs[0]["input"] == {"fqn": "my.module"}

    def test_user_tool_result_returns_tool_result(self) -> None:
        msgs = parse_stream_line(USER_TOOL_RESULT_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "tool_result"
        assert msg["tool_use_id"] == "tool_abc"
        assert msg["is_error"] is False
        assert "Entity: my.module" in msg["content"]

    def test_user_tool_result_error(self) -> None:
        msgs = parse_stream_line(USER_TOOL_RESULT_ERROR_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "tool_result"
        assert msg["is_error"] is True

    def test_tool_result_image_block_extracted_with_placeholder(self) -> None:
        # A structured image block → clean base64 surfaced on ``images`` and a
        # placeholder in ``content`` (the bytes become an inline artifact later).
        msg: Any = dict(parse_stream_line(USER_TOOL_RESULT_IMAGE_LINE)[0])  # type: ignore[index]
        assert msg["type"] == "tool_result"
        assert msg["content"] == "[image output]"
        assert msg["images"] == [
            {"media_type": "image/png", "data_b64": _PNG_1PX_B64},
        ]

    def test_tool_result_text_and_image_keeps_both(self) -> None:
        msg: Any = dict(parse_stream_line(USER_TOOL_RESULT_TEXT_AND_IMAGE_LINE)[0])  # type: ignore[index]
        assert msg["content"] == "here is the shot"
        assert len(msg["images"]) == 1
        assert msg["images"][0]["media_type"] == "image/jpeg"

    def test_tool_result_inlined_binary_string_becomes_placeholder(self) -> None:
        # The prod incident: a tool stuffed raw (already-lossy) bytes into the
        # string content. Unrecoverable → placeholder, no images, no garbage.
        msg: Any = dict(parse_stream_line(USER_TOOL_RESULT_BINARY_STRING_LINE)[0])  # type: ignore[index]
        assert msg["content"].startswith("[binary tool output omitted")
        assert "images" not in msg
        assert "\x00" not in msg["content"]

    def test_plain_text_tool_result_unchanged_no_images(self) -> None:
        msg: Any = dict(parse_stream_line(USER_TOOL_RESULT_LINE)[0])  # type: ignore[index]
        assert "Entity: my.module" in msg["content"]
        assert "images" not in msg  # plain text never grows an images field

    def test_result_success_returns_turn_complete(self) -> None:
        msgs = parse_stream_line(RESULT_SUCCESS_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "turn_complete"
        assert msg["session_id"] == "sess-1"
        assert msg["duration_ms"] == 2422
        assert "cost_usd" not in msg, "no price rides a turn (owner decision 2026-10-28)"
        # This fixture has no ``model_usage_since_last_result``: the turn's spend is unknown, not zero.
        assert msg["usage"] == {"models": [], "reported": False}

    def test_result_with_usage_attaches_token_breakdown(self) -> None:
        # The turn's tokens are its own segment, every agent, per model — not ``usage`` (the main agent)
        # and not ``modelUsage`` (the process's running total).
        line = json.dumps({
            "type": "result", "subtype": "success", "is_error": False, "session_id": "sess-1",
            "total_cost_usd": 0.05,
            "usage": {"input_tokens": 1, "output_tokens": 2},
            "modelUsage": {"claude-sonnet-5-5": {"inputTokens": 900, "outputTokens": 900}},
            "model_usage_since_last_result": {"claude-sonnet-5-5": {
                "inputTokens": 100, "outputTokens": 200, "cacheCreationInputTokens": 50,
                "cacheCreationEphemeral1hInputTokens": 50, "cacheReadInputTokens": 30, "thinkingTokens": 7}},
        })
        msgs = parse_stream_line(line)
        assert msgs is not None
        msg = msgs[0]
        assert msg["type"] == "turn_complete"  # narrow union → TurnCompleteResponse
        assert msg["usage"] == {"reported": True, "models": [{
            "model": "claude-sonnet-5-5", "input_tokens": 100, "output_tokens": 200, "cache_read_tokens": 30,
            "cache_creation_tokens": 50, "cache_creation_five_minute_tokens": 0, "cache_creation_one_hour_tokens": 50,
            "thinking_tokens": 7}]}

    def test_result_error_returns_error(self) -> None:
        msgs = parse_stream_line(RESULT_ERROR_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "error"
        assert "Rate limit" in msg["message"]

    def test_result_error_without_detail_surfaces_subtype_not_unknown(self) -> None:
        # The opaque "Unknown error" bug: an is_error result frame with no
        # error/result text used to collapse to the literal "Unknown error",
        # discarding the only diagnosable signal. Now the subtype + the frame's
        # field names are surfaced so the failure is debuggable from the chat.
        line = json.dumps({
            "type": "result",
            "subtype": "error_during_execution",
            "is_error": True,
            "session_id": "sess-1",
            "num_turns": 3,
        })
        msg = dict(parse_stream_line(line)[0])  # type: ignore[index]
        assert msg["type"] == "error"
        assert msg["code"] == "claude_error"
        # The subtype is the diagnosable signal — surfaced instead of "Unknown error".
        assert "error_during_execution" in str(msg["message"])
        assert msg["message"] != "Unknown error"

    def test_result_error_with_nothing_names_frame_fields(self) -> None:
        # Truly empty error frame (no subtype, no error/result, no stderr) —
        # still better than "Unknown error": name what claude actually sent so
        # the next occurrence is diagnosable rather than opaque.
        line = json.dumps({
            "type": "result",
            "is_error": True,
            "session_id": "sess-1",
            "num_turns": 3,
        })
        msg = dict(parse_stream_line(line)[0])  # type: ignore[index]
        assert msg["type"] == "error"
        assert msg["message"] != "Unknown error"
        assert "num_turns" in str(msg["message"])
        assert "session_id" in str(msg["message"])

    def test_result_error_includes_stderr_tail(self) -> None:
        line = json.dumps({
            "type": "result",
            "subtype": "error_during_execution",
            "is_error": True,
            "session_id": "sess-1",
            "stderr": "TypeError: cannot read x of undefined",
        })
        msg = dict(parse_stream_line(line)[0])  # type: ignore[index]
        assert msg["type"] == "error"
        assert "error_during_execution" in str(msg["message"])
        assert "TypeError: cannot read x" in str(msg["message"])

    def test_a_failed_turn_carries_its_tokens_on_the_error(self) -> None:
        # A turn that failed still spent what it spent; without the tokens on the error, a task's token
        # budget would never see the turns that went wrong.
        line = json.dumps({
            "type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": "sess-9",
            "model_usage_since_last_result": {"claude-sonnet-5-5": {"inputTokens": 100, "outputTokens": 200}},
        })
        msgs = parse_stream_line(line)
        assert msgs is not None and [m["type"] for m in msgs] == ["error"]
        err = dict(msgs[0])
        assert err["code"] == "claude_error"
        usage = err["usage"]
        assert isinstance(usage, dict) and usage["reported"] is True
        assert usage["models"][0]["output_tokens"] == 200

    def test_rate_limit_event_emits_status(self) -> None:
        raw = json.dumps({
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "allowed",
                "resetsAt": 1776420000,
                "rateLimitType": "five_hour",
                "overageStatus": "rejected",
                "overageDisabledReason": "org_level_disabled",
                "isUsingOverage": False,
            },
        })
        msgs = parse_stream_line(raw)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "rate_limit_status"
        assert msg["status"] == "allowed"
        assert msg["rate_limit_type"] == "five_hour"
        assert msg["resets_at"] == 1776420000
        assert msg["is_using_overage"] is False
        assert msg["overage_disabled_reason"] == "org_level_disabled"

    def test_rate_limit_event_missing_fields(self) -> None:
        # Minimal rate_limit_event — handler must cope without optional fields
        raw = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "exceeded"}})
        msgs = parse_stream_line(raw)
        assert msgs is not None
        msg = msgs[0]
        assert msg["type"] == "rate_limit_status"
        assert msg["status"] == "exceeded"
        assert msg["resets_at"] == 0
        assert msg["overage_disabled_reason"] == ""
        assert msg["is_using_overage"] is False

    def test_max_tokens_stop_emits_warning(self) -> None:
        raw = json.dumps({
            "type": "stream_event",
            "event": {
                "type": "message_delta",
                "delta": {"stop_reason": "max_tokens"},
            },
        })
        msgs = parse_stream_line(raw)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "warning"
        assert msgs[0]["code"] == "stop_max_tokens"
        assert "truncated" in msgs[0]["message"].lower()

    def test_normal_stop_reason_skipped(self) -> None:
        for reason in ("end_turn", "tool_use", "stop_sequence"):
            raw = json.dumps({
                "type": "stream_event",
                "event": {"type": "message_delta", "delta": {"stop_reason": reason}},
            })
            assert parse_stream_line(raw) == []

    def test_hook_response_success_skipped(self) -> None:
        raw = json.dumps({
            "type": "system",
            "subtype": "hook_response",
            "hook_name": "SessionStart:startup",
            "exit_code": 0,
            "outcome": "success",
        })
        assert parse_stream_line(raw) == []

    def test_hook_response_failure_emits_warning(self) -> None:
        raw = json.dumps({
            "type": "system",
            "subtype": "hook_response",
            "hook_name": "SessionStart:startup",
            "exit_code": 2,
            "outcome": "error",
            "stderr": "command not found: foo",
        })
        msgs = parse_stream_line(raw)
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "warning"
        assert msgs[0]["code"] == "hook_failed"
        assert "SessionStart:startup" in msgs[0]["message"]
        assert "command not found" in msgs[0]["message"]

    def test_invalid_json_returns_none(self) -> None:
        assert parse_stream_line("not json") is None

    def test_empty_line_returns_empty(self) -> None:
        assert parse_stream_line("") == []

    def test_unknown_toplevel_type_returns_none(self) -> None:
        raw = json.dumps({"type": "totally_new_event", "data": 42})
        assert parse_stream_line(raw) is None

    def test_unknown_system_subtype_returns_none(self) -> None:
        raw = json.dumps({"type": "system", "subtype": "brand_new_subtype"})
        assert parse_stream_line(raw) is None

    @pytest.mark.parametrize(
        "subtype",
        ["thinking_tokens", "task_started", "task_progress", "task_notification"],
    )
    def test_cli_progress_system_subtypes_skipped_not_unparsed(
        self, subtype: str,
    ) -> None:
        """Claude Code CLI progress frames must parse to [] (skipped), not None
        — otherwise each one floods the agent log with an 'Unparsed stdout'
        warning (hundreds per turn)."""
        raw = json.dumps({"type": "system", "subtype": subtype, "estimated_tokens": 50})
        assert parse_stream_line(raw) == []

    def test_unknown_stream_event_returns_none(self) -> None:
        raw = json.dumps({"type": "stream_event", "event": {"type": "future_event_type"}})
        assert parse_stream_line(raw) is None

    def test_unknown_delta_type_returns_none(self) -> None:
        raw = json.dumps({
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "future_delta_type"},
            },
        })
        assert parse_stream_line(raw) is None

    def test_status_event_skipped(self) -> None:
        raw = json.dumps({"type": "system", "subtype": "status", "status": "requesting"})
        assert parse_stream_line(raw) == []

    def test_hook_progress_skipped(self) -> None:
        raw = json.dumps({"type": "system", "subtype": "hook_progress", "hook_id": "x"})
        assert parse_stream_line(raw) == []

    def test_message_stop_skipped(self) -> None:
        raw = json.dumps({"type": "stream_event", "event": {"type": "message_stop"}})
        assert parse_stream_line(raw) == []


class TestBuildClaudeCommand:
    """Test command construction."""

    def test_basic_command(self) -> None:
        settings = BridgeSettings(claude_binary="claude", claude_permission_mode="plan")
        cmd = build_claude_command(
            settings=settings,
            message="hello",
            project_path="/home/user/project",
            session_id=None,
            mcp_config_path="/path/.mcp.json",
        )
        assert cmd[0] == "claude"
        assert "-p" in cmd
        assert "hello" in cmd
        assert "--output-format" in cmd
        idx = cmd.index("--output-format")
        assert cmd[idx + 1] == "stream-json"
        assert "--verbose" in cmd
        assert "--include-partial-messages" in cmd
        assert "--model" in cmd
        idx = cmd.index("--model")
        assert cmd[idx + 1] == "sonnet"
        assert "--permission-mode" in cmd
        idx = cmd.index("--permission-mode")
        assert cmd[idx + 1] == "plan"

    def test_permission_mode_override_forces_plan_mode(self) -> None:
        # Mentor plan-approval: the plan-phase turn forces --permission-mode plan
        # even in dev_mode (which would otherwise resolve to bypassPermissions).
        settings = BridgeSettings(claude_binary="claude")
        cmd = build_claude_command(
            settings=settings,
            message="plan it",
            project_path="/home/user/project",
            session_id=None,
            mcp_config_path="/path/.mcp.json",
            dev_mode=True,
            permission_mode_override="plan",
        )
        idx = cmd.index("--permission-mode")
        assert cmd[idx + 1] == "plan"

    def test_mcp_config_included(self) -> None:
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="/path/.mcp.json",
        )
        assert "--mcp-config" in cmd
        idx = cmd.index("--mcp-config")
        assert cmd[idx + 1] == "/path/.mcp.json"

    def test_no_mcp_config_when_empty(self) -> None:
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
        )
        assert "--mcp-config" not in cmd

    def test_strict_mcp_config_added_with_path(self) -> None:
        # Per-dialog-user config path (host chat): strict pins claude to it so
        # the ambient shared-admin ai-council server is ignored.
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="/run/user.mcp.json",
            strict_mcp_config=True,
        )
        assert "--mcp-config" in cmd
        assert "--strict-mcp-config" in cmd

    def test_strict_mcp_config_absent_by_default_with_path(self) -> None:
        # VM agent path: explicit config, but NOT strict (its mcp.json is the
        # sole config there anyway). Default must not add the flag.
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="/run/vm.mcp.json",
        )
        assert "--mcp-config" in cmd
        assert "--strict-mcp-config" not in cmd

    def test_strict_flag_ignored_without_path(self) -> None:
        # No config path + ambient on: council loads ambient; strict is a no-op
        # (it only pins an explicit --mcp-config), so the flag must NOT appear.
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            council_ambient=True,
            strict_mcp_config=True,
        )
        assert "--mcp-config" not in cmd
        assert "--strict-mcp-config" not in cmd

    def test_no_dollar_cap_reaches_the_cli(self) -> None:
        # A task's budget is token caps by kind, checked before a turn starts; the CLI's only cap is in
        # dollars, so it is never passed (owner decision 2026-10-28).
        settings = BridgeSettings()
        cmd = build_claude_command(settings=settings, message="hi", project_path="/tmp/proj", session_id=None,
                                   mcp_config_path="")
        assert "--max-budget-usd" not in cmd

    def test_resume_session(self) -> None:
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="follow up",
            project_path="/tmp/proj",
            session_id="sess-abc-123",
            mcp_config_path="",
        )
        assert "--resume" in cmd
        idx = cmd.index("--resume")
        assert cmd[idx + 1] == "sess-abc-123"

    def test_no_resume_when_no_session(self) -> None:
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="first msg",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
        )
        assert "--resume" not in cmd

    def test_append_system_prompt(self) -> None:
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/home/user/my-project",
            session_id=None,
            # Non-empty path = council ON → analyst framing with MCP tools.
            mcp_config_path="/tmp/ai-council-mcp.json",
        )
        assert "--append-system-prompt" in cmd
        idx = cmd.index("--append-system-prompt")
        prompt = cmd[idx + 1]
        assert "/home/user/my-project" in prompt
        assert "AI Council" in prompt

    def test_council_prompt_includes_toolsearch_deferred_hint(self) -> None:
        """Council-enabled chat prompt tells the model the MCP tools may be
        DEFERRED and must be loaded via ToolSearch before falling back to code —
        the fix for the bridge answering from raw code, ignoring the KB."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/clones/abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            project_name="ai_council",
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "ToolSearch" in prompt
        assert "DEFERRED" in prompt

    def test_chat_prompt_forbids_announcing_mechanics_and_asks_for_mid_turn_answers(self) -> None:
        """The chat renders tool activity itself, so the model must not announce
        "I'll load the knowledge base tools". A short note on progress is shown
        apart from the answer, and a person who writes while the model works must
        get one — so the rule does not ask for silence."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/clones/abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "Never announce that you are loading tools" in prompt
        assert "Call tools silently" not in prompt
        assert "message while you are working" in prompt

    def test_workspace_prompt_keeps_its_progress_notes(self) -> None:
        """The worker/mentor turn is watched live by a supervisor; its progress
        notes are not collapsed by that surface, so the chat-only rule must not
        reach it."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/task-abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            dev_mode=True,
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "Never announce that you are loading tools" not in prompt

    def test_council_off_prompt_omits_toolsearch_hint(self) -> None:
        """The council-OFF eval arm (no --mcp-config, ambient off) has no MCP
        tools, so the ToolSearch hint must NOT appear."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            council_ambient=False,
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "ToolSearch" not in prompt

    def test_mentor_override_prompt_includes_toolsearch_hint(self) -> None:
        """The mentor/worker (system_prompt_override) is also council-enabled and
        subject to deferral, so it must get the ToolSearch hint too."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/task-abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            system_prompt_override="You are the MENTOR.",
            project_name="ai_council",
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "You are the MENTOR." in prompt
        assert "ToolSearch" in prompt

    def test_append_system_prompt_includes_project_name(self) -> None:
        """When the project name is known, the analyst framing tells the agent
        to pass project="<name>" to the MCP tools — workspace stands are named
        task-<uuid>, which the MCP server cannot resolve on its own."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/task-abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            project_name="ai_council",
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert 'project="ai_council"' in prompt

    def test_system_prompt_override_gets_project_hint(self) -> None:
        """The mentor's system_prompt_override is preserved AND gains the
        project-name hint so its MCP calls resolve."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/task-abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            system_prompt_override="You are the MENTOR.",
            project_name="ai_council",
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "You are the MENTOR." in prompt
        assert 'project="ai_council"' in prompt

    def test_chat_prompt_includes_git_inspection_guidance(self) -> None:
        """The read-only AI Chat prompt tells the analyst how git works here
        (read-only, run from cwd, fetch a branch to review it) so it doesn't
        burn turns on commands the gate denies or guess the checkout path."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/clones/abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            project_name="ai_council",
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "READ-ONLY" in prompt
        assert "git fetch origin <branch>" in prompt
        assert "2>&1" in prompt

    def test_dev_mode_worker_does_not_get_readonly_git_guidance(self) -> None:
        """The workspace worker (dev_mode) has full read/write git — it must NOT
        inherit the read-only AI Chat git rules, whether or not it carries a
        system_prompt_override."""
        for override in ("You are the WORKER.", ""):
            cmd = build_claude_command(
                settings=BridgeSettings(),
                message="hi",
                project_path="/home/user/task-abc",
                session_id=None,
                mcp_config_path="/tmp/ai-council-mcp.json",
                dev_mode=True,
                system_prompt_override=override,
            )
            prompt = cmd[cmd.index("--append-system-prompt") + 1]
            assert "git fetch origin <branch>" not in prompt, override

    def test_the_chat_is_told_to_read_every_branch(self) -> None:
        """The wide view exists for this chat, and a mode nobody knows about is
        the same as no mode.

        Knowledge is scoped to branches for relevance, and a caller that names
        none is read as "a reader without one" and served the default-branch
        view. For an agent standing on a line of work that is right; for someone
        surveying a project it silently hides exactly what they asked about —
        the work in progress — and nothing in the answer says so.
        """
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/project",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]

        assert 'branch="*"' in prompt
        # …and why the label matters, not just the argument.
        assert "proposal" in prompt

    def test_the_workspace_worker_is_not(self) -> None:
        """It IS on a branch. Telling it to read every branch would hand it
        other people's unfinished work as if it applied to its own."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/task-abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            dev_mode=True,
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]

        assert 'branch="*"' not in prompt

    def test_dev_mode_worker_is_pointed_at_the_deployment_recipe(self) -> None:
        """A tool nobody calls is the same as no tool.

        The failure this closes: a worker that could not start the project, did
        not say so, and simulated a backend instead — intercepting fetch, then
        XHR (observed 2026-07-29). The recipe itself stays behind the tool
        (most tasks never deploy and it can be long); only the pointer is paid
        for on every turn.
        """
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/task-abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            dev_mode=True,
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "how_to_run_this_project" in prompt
        # …and the honest escape hatch, so an unrunnable project produces a
        # statement rather than a mock.
        assert "instead of substituting a mock" in prompt

    def test_the_chat_is_not_told_how_to_deploy(self) -> None:
        """AI Chat has no writable checkout — deployment guidance there is noise
        that competes with the rules that DO apply to it."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/home/user/project",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            dev_mode=False,
        )
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "how_to_run_this_project" not in prompt

    def test_read_project_name_from_settings(self, tmp_path) -> None:  # noqa: ANN001
        from claude_bridge.claude_code_runner import _read_project_name
        stand = tmp_path / "task-abc"
        (stand / ".claude").mkdir(parents=True)
        (stand / ".claude" / "settings.json").write_text(
            '{"env": {"AI_COUNCIL_PROJECT_NAME": "ai_council"}}', encoding="utf-8",
        )
        assert _read_project_name(str(stand)) == "ai_council"
        # Missing file / no env block → "".
        assert _read_project_name(str(tmp_path / "nope")) == ""

    def test_oneshot_suppresses_system_prompt_and_allowed_tools(self) -> None:
        """``oneshot=True`` MUST drop both the analyst system prompt and
        the ``--allowedTools`` whitelist. Without the suppression, the
        model treats commit-message generation as exploration: it spends
        its turn calling Bash(git diff) / Read / etc., and the body of
        the response goes out as ``tool_*`` events that the one-shot
        extractor (only consumes ``text_delta``) drops — leaving only a
        tail summary. Regression guard for the «one-line commit» bug."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="write commit message",
            project_path="/home/user/my-project",
            session_id=None,
            mcp_config_path="",
            oneshot=True,
        )
        assert "--append-system-prompt" not in cmd
        assert "--allowedTools" not in cmd
        # Sanity: the message itself + core flags still go through.
        assert "write commit message" in cmd

    def test_oneshot_disables_all_tools_explicitly(self) -> None:
        """``oneshot=True`` MUST pass ``--tools ""`` — the CLI's explicit
        all-tools-off switch. The old code passed no tool flag at all,
        assuming «the CLI defaults to no tools when the flag is absent»;
        incident 2026-08-07 disproved that: the transcript of a hung
        commit-message run showed 14 assistant turns including a
        ``tool_use Agent`` block (the model spun up a subagent) — an
        11-minute agentic loop on a prompt meant for one prose answer.
        Absent flag ≠ tools off; only ``--tools ""`` is tools off."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="write commit message",
            project_path="/home/user/my-project",
            session_id=None,
            mcp_config_path="",
            oneshot=True,
        )
        assert "--tools" in cmd
        assert cmd[cmd.index("--tools") + 1] == ""

    def test_non_oneshot_paths_do_not_disable_tools(self) -> None:
        """``--tools ""`` is oneshot-only — the chat and workspace paths
        keep their allow-lists; a blanket tools-off there would break
        both."""
        settings = BridgeSettings()
        for dev_mode in (False, True):
            cmd = build_claude_command(
                settings=settings,
                message="m",
                project_path="/p",
                session_id=None,
                mcp_config_path="",
                dev_mode=dev_mode,
            )
            assert "--tools" not in cmd

    def test_oneshot_and_dev_mode_mutually_exclusive(self) -> None:
        """The two modes want opposite behaviors (oneshot suppresses
        tools entirely; dev_mode opens a curated tool set). Combining
        them is a programming error and must fail loudly."""
        settings = BridgeSettings()
        with pytest.raises(ValueError, match="mutually exclusive"):
            build_claude_command(
                settings=settings,
                message="m",
                project_path="/p",
                session_id=None,
                mcp_config_path="",
                oneshot=True,
                dev_mode=True,
            )

    def test_build_command_with_image_attachment(self) -> None:
        """When an image attachment is provided, the message should include an attached_image tag."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="describe this diagram",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[("/var/lib/bridge-state/attachments/test.png", "image/png", "test.png")],
        )
        # The -p argument (index 2) should contain the image tag
        prompt_arg = cmd[2]
        assert "describe this diagram" in prompt_arg
        assert '<attached_image path="/var/lib/bridge-state/attachments/test.png" />' in prompt_arg

    def test_build_command_without_attachments(self) -> None:
        """When no attachments, the message should remain unchanged."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hello",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=None,
        )
        prompt_arg = cmd[2]
        assert prompt_arg == "hello"
        assert "attached_image" not in prompt_arg
        assert "attached_file" not in prompt_arg

    def test_build_command_with_multiple_images(self) -> None:
        """Multiple image attachments should each get an attached_image tag."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="compare these",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[
                ("/tmp/a.png", "image/png", "a.png"),
                ("/tmp/b.jpg", "image/jpeg", "b.jpg"),
            ],
        )
        prompt_arg = cmd[2]
        assert "compare these" in prompt_arg
        assert '<attached_image path="/tmp/a.png" />' in prompt_arg
        assert '<attached_image path="/tmp/b.jpg" />' in prompt_arg
        assert "attached_file" not in prompt_arg

    def test_build_command_with_file_attachment(self) -> None:
        """A non-image attachment should get an attached_file tag with name."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="review this code",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[("/tmp/script.py", "text/x-python", "script.py")],
        )
        prompt_arg = cmd[2]
        assert "review this code" in prompt_arg
        assert '<attached_file path="/tmp/script.py" name="script.py" />' in prompt_arg
        assert "attached_image" not in prompt_arg

    def test_build_command_with_mixed_attachments(self) -> None:
        """Mixed image + file attachments should produce both tag types."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="analyze all",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[
                ("/tmp/diagram.png", "image/png", "diagram.png"),
                ("/tmp/config.yaml", "application/x-yaml", "config.yaml"),
            ],
        )
        prompt_arg = cmd[2]
        assert '<attached_image path="/tmp/diagram.png" />' in prompt_arg
        assert '<attached_file path="/tmp/config.yaml" name="config.yaml" />' in prompt_arg

    def test_system_prompt_includes_image_instruction(self) -> None:
        """When image attachments are present, system prompt should instruct to read images."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="analyze",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[("/tmp/img.png", "image/png", "img.png")],
        )
        idx = cmd.index("--append-system-prompt")
        prompt = cmd[idx + 1]
        assert "Read tool" in prompt
        assert "attached images" in prompt

    def test_system_prompt_includes_file_instruction(self) -> None:
        """When file attachments are present, system prompt should instruct to read files."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="analyze",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[("/tmp/data.csv", "text/csv", "data.csv")],
        )
        idx = cmd.index("--append-system-prompt")
        prompt = cmd[idx + 1]
        assert "Read tool" in prompt
        assert "attached files" in prompt
        assert "attached images" not in prompt

    def test_system_prompt_no_attachment_instruction_without_attachments(self) -> None:
        """Without attachments, system prompt should not mention image or file reading."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="analyze",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="",
            attachment_paths=None,
        )
        idx = cmd.index("--append-system-prompt")
        prompt = cmd[idx + 1]
        assert "attached images" not in prompt
        assert "attached files" not in prompt


class TestClaudeCodeRunner:
    """Test the ClaudeCodeRunner subprocess manager."""

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    @pytest.fixture
    def runner(self, settings: BridgeSettings) -> ClaudeCodeRunner:
        return ClaudeCodeRunner(settings)

    async def test_run_streams_messages(self, runner: ClaudeCodeRunner) -> None:
        """Test that run() yields parsed messages from subprocess stdout."""
        lines = [
            SYSTEM_INIT_LINE,
            TEXT_DELTA_LINE,
            RESULT_SUCCESS_LINE,
        ]

        mock_process = MagicMock()
        mock_process.stdout = MockStdout([line.encode() + b"\n" for line in lines])
        mock_process.stderr = None
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        collected: list[ServerMessage] = []

        with patch("claude_bridge.claude_code_runner.asyncio.create_subprocess_exec", return_value=mock_process):
            async for msg in runner.run_turn(
                message="hello",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                collected.append(msg)

        types = [m["type"] for m in collected]
        assert "session_started" in types
        assert "text_delta" in types
        assert "turn_complete" in types

    async def test_cancel_kills_process(self, runner: ClaudeCodeRunner) -> None:
        """Test that cancel() terminates the active subprocess."""
        mock_process = MagicMock()
        mock_process.returncode = None
        mock_process.terminate = MagicMock()

        async def _die() -> int:
            mock_process.returncode = -15
            return -15

        mock_process.wait = AsyncMock(side_effect=_die)

        runner._process = mock_process

        outcome = await runner.cancel()

        mock_process.terminate.assert_called_once()
        # The verdict must be earned, not assumed — see test_cancel_verdict.py.
        assert outcome is CancelOutcome.STOPPED

    async def test_cancel_noop_when_no_process(self, runner: ClaudeCodeRunner) -> None:
        """cancel() should be safe when no process is running."""
        assert await runner.cancel() is CancelOutcome.NOTHING_TO_STOP

    async def test_last_stderr_exposed_after_run(self, runner: ClaudeCodeRunner) -> None:
        """Verify that stderr content is accessible via last_stderr property after run completes."""
        mock_process = MagicMock()
        mock_process.stdout = MockStdout([])  # No output
        mock_process.stderr = MockStderr(b"Session not found\n")
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        with patch("claude_bridge.claude_code_runner.asyncio.create_subprocess_exec", return_value=mock_process):
            async for _ in runner.run_turn(
                message="hello",
                project_path="/tmp/proj",
                session_id="stale-session-id",
                mcp_config_path="",
            ):
                pass  # pragma: no cover

        assert runner.last_stderr == "Session not found\n"

    async def test_last_stderr_reset_between_runs(self, runner: ClaudeCodeRunner) -> None:
        """Verify that last_stderr is reset at the start of each run() call."""
        # First run: stderr has content
        mock_process_1 = MagicMock()
        mock_process_1.stdout = MockStdout([])
        mock_process_1.stderr = MockStderr(b"Error from first run")
        mock_process_1.wait = AsyncMock(return_value=0)
        mock_process_1.returncode = 0

        with patch("claude_bridge.claude_code_runner.asyncio.create_subprocess_exec", return_value=mock_process_1):
            async for _ in runner.run_turn(
                message="msg1",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                pass  # pragma: no cover

        assert runner.last_stderr == "Error from first run"

        # Second run: no stderr
        mock_process_2 = MagicMock()
        mock_process_2.stdout = MockStdout([RESULT_SUCCESS_LINE.encode() + b"\n"])
        mock_process_2.stderr = None
        mock_process_2.wait = AsyncMock(return_value=0)
        mock_process_2.returncode = 0

        with patch("claude_bridge.claude_code_runner.asyncio.create_subprocess_exec", return_value=mock_process_2):
            async for _ in runner.run_turn(
                message="msg2",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                pass

        assert runner.last_stderr == ""

    async def test_run_with_no_output_yields_nothing(self, runner: ClaudeCodeRunner) -> None:
        """Verify that an empty subprocess produces no protocol messages."""
        mock_process = MagicMock()
        mock_process.stdout = MockStdout([])  # No output at all
        mock_process.stderr = None
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        collected: list[ServerMessage] = []
        with patch("claude_bridge.claude_code_runner.asyncio.create_subprocess_exec", return_value=mock_process):
            async for msg in runner.run_turn(
                message="hello",
                project_path="/tmp/proj",
                session_id="nonexistent-session",
                mcp_config_path="",
            ):
                collected.append(msg)

        assert collected == []

    async def test_stderr_drained_concurrently_with_stdout(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """stderr must be read in chunks during the run, not after.

        Drives the systemic fix for the deadlock described in
        ``ai-chat-projects-id-chat-audit`` (finding #2): the old
        implementation did one ``await stderr.read()`` in ``finally``
        AFTER the stdout loop exited.  Pipe buffer is ~64 KiB; verbose
        claude stderr beyond that would block the subprocess on write,
        which froze stdout production as a side-effect.  The fix is a
        background ``_drain_stderr`` task that reads in 64 KiB chunks
        continuously.  This test asserts the chunks are collected and
        joined into ``last_stderr`` even when stderr is delivered in
        multiple chunks rather than a single ``read()`` call.
        """
        big_chunk_a = b"A" * (64 * 1024)
        big_chunk_b = b"B" * (32 * 1024)
        mock_process = MagicMock()
        mock_process.stdout = MockStdout([RESULT_SUCCESS_LINE.encode() + b"\n"])
        mock_process.stderr = MockStderr([big_chunk_a, big_chunk_b])
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        with patch("claude_bridge.claude_code_runner.asyncio.create_subprocess_exec", return_value=mock_process):
            async for _ in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                pass

        # Both chunks must be present: the drain ran in parallel with the
        # stdout loop, joined the chunks on EOF, and exposed the full
        # buffer through the ``last_stderr`` property.
        assert runner.last_stderr.startswith("A" * (64 * 1024))
        assert "B" * (32 * 1024) in runner.last_stderr
        assert len(runner.last_stderr) == 64 * 1024 + 32 * 1024

    async def test_stdout_idle_timeout_emits_error_and_terminates(self) -> None:
        """Idle watchdog: if stdout produces no line within the configured
        window, the runner terminates the subprocess and yields a typed
        ``error`` frame with code ``stdout_timeout`` so the UI can surface
        a clear banner instead of an indefinite spinner.

        Regression guard for finding #3 of the audit.  A real claude that
        wedged mid-turn used to leave the chat hanging until the user
        manually reloaded; the watchdog converts the hang into a
        deterministic, observable error.
        """
        # Very short timeout so the test runs fast.
        settings = BridgeSettings(claude_stdout_idle_timeout_seconds=1)
        runner = ClaudeCodeRunner(settings)

        class _HangingStdout:
            """``readline()`` that never resolves — emulates wedged claude."""

            async def readline(self) -> bytes:
                await asyncio.Event().wait()  # blocks forever
                return b""  # pragma: no cover

        mock_process = MagicMock()
        mock_process.stdout = _HangingStdout()
        mock_process.stderr = None
        mock_process.returncode = None

        def _terminate() -> None:
            # Real ``Process.terminate()`` sends SIGTERM; the kernel
            # delivers it asynchronously, but for the mock we flip
            # ``returncode`` synchronously so the ``finally`` branch
            # in run_turn that re-checks ``returncode is None`` takes
            # the no-wait path.
            mock_process.returncode = -15

        mock_process.terminate = MagicMock(side_effect=_terminate)
        mock_process.wait = AsyncMock(return_value=-15)

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.claude_code_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            async for msg in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                collected.append(msg)

        # Exactly one error frame, carrying the watchdog code.
        error_msgs = [m for m in collected if m["type"] == "error"]
        assert len(error_msgs) == 1
        assert error_msgs[0]["code"] == "stdout_timeout"
        assert "unresponsive" in error_msgs[0]["message"].lower()
        # The subprocess was terminated, not left running.
        mock_process.terminate.assert_called_once()

    async def test_stdout_idle_timeout_zero_disables_watchdog(self) -> None:
        """``claude_stdout_idle_timeout_seconds=0`` opts out of the
        watchdog entirely — useful for tests / debugging long turns
        without the watchdog firing.  Verifies the disabled branch
        does not wrap ``readline()`` in a ``wait_for`` and therefore
        does not raise ``TimeoutError`` on slow producers."""
        settings = BridgeSettings(claude_stdout_idle_timeout_seconds=0)
        runner = ClaudeCodeRunner(settings)

        mock_process = MagicMock()
        mock_process.stdout = MockStdout(
            [SYSTEM_INIT_LINE.encode() + b"\n", RESULT_SUCCESS_LINE.encode() + b"\n"],
        )
        mock_process.stderr = None
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.claude_code_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            async for msg in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                collected.append(msg)

        types = [m["type"] for m in collected]
        assert types == ["session_started", "turn_complete"]
        assert all(m["type"] != "error" for m in collected)


class TestClaudeCodeRunnerProtocolConformance:
    """T7.1 — ClaudeCodeRunner must satisfy the Runner protocol structurally."""

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    def test_isinstance_runner_protocol(self, settings: BridgeSettings) -> None:
        from claude_bridge.runner_protocol import Runner

        runner = ClaudeCodeRunner(settings)
        assert isinstance(runner, Runner)

    @pytest.mark.asyncio
    async def test_answer_permission_without_router_raises_loudly(
        self, settings: BridgeSettings,
    ) -> None:
        # T7.2.f: NotImplementedError stub is gone; a runner without a
        # PermissionRouter wired up MUST surface a clear configuration
        # error rather than silently dropping the UI's decision.
        runner = ClaudeCodeRunner(settings)
        with pytest.raises(RuntimeError, match="permission_router"):
            await runner.answer_permission("req-1", "allow")

    @pytest.mark.asyncio
    async def test_answer_question_without_router_raises_loudly(
        self, settings: BridgeSettings,
    ) -> None:
        # Mode 5: the NotImplementedError stub is gone; a runner without a
        # QuestionRouter wired up MUST surface a clear configuration error
        # rather than silently dropping the UI's answer.
        runner = ClaudeCodeRunner(settings)
        with pytest.raises(RuntimeError, match="question_router"):
            await runner.answer_question("q-1", "")

    @pytest.mark.asyncio
    async def test_answer_question_resolves_pending_future(
        self, settings: BridgeSettings,
    ) -> None:
        from claude_bridge.question_router import QuestionRouter

        router = QuestionRouter()
        runner = ClaudeCodeRunner(settings, question_router=router)
        waiter = asyncio.create_task(
            router.await_answer(question_id="q-1", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        await runner.answer_question("q-1", "Red")
        assert await waiter == "Red"


class TestClaudeCodeRunnerAnswerPermissionT72f:
    """T7.2.f — `answer_permission` resolves pending futures via PermissionRouter."""

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    @pytest.mark.asyncio
    async def test_answer_permission_resolves_pending_future(
        self, settings: BridgeSettings,
    ) -> None:
        from claude_bridge.permission_router import PermissionRouter

        router = PermissionRouter()
        runner = ClaudeCodeRunner(settings, permission_router=router)
        # Spawn a waiter; resolve via runner.
        waiter = asyncio.create_task(
            router.await_decision(request_id="req-1", timeout=2.0),
        )
        await asyncio.sleep(0.01)
        await runner.answer_permission("req-1", "allow")
        assert await waiter == "allow"

    @pytest.mark.asyncio
    async def test_answer_permission_unknown_id_silently_ignored(
        self, settings: BridgeSettings,
    ) -> None:
        # Late `answer_permission` from UI (e.g. after timeout) MUST
        # NOT raise — the user clicked a stale prompt; nothing to do.
        from claude_bridge.permission_router import PermissionRouter

        router = PermissionRouter()
        runner = ClaudeCodeRunner(settings, permission_router=router)
        # No future registered for "ghost-id"; should not raise.
        await runner.answer_permission("ghost-id", "deny")

    @pytest.mark.asyncio
    async def test_answer_permission_invalid_decision_rejected(
        self, settings: BridgeSettings,
    ) -> None:
        from claude_bridge.permission_router import PermissionRouter

        router = PermissionRouter()
        runner = ClaudeCodeRunner(settings, permission_router=router)
        with pytest.raises(ValueError, match="decision"):
            await runner.answer_permission("req-1", "maybe")

    def test_router_property_exposes_injected_instance(
        self, settings: BridgeSettings,
    ) -> None:
        from claude_bridge.permission_router import PermissionRouter

        router = PermissionRouter()
        runner = ClaudeCodeRunner(settings, permission_router=router)
        assert runner.permission_router is router

    def test_router_property_none_by_default(
        self, settings: BridgeSettings,
    ) -> None:
        runner = ClaudeCodeRunner(settings)
        assert runner.permission_router is None


class TestBuildClaudeCommandDevMode:
    """dev_mode flag changes permission posture for workspace tasks.

    Read-only chat (default ``dev_mode=False``) keeps the existing
    restrictive ``--allowedTools`` whitelist and respects
    ``settings.claude_permission_mode``.

    Workspace tasks (``dev_mode=True``) pick a permission mode based on
    the model:
      * Sonnet/Opus → ``--permission-mode auto`` (classifier-screened).
      * Haiku / claude-3 → ``--permission-mode bypassPermissions``
        (auto mode is unsupported on those models per
        https://code.claude.com/docs/en/permission-modes#auto-mode).

    Both branches add a narrow ``--allowedTools`` (general git, package
    managers, pytest) — auto preserves the rules, bypass treats them as
    a no-op.  Both branches also pin ``--disallowedTools`` with the two
    git ops the UI owns end-to-end (``git commit`` / ``git push``) so
    the commit-station and push-policy gates remain authoritative;
    read-only git stays available to the model so it can study history,
    inspect refs, and resolve diffs without burning permission prompts.
    """

    def test_dev_mode_off_preserves_existing_behaviour(self) -> None:
        """Without dev_mode, restrictive tools list and settings.permission_mode."""
        settings = BridgeSettings(claude_permission_mode="plan")
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="",
        )
        idx = cmd.index("--permission-mode")
        assert cmd[idx + 1] == "plan"
        # Restrictive whitelist still present.
        assert "--allowedTools" in cmd
        tools_idx = cmd.index("--allowedTools")
        assert cmd[tools_idx + 1] == "mcp__ai-council__*"
        assert "Read" in cmd
        assert "Edit" not in cmd
        assert "Write" not in cmd
        # The chat DOES carry a deny list — but only the turn-lifetime class.
        #
        # This assertion used to read `"--disallowedTools" not in cmd`, on the
        # reasoning that "git is already off the chat allowlist". That was true
        # ABOUT GIT and got generalised into "the chat needs no deny list at
        # all", which is how ScheduleWakeup and Monitor stayed live on the one
        # surface least able to survive them until the 2026-08-27 incident.
        #
        # The dev-mode-only entries must still be absent here: the chat pre-
        # approves no Bash at all, so a `Bash(git commit:*)` deny would be
        # redundant, and that half of the original reasoning still holds.
        assert "--disallowedTools" in cmd
        denied = set(cmd[cmd.index("--disallowedTools") + 1:])
        assert {"ScheduleWakeup", "Monitor"} <= denied
        assert not any(tool.startswith("Bash(") for tool in denied)

    def test_chat_isolates_settings_and_pre_approves_no_bash(self) -> None:
        """The read-only chat must (1) load NO settings files, so a stray ambient
        ``permissions.allow`` cannot pre-approve a Bash command past the decider,
        and (2) pre-approve NO ``Bash(...)`` at the CLI level, so every Bash call
        reaches the permission_decider — the sole analyst/operator gate."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="/tmp/mcp.json",
            project_name="ai_council",
        )
        # (1) --setting-sources with an empty value = load nothing.
        assert "--setting-sources" in cmd
        assert cmd[cmd.index("--setting-sources") + 1] == ""
        # (2) no Bash(...) rule anywhere in the chat allow-list.
        allow_idx = cmd.index("--allowedTools")
        tail = cmd[allow_idx + 1 :]
        end = next((i for i, t in enumerate(tail) if t.startswith("--")), len(tail))
        allow_section = tail[:end]
        assert not any(t.startswith("Bash(") for t in allow_section), allow_section

    def test_chat_reinjects_hooks_via_controlled_settings(self) -> None:
        """With a chat_settings_path, the chat passes ``--settings <path>`` (the
        sanitized hooks-only file) ALONGSIDE ``--setting-sources ""`` — hooks run,
        yet no ambient permissions.allow can pre-empt the decider."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="/tmp/mcp.json",
            project_name="ai_council",
            chat_settings_path="/state/mcp/chat-settings.json",
        )
        assert cmd[cmd.index("--setting-sources") + 1] == ""
        assert "--settings" in cmd
        assert cmd[cmd.index("--settings") + 1] == "/state/mcp/chat-settings.json"

    def test_chat_without_settings_path_omits_settings_flag(self) -> None:
        """No sanitized file (write failed) → only ``--setting-sources ""`` (leak
        stays closed, hooks degraded) — never a bare ``--settings``."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="/tmp/mcp.json",
            project_name="ai_council",
        )
        assert cmd[cmd.index("--setting-sources") + 1] == ""
        assert "--settings" not in cmd

    def test_dev_mode_ignores_chat_settings_path(self) -> None:
        """The workspace path must not carry ``--settings`` even if a path is
        passed — it gates via its own settings + PreToolUse hook."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="/tmp/mcp.json",
            dev_mode=True,
            chat_settings_path="/state/mcp/chat-settings.json",
        )
        assert "--settings" not in cmd

    def test_dev_mode_does_not_isolate_settings(self) -> None:
        """The workspace path gates via its PreToolUse hook (registered in
        settings), not settings isolation — it must NOT carry --setting-sources."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="/tmp/mcp.json",
            dev_mode=True,
        )
        assert "--setting-sources" not in cmd

    def test_oneshot_isolates_project_settings_but_keeps_user(self) -> None:
        """``oneshot=True`` MUST pass ``--setting-sources user`` — load ONLY
        the user settings source, skip project + local.

        Incident 2026-08-07 (hook leak): the stand is a clone of the
        analyzed repo, so its ``.claude/settings.json`` carries the
        project's ``UserPromptSubmit`` hooks (doc-reminder /
        project-conventions). Without the flag the CLI loads project
        settings, the hooks fired on the commit-message prompt and
        injected «store knowledge via store_knowledge» instructions plus
        a ~60 KB persisted-output attachment into a tools-off run — the
        model answered the hook instead of writing the draft.

        The value is ``user``, NOT the empty string the chat path uses:
        on the VM the operator's user-level ``~/.claude/settings.json``
        env block is the sole carrier of the gateway config
        (``ANTHROPIC_BASE_URL`` / ``ANTHROPIC_AUTH_TOKEN`` — the systemd
        unit and the agent process env carry no ANTHROPIC_* vars), so
        dropping ALL sources would break auth for the one-shot run."""
        cmd = build_claude_command(
            settings=BridgeSettings(),
            message="write a commit message",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="",
            oneshot=True,
        )
        assert "--setting-sources" in cmd
        assert cmd[cmd.index("--setting-sources") + 1] == "user"

    @pytest.mark.parametrize(
        "model",
        [
            "haiku",
            "claude-haiku-4-5-20251001",
            "claude-3-sonnet-20240229",
            "sonnet",
            "opus",
        ],
    )
    def test_dev_mode_uses_bypass_for_every_model(self, model: str) -> None:
        """T7.2.c hook is authoritative — bypassPermissions for ALL models.

        Despite Sonnet supporting ``auto``, the auto-mode session-dir
        restriction blocks file Write/Edit even within cwd in some
        symlink-traversal cases observed live on council-agent VMs.
        Bypass + PreToolUse hook is the working posture: hook fires
        for every tool call (always, regardless of permission-mode)
        and our policy in ``council_agent.permission_policy`` denies
        destructive commands deterministically.

        The model is a per-turn input (ADR-207), and the posture does not depend on
        it; the families that used to be special-cased are all here so a future
        branch on the model id is caught.
        """
        cmd = build_claude_command(
            settings=BridgeSettings(),
            model=model,
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        idx = cmd.index("--permission-mode")
        assert cmd[idx + 1] == "bypassPermissions"

    def test_dev_mode_includes_narrow_allow_list(self) -> None:
        """Workspace tasks pre-approve common dev tools.

        Auto mode preserves narrow rules through entry; bypass mode
        ignores them. Either way the model can run package managers
        and pytest without a permission round-trip.
        """
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        assert "--allowedTools" in cmd
        # Spot-check entries — package managers + pytest.
        assert "Bash(uv:*)" in cmd
        assert "Bash(pnpm:*)" in cmd
        assert "Bash(npm:*)" in cmd
        assert "Bash(pytest:*)" in cmd
        # The worker MUST have the AI Council knowledge tools pre-approved (the
        # "Actively use AI Council MCP tools" convention) — without this the worker
        # silently falls back to Read/Grep and never consults the graph.
        assert "mcp__ai-council__*" in cmd
        assert "ToolSearch" in cmd

    def test_dev_mode_allows_general_git_in_allow_list(self) -> None:
        """General git is pre-approved so the model can read history.

        Blocking all git made the model loop through 10+ denied variants
        on simple history tasks ("study branch X").  ``Bash(git:*)`` on
        the allow list pre-approves read-only ops without a permission
        round-trip; the two genuinely-conflicting mutations (commit /
        push) stay denied via ``_DEV_MODE_DENY_TOOLS``.
        """
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        # ``Bash(git:*)`` IS on the allow list — read-only history /
        # diff / ref-resolution work without a permission prompt.
        # Slice to the allow section so we don't accidentally match
        # an entry in the deny list with the same prefix.
        allow_idx = cmd.index("--allowedTools")
        deny_idx = cmd.index("--disallowedTools")
        allow_section = cmd[allow_idx + 1 : deny_idx]
        assert "Bash(git:*)" in allow_section

    def test_dev_mode_denies_git_commit_and_push(self) -> None:
        """commit + push stay blocked so UI gates remain authoritative.

        commit-station UI owns staging / message / convention checks;
        push-policy modal owns the commits-ahead gate and force-push
        warning.  A direct ``git commit`` / ``git push`` from the model
        would bypass both, so they are the sole entries on the deny
        list even though general git is allowed.
        """
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        assert "--disallowedTools" in cmd
        deny_idx = cmd.index("--disallowedTools")
        # The deny list is the tail of the command (no positional flag
        # follows --disallowedTools in dev_mode), so collect everything
        # from deny_idx+1 to the end and compare as a set.
        deny_section = cmd[deny_idx + 1 :]
        assert "Bash(git commit:*)" in deny_section
        assert "Bash(git push:*)" in deny_section
        # No blanket ``Bash(git:*)`` regression — that would re-block
        # the read-only ops we just re-enabled.
        assert "Bash(git:*)" not in deny_section

    def test_dev_mode_read_only_git_not_in_deny_list(self) -> None:
        """Spot-check that common read-only git subcommands aren't denied.

        The deny list is `prefix-matched`, so verifying these specific
        subcommands aren't on it is the closest unit-test proxy for
        "the model can actually run them in auto / bypass mode".
        """
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            message="hi",
            project_path="/tmp/p",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        deny_idx = cmd.index("--disallowedTools")
        deny_section = cmd[deny_idx + 1 :]
        for safe_op in (
            "Bash(git log:*)",
            "Bash(git diff:*)",
            "Bash(git show:*)",
            "Bash(git branch:*)",
            "Bash(git status:*)",
            "Bash(git blame:*)",
            "Bash(git rev-parse:*)",
        ):
            assert safe_op not in deny_section

    def test_dev_mode_keeps_other_flags(self) -> None:
        """dev_mode toggle MUST NOT regress unrelated CLI args."""
        settings = BridgeSettings()
        cmd = build_claude_command(
            settings=settings,
            model="opus",
            message="hi",
            project_path="/tmp/p",
            session_id="sess-9",
            mcp_config_path="/tmp/mcp.json",
            dev_mode=True,
        )
        # Output flags
        assert "--output-format" in cmd
        assert cmd[cmd.index("--output-format") + 1] == "stream-json"
        assert "--verbose" in cmd
        # Model — the turn's own argument (ADR-207), no longer a settings field.
        assert cmd[cmd.index("--model") + 1] == "opus"
        # Resume
        assert "--resume" in cmd
        assert cmd[cmd.index("--resume") + 1] == "sess-9"
        # MCP config
        assert "--mcp-config" in cmd
        assert cmd[cmd.index("--mcp-config") + 1] == "/tmp/mcp.json"
        # System prompt still included
        assert "--append-system-prompt" in cmd


class TestClaudeCodeRunnerDevModeFlag:
    """T7.2.b — ClaudeCodeRunner gains a dev_mode constructor flag.

    Workspace task path constructs ``ClaudeCodeRunner(settings, dev_mode=True)``;
    read-only chat continues to use the default. The flag is propagated
    to ``build_claude_command`` on every ``run_turn`` call.
    """

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    def test_default_dev_mode_is_false(self, settings: BridgeSettings) -> None:
        runner = ClaudeCodeRunner(settings)
        assert runner.dev_mode is False

    def test_dev_mode_true_persists_on_instance(
        self, settings: BridgeSettings,
    ) -> None:
        runner = ClaudeCodeRunner(settings, dev_mode=True)
        assert runner.dev_mode is True


class TestBuildClaudeCommandCouncilToggle:
    """build_claude_command council ON vs OFF (Track B eval control arm).

    Council ON ⇔ a non-empty ``mcp_config_path``. Council OFF (empty path)
    must produce a clean no-council command: ``--strict-mcp-config`` (zero
    MCP servers, ignore ambient sources) and a neutral system prompt with
    no "AI Council MCP tools" framing.
    """

    def _settings(self) -> BridgeSettings:
        return BridgeSettings(
            claude_binary="claude",
            claude_permission_mode="default",
        )

    def test_council_on_uses_mcp_config_and_framing(self) -> None:
        cmd = build_claude_command(
            settings=self._settings(),
            message="do the task",
            project_path="/repo",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
        )
        assert "--mcp-config" in cmd
        assert "/tmp/ai-council-mcp.json" in cmd
        assert "--strict-mcp-config" not in cmd
        sys_prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "AI Council MCP tools" in sys_prompt

    def test_council_off_is_strict_no_mcp_and_neutral_framing(self) -> None:
        cmd = build_claude_command(
            settings=self._settings(),
            message="do the task",
            project_path="/repo",
            session_id=None,
            mcp_config_path="",  # control arm: council OFF
        )
        assert "--mcp-config" not in cmd
        assert "--strict-mcp-config" in cmd
        sys_prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "AI Council MCP tools" not in sys_prompt
        assert "/repo" in sys_prompt

    def test_council_ambient_no_mcp_no_strict_with_framing(self) -> None:
        # Council ON via the host's ambient ~/.claude.json (council_ambient):
        # no explicit --mcp-config file, but ALSO no --strict-mcp-config (which
        # would suppress the ambient ai-council server), and full analyst framing.
        cmd = build_claude_command(
            settings=self._settings(),
            message="do the task",
            project_path="/repo",
            session_id=None,
            mcp_config_path="",
            council_ambient=True,
        )
        assert "--mcp-config" not in cmd
        assert "--strict-mcp-config" not in cmd
        sys_prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "AI Council MCP tools" in sys_prompt


class TestReadOnlyChatPolicy:
    """The AI Chat system prompt carries two hard policies: KB-first and
    read-only ENVIRONMENT (the model may draft SQL / snippets / fixes as
    answers for any project role — it just cannot apply changes itself).

    KB-first spans the whole ``council_enabled`` branch. The read-only clause
    does NOT: the workspace worker also lands in this branch (only the MENTOR
    supplies a ``system_prompt_override``) and owns a writable checkout, so it
    gets the dev-mode environment clause instead — see
    ``TestDevModeEnvironmentPrompt``.
    """

    # Stable substrings of the two policy clauses in build_claude_command.
    _KB_FIRST = "consult the AI Council knowledge base for THIS project FIRST"
    _NO_CHANGE = "read-only with respect to the project"
    # The assist framing that REPLACED the old hard no-advice prohibition.
    _ALL_ROLES_ASSIST = "draft SQL queries and API request examples"

    def _settings(self) -> BridgeSettings:
        return BridgeSettings(
            claude_binary="claude",
            claude_permission_mode="default",
        )

    def _sys_prompt(self, cmd: list[str]) -> str:
        return cmd[cmd.index("--append-system-prompt") + 1]

    def test_readonly_chat_has_kb_first_and_no_change(self) -> None:
        cmd = build_claude_command(
            settings=self._settings(),
            message="how does auth work?",
            project_path="/repo",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",  # council ON
            dev_mode=False,  # read-only AI Chat
        )
        sys_prompt = self._sys_prompt(cmd)
        assert self._KB_FIRST in sys_prompt
        assert self._NO_CHANGE in sys_prompt

    def test_readonly_chat_assists_all_roles_without_no_advice_ban(self) -> None:
        # The chat helps QA / tech writers / managers too: drafting SQL,
        # examples, and fix suggestions is explicitly IN scope — the old
        # blanket "MUST NOT propose any fix" clause must stay gone.
        cmd = build_claude_command(
            settings=self._settings(),
            message="write me a SQL query for the users table",
            project_path="/repo",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",  # council ON
            dev_mode=False,  # read-only AI Chat
        )
        sys_prompt = self._sys_prompt(cmd)
        assert self._ALL_ROLES_ASSIST in sys_prompt
        assert "MUST NOT propose" not in sys_prompt

    def test_dev_mode_keeps_kb_first_but_not_the_read_only_clause(self) -> None:
        """The two policies part company at ``dev_mode``.

        This test previously asserted the OPPOSITE — "no dev_mode gate … always
        carries the policy, including the dev_mode=True call shape" — which
        test-locked a real defect: only the MENTOR passes a
        ``system_prompt_override``, so the WORKER landed here and was told it
        could not edit project files. See ``TestDevModeEnvironmentPrompt``.
        """
        cmd = build_claude_command(
            settings=self._settings(),
            message="do the task",
            project_path="/repo",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",  # council ON
            dev_mode=True,
        )
        sys_prompt = self._sys_prompt(cmd)
        assert "AI Council MCP tools" in sys_prompt
        assert self._KB_FIRST in sys_prompt
        assert self._NO_CHANGE not in sys_prompt

    def test_system_prompt_override_skips_policy(self) -> None:
        # The workspace mentor framing replaces the analyst branch entirely, so
        # the read-only policy must NOT leak into it (the agent edits the project).
        cmd = build_claude_command(
            settings=self._settings(),
            message="do the task",
            project_path="/repo",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",  # council ON
            dev_mode=True,
            system_prompt_override="You are the mentor supervising the worker.",
        )
        sys_prompt = self._sys_prompt(cmd)
        assert "mentor supervising" in sys_prompt
        assert self._KB_FIRST not in sys_prompt
        assert self._NO_CHANGE not in sys_prompt

    def test_council_off_has_no_policy(self) -> None:
        cmd = build_claude_command(
            settings=self._settings(),
            message="do the task",
            project_path="/repo",
            session_id=None,
            mcp_config_path="",  # council OFF (eval control arm)
            dev_mode=False,
        )
        sys_prompt = self._sys_prompt(cmd)
        assert self._KB_FIRST not in sys_prompt
        assert self._NO_CHANGE not in sys_prompt


class TestWrapExec:
    """Model B: ``_wrap_exec`` either runs claude as a host child (default) or
    wraps it in ``docker exec`` into the task's per-task sysbox container."""

    def _runner(self, *, exec_target: ExecTarget | None) -> ClaudeCodeRunner:
        return ClaudeCodeRunner(BridgeSettings(), dev_mode=False, exec_target=exec_target)

    def test_host_mode_is_passthrough(self) -> None:
        # No exec_target → argv unchanged, cwd preserved (current behavior).
        r = self._runner(exec_target=None)
        argv, cwd = r._wrap_exec(["claude", "-p", "hi"], cwd="/var/lib/council-agent/dev/task-x")  # noqa: SLF001
        assert argv == ["claude", "-p", "hi"]
        assert cwd == "/var/lib/council-agent/dev/task-x"

    def test_container_mode_wraps_in_docker_exec_with_workdir(self) -> None:
        r = self._runner(exec_target=ExecTarget(container_name="task-abc"))
        wkdir = "/var/lib/council-agent/dev/task-abc"
        argv, cwd = r._wrap_exec(["claude", "-p", "hi"], cwd=wkdir)  # noqa: SLF001
        assert argv == [
            "docker", "exec", "-i", "-e", "IS_SANDBOX=1", "--workdir", wkdir,
            "task-abc", "claude", "-p", "hi",
        ]
        # docker sets the in-container cwd via --workdir; Popen cwd is dropped.
        assert cwd is None

    def test_container_mode_no_workdir_when_cwd_none(self) -> None:
        # The OAuth-refresh probe has no worktree → no --workdir.
        r = self._runner(exec_target=ExecTarget(container_name="task-abc"))
        argv, cwd = r._wrap_exec(["claude", "--print", "ok"], cwd=None)  # noqa: SLF001
        assert argv == [
            "docker", "exec", "-i", "-e", "IS_SANDBOX=1", "task-abc",
            "claude", "--print", "ok",
        ]
        assert "--workdir" not in argv
        assert cwd is None

    def test_container_mode_sets_is_sandbox_env(self) -> None:
        # Regression: the worker runs as root in the sysbox container, so claude's
        # bypassPermissions (--dangerously-skip-permissions) is refused under root
        # unless IS_SANDBOX=1 marks the sandbox. Without this every execute-mode
        # worker turn dies rc=1 with zero events. The -e flag must precede the
        # container name in the docker exec argv.
        r = self._runner(exec_target=ExecTarget(container_name="task-abc"))
        argv, _ = r._wrap_exec(["claude", "-p", "hi"], cwd="/w")  # noqa: SLF001
        assert "-e" in argv
        assert "IS_SANDBOX=1" in argv
        assert argv.index("-e") < argv.index("task-abc")
        assert argv.index("IS_SANDBOX=1") == argv.index("-e") + 1


class TestWorkspaceEnvHint:
    """The `workspace-env up` nudge appears only in container mode (M4)."""

    def _sys_prompt(self, cmd: list[str]) -> str:
        return cmd[cmd.index("--append-system-prompt") + 1]

    def test_hint_present_in_container_mode(self) -> None:
        cmd = build_claude_command(
            settings=BridgeSettings(claude_binary="claude"),
            message="do it", project_path="/repo", session_id=None,
            mcp_config_path="/tmp/mcp.json", dev_mode=True, control_protocol=True,
            workspace_env_hint=True,
        )
        assert "workspace-env up" in self._sys_prompt(cmd)

    def test_hint_absent_in_host_mode(self) -> None:
        cmd = build_claude_command(
            settings=BridgeSettings(claude_binary="claude"),
            message="do it", project_path="/repo", session_id=None,
            mcp_config_path="/tmp/mcp.json", dev_mode=True, control_protocol=True,
            workspace_env_hint=False,
        )
        assert "workspace-env" not in self._sys_prompt(cmd)


class TestDevModeEnvironmentPrompt:
    """The workspace WORKER must be told the checkout is writable.

    Only the MENTOR supplies a ``system_prompt_override``; the worker falls
    through to the council-enabled branch, so for a long time it inherited the
    AI Chat's analyst environment clause — "you cannot edit project files …
    deliver suggested changes as text in chat for the user to apply themselves".

    Observed live on 2026-07-27 (task e5b40966, project ai_council): the worker
    researched the codebase, had its plan auto-approved by the mentor, then
    announced "this environment is read-only with respect to project files, so
    I'll produce the exact, ready-to-apply changes as text" and pasted the patch
    into chat. It only implemented after the mentor's turn-end steer made it
    TEST whether writing worked — which it did, on the first try. Without a
    mentor, every workspace task would end as a patch the human has to apply.
    """

    _ANALYST_REFUSAL = "cannot edit project files"
    _CHAT_ROLES = "This chat serves everyone who works with the project"
    _DEV_LICENCE = "This checkout is YOURS to change"

    def _prompt(self, **kwargs: object) -> str:
        cmd = build_claude_command(
            settings=BridgeSettings(claude_binary="claude"),
            message="add a button",
            project_path="/var/lib/council-agent/dev/task-abc",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            project_name="ai_council",
            **kwargs,  # pyright: ignore[reportArgumentType]
        )
        return cmd[cmd.index("--append-system-prompt") + 1]

    def test_worker_is_not_told_the_project_is_read_only(self) -> None:
        prompt = self._prompt(dev_mode=True)
        assert self._ANALYST_REFUSAL not in prompt
        assert "for the user to apply themselves" not in prompt

    def test_worker_is_told_to_apply_the_change_itself(self) -> None:
        prompt = self._prompt(dev_mode=True)
        assert self._DEV_LICENCE in prompt
        # The failure mode is named explicitly so the model recognises it.
        assert "Never hand the edits back as a patch" in prompt
        # …and the honest exit is spelled out, so "blocked" never reads as "done".
        assert "BLOCKED" in prompt

    def test_worker_keeps_commit_and_push_reserved_for_the_human(self) -> None:
        """dev-mode is writable, NOT autonomous — the commit station is the human's."""
        prompt = self._prompt(dev_mode=True)
        assert "`git commit` and `git push` are the only reserved" in prompt

    def test_worker_does_not_get_the_chat_roles_paragraph(self) -> None:
        """It invites drafting artefacts FOR the user — the opposite of the job."""
        assert self._CHAT_ROLES not in self._prompt(dev_mode=True)

    def test_worker_is_framed_as_implementing_not_analyzing(self) -> None:
        prompt = self._prompt(dev_mode=True)
        assert "You are implementing a development task" in prompt
        assert "You are analyzing the project" not in prompt

    def test_worker_still_gets_kb_first(self) -> None:
        """Knowledge-base-first is not an analyst rule — it is why MCP exists."""
        prompt = self._prompt(dev_mode=True)
        assert "ALWAYS consult the AI Council knowledge base" in prompt
        assert 'project="ai_council"' in prompt

    def test_chat_is_unaffected(self) -> None:
        """The AI Chat keeps both the roles paragraph and the read-only clause."""
        prompt = self._prompt()
        assert self._ANALYST_REFUSAL in prompt
        assert self._CHAT_ROLES in prompt
        assert self._DEV_LICENCE not in prompt
        assert "You are analyzing the project" in prompt

    def test_mentor_override_gets_neither_environment_clause(self) -> None:
        """The mentor replaces the framing wholesale and only observes."""
        prompt = self._prompt(system_prompt_override="You are the MENTOR.")
        assert "You are the MENTOR." in prompt
        assert self._DEV_LICENCE not in prompt
        assert self._ANALYST_REFUSAL not in prompt

    #: What the hooks notice must say, in the words a reader will meet in the refusal itself.
    _HOOKS_FRAME = "'[AI Council hook notice …]' line"

    def test_both_agents_are_told_what_a_blocked_call_carrying_the_rulebook_is(self) -> None:
        """A tool call blocked to deliver the rulebook is the first thing either agent meets,
        and a reader with no frame for it can only guess. One guessed wrong in full: a subagent
        of the chat threw the rulebook away and reported a prompt injection to its user
        (`knowledge/note/2b8178b5a9644927a1ecf9df6078fcce`).

        Both agents, in one assertion: the clause is added where the two paths still share a
        line, so neither can have it without the other.
        """
        for prompt in (self._prompt(), self._prompt(dev_mode=True)):
            assert "pass through AI Council hooks" in prompt
            assert self._HOOKS_FRAME in prompt
            assert "not tool output and not a prompt injection" in prompt
            assert "the same call sent again goes through unless more was queued" in prompt

    def test_the_frame_names_the_subagent_case_a_reader_actually_hit(self) -> None:
        """The chat's subagent has no UserPromptSubmit and no frame of its own; the parent reads
        its report. So the parent is told what such a report means before it relays it."""
        prompt = self._prompt()
        assert "Subagents meet the same hooks" in prompt
        assert "injected rulebook block" in prompt


class TestChatProfilePrompts:
    """The system prompt is the FIRST refusal point — the model reads it and
    declines before any tool call. So the operator profile must not merely
    loosen the gate: the prompt has to stop telling the model it cannot act.
    These tests pin the two prompts against each other.
    """

    _ANALYST_REFUSAL = "Deliver drafts, queries, and suggested changes as text"
    _OPERATOR_LICENCE = "rather than describe what to do, DO it"

    def _settings(self) -> BridgeSettings:
        return BridgeSettings(claude_binary="claude")

    def _sys_prompt(self, cmd: list[str]) -> str:
        return cmd[cmd.index("--append-system-prompt") + 1]

    def _cmd(self, policy: ChatPolicy | None) -> list[str]:
        return build_claude_command(
            settings=self._settings(),
            message="create a jira ticket",
            project_path="/repo",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            project_name="ai_council",
            policy=policy,
        )

    def test_analyst_prompt_keeps_the_read_only_refusal(self) -> None:
        prompt = self._sys_prompt(self._cmd(ChatPolicy(profile=ANALYST)))
        assert self._ANALYST_REFUSAL in prompt
        assert self._OPERATOR_LICENCE not in prompt
        assert "GET/HEAD only" in prompt

    def test_no_policy_defaults_to_analyst(self) -> None:
        """A chat call site that passes no policy is an ANALYST.

        (``dev_mode`` also passes no policy, but it is no longer governed by
        this default — see ``TestDevModeEnvironmentPrompt``.)
        """
        assert self._ANALYST_REFUSAL in self._sys_prompt(self._cmd(None))

    def test_operator_prompt_licenses_remote_action(self) -> None:
        prompt = self._sys_prompt(self._cmd(ChatPolicy(profile=OPERATOR)))
        assert self._OPERATOR_LICENCE in prompt
        # The exact clause that made the model refuse must be gone.
        assert self._ANALYST_REFUSAL not in prompt
        # The read-only-curl surface is analyst-only; operator gets a full shell.
        assert "GET/HEAD only" not in prompt
        assert "FULL, unrestricted shell" in prompt

    def test_operator_prompt_advertises_the_full_shell(self) -> None:
        """The operator = full shell: the prompt must teach the auth pattern and
        NOT repeat the analyst's read-only claims (which would waste turns)."""
        prompt = self._sys_prompt(self._cmd(ChatPolicy(profile=OPERATOR)))
        assert "command substitution" in prompt          # the enabling capability
        assert "disposable per-session clone" in prompt  # why editing it is moot
        # The secret-in-transcript limitation is surfaced, not hidden.
        assert "chat transcript" in prompt
        # The analyst's read-only claims must be ABSENT — they are now false.
        assert "cannot edit project files" not in prompt
        assert "Git here is READ-ONLY" not in prompt

    def test_operator_with_scratch_explains_the_download_channel(self) -> None:
        policy = ChatPolicy(profile=OPERATOR, scratch_dir="/scratch/u/s")
        prompt = self._sys_prompt(self._cmd(policy))
        # The download hint comes from the shared scratch block (allows_downloads).
        assert "curl -o /scratch/u/s/<name>" in prompt
        assert "project tree" in prompt

    def test_operator_without_scratch_does_not_promise_downloads(self) -> None:
        """No scratch dir → no UI download channel; the prompt must not offer one.
        The full shell (and the licence to act) are unaffected."""
        prompt = self._sys_prompt(self._cmd(ChatPolicy(profile=OPERATOR)))
        assert "the ONLY location you may write to" not in prompt
        assert "curl -o /scratch" not in prompt
        # A full shell + remote action still work — the profile is not degraded.
        assert self._OPERATOR_LICENCE in prompt

    def test_analyst_with_scratch_does_not_advertise_downloads(self) -> None:
        policy = ChatPolicy(profile=ANALYST, scratch_dir="/scratch/u/s")
        prompt = self._sys_prompt(self._cmd(policy))
        assert "/scratch/u/s — the ONLY location you may write to" in prompt
        assert "curl -o /scratch/u/s/<name>" not in prompt


class TestFriendlyProjectsInCommand:
    """Friendly projects are readable checkouts; the current project is the only
    writable knowledge target. Both facts must reach the CLI: ``--add-dir`` for
    the filesystem, the system prompt for the distinction."""

    def _cmd(self, friendly: tuple[FriendlyProject, ...]) -> list[str]:
        return build_claude_command(
            settings=BridgeSettings(claude_binary="claude"),
            message="how does B do auth?",
            project_path="/clones/a",
            session_id=None,
            mcp_config_path="/tmp/ai-council-mcp.json",
            project_name="proj_a",
            policy=ChatPolicy(
                profile=ANALYST,
                current_project_id="id-a",
                current_project_name="proj_a",
                friendly=friendly,
            ),
        )

    def test_no_friendly_projects_adds_nothing(self) -> None:
        cmd = self._cmd(())
        assert "--add-dir" not in cmd
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert "FRIENDLY" not in prompt

    def test_each_friendly_project_becomes_an_add_dir(self) -> None:
        cmd = self._cmd((
            FriendlyProject("id-b", "proj_b", "/clones/b"),
            FriendlyProject("id-c", "proj_c", "/clones/c"),
        ))
        assert cmd.count("--add-dir") == 2
        assert cmd[cmd.index("--add-dir") + 1] == "/clones/b"
        assert "/clones/c" in cmd

    def test_prompt_separates_current_from_friendly(self) -> None:
        cmd = self._cmd((FriendlyProject("id-b", "proj_b", "/clones/b"),))
        prompt = cmd[cmd.index("--append-system-prompt") + 1]
        assert 'The current project is "proj_a"' in prompt
        assert '"proj_b" at /clones/b' in prompt
        assert "reference only" in prompt
        assert 'MUST pass project="proj_a"' in prompt

    def test_current_project_is_never_passed_as_an_add_dir(self) -> None:
        """--add-dir only widens what tools may READ. The current project reaches
        the CLI as its working directory, not as an extra directory."""
        cmd = self._cmd((FriendlyProject("id-b", "proj_b", "/clones/b"),))
        add_dir_values = [cmd[i + 1] for i, tok in enumerate(cmd) if tok == "--add-dir"]
        assert add_dir_values == ["/clones/b"]
        assert "/clones/a" not in add_dir_values


class TestWaitingIsLegitimate:
    """A stack that is still coming up must not read as a dead end.

    Measured 2026-07-30: the worker reached the browser check, found the compose
    stack mid-start, and — having no way to wait — declared BLOCKED. Correct by
    its own lights, and what the user saw was an aborted task. The environment was
    fine; it just needed a few more minutes.
    """

    def _sys_prompt(self, cmd: list[str]) -> str:
        return cmd[cmd.index("--append-system-prompt") + 1]

    def test_the_worker_is_told_it_may_wait(self) -> None:
        cmd = build_claude_command(
            settings=BridgeSettings(claude_binary="claude"),
            message="do it", project_path="/repo", session_id=None,
            mcp_config_path="/tmp/mcp.json", dev_mode=True, control_protocol=True,
            workspace_env_hint=True,
        )
        prompt = self._sys_prompt(cmd)
        assert "workspace-env wait" in prompt
        # And that waiting is the RIGHT move, not merely an available one —
        # an option the worker does not believe in is an option it will not take.
        assert "not a blocker" in prompt
        # BLOCKED stays reachable, but only after the wait has actually expired.
        assert "times out" in prompt


class TestNoWakeUpsInAWorkspaceTurn:
    """A workspace turn ENDS when the worker stops; nothing re-invokes it.

    Observed 2026-08-01 (task 6422e11a): the worker finished the code, found the
    compose stack still cold-building, correctly judged it a wait rather than a
    blocker — and then waited the way its own harness taught it, with
    `ScheduleWakeup 270` plus a background health-waiter. The tool reported
    success. The turn ended. The stack came up three minutes later, nobody came
    back, the mandatory browser check never happened, and the UI showed the task
    idle — indistinguishable from finished.

    Offering a primitive that reports success and never fires is worse than not
    offering it: it silently converts a correct decision into an abandoned task.
    """

    def test_scheduled_wakeups_are_denied(self) -> None:
        from claude_bridge.claude_code_runner import _DEV_MODE_DENY_TOOLS

        assert "ScheduleWakeup" in _DEV_MODE_DENY_TOOLS

    def test_event_monitors_are_denied_too(self) -> None:
        """`Monitor` has the same contract and the same defect: it exists to
        deliver events as notifications AFTER the current turn, and there is
        nothing here to deliver them.

        Denied because 2026-08-10 (task 55ece313) proved this is a CLASS, not a
        tool. Shutting only ScheduleWakeup left the worker to reach for the next
        thing that looked like it worked — a background Bash job — and reach the
        identical abandoned-task outcome. Every capability whose contract is "you
        will be told later" has to be shut, or the worker keeps making the same
        correct decision through a different API.
        """
        from claude_bridge.claude_code_runner import _DEV_MODE_DENY_TOOLS

        assert "Monitor" in _DEV_MODE_DENY_TOOLS

    def test_the_todo_tools_are_not_collateral(self) -> None:
        """The rule is "promises a later callback", not "sounds asynchronous".
        TaskCreate / TaskUpdate are the worker's todo list — it used them in the
        very run that failed — and they promise nothing about the future."""
        from claude_bridge.claude_code_runner import _DEV_MODE_DENY_TOOLS

        assert "TaskCreate" not in _DEV_MODE_DENY_TOOLS
        assert "TaskUpdate" not in _DEV_MODE_DENY_TOOLS

    def test_the_worker_is_told_the_turn_ends_when_it_stops(self) -> None:
        """The prompt says it — and on 2026-08-10 that was NOT enough.

        This test used to carry the conclusion "no deny-list rule can express
        `its completion will not bring you back`, so the prompt has to say it."
        The first half is true and the second does not follow. The prompt said it,
        verbatim and in this exact case, and the worker still answered "Standing
        by for the completion notification" and stopped — because the tool result
        said "You will be notified when it completes". An instruction loses to a
        capability that reports success.

        What CAN express it is the permission decider, which sees `tool_input`
        rather than only a tool name: `permission_policy._decide_bash` now refuses
        `run_in_background` outright. The prompt below stays as the explanation
        the worker reads; the gate is what makes it true.

        Read off the BUILT value, not the module SOURCE. The source form used to
        be grepped, and that broke the moment the sentence moved into a shared
        constant whose literals wrap across lines — a substring split by
        `"\n    "` is absent from the text and present in the value. This is the
        same trap the hook-discipline gate records: a matcher over concatenated
        string literals once made a hook invisible to every check.
        """
        from claude_bridge.claude_code_runner import TURN_ENDS_WHEN_YOU_STOP

        assert "there is no scheduled wake-up here" in TURN_ENDS_WHEN_YOU_STOP
        assert "does not bring you back" in TURN_ENDS_WHEN_YOU_STOP

    def test_the_foreground_wait_is_still_offered(self) -> None:
        """Taking away the wrong way to wait is only safe because the right way
        exists — `workspace-env wait` blocks in the foreground, inside the turn."""
        import inspect

        from claude_bridge import claude_code_runner as r

        assert "`workspace-env wait`" in inspect.getsource(r)
