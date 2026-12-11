"""Tests for Codex CLI runner — JSONL stream parsing + command builder.

T7.3 from `knowledge/note/22e46db9d2f748d8b6475262d79d8eba` (P7 multi-runner support, ADR-026).

This file covers T7.3.a (skeleton + ``build_codex_command``) and T7.3.b
(``parse_codex_stream_line``). Subprocess plumbing (``run_turn``) lands
in T7.3.c — its tests use the same ``MockStdout`` pattern as
``test_claude_code_runner.py`` and will be added then.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from claude_bridge.codex_runner import (
    CodexRunner,
    build_codex_command,
    parse_codex_stream_line,
)
from claude_bridge.config import BridgeSettings
from claude_bridge.protocol import ServerMessage


class MockStdout:
    """Async iterator over byte lines for mocking subprocess stdout.

    Mirrors the helper in ``test_claude_code_runner.py`` so tests in
    both modules look symmetric.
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

# -------------------------------------------------------------------------
# Fixture lines: mirror real Codex CLI `exec --json` output. Field schemas
# are taken from OpenAI Codex docs (developers.openai.com/codex/noninteractive,
# /codex/cli/reference) and the Codex SDK architecture page
# (hexdocs.pm/codex_sdk/02-architecture.html).
# -------------------------------------------------------------------------


THREAD_STARTED_LINE = json.dumps({
    "type": "thread.started",
    "thread_id": "0199a213-81c0-7800-8aa1-bbab2a035a53",
})

TURN_STARTED_LINE = json.dumps({"type": "turn.started"})

ITEM_STARTED_COMMAND_LINE = json.dumps({
    "type": "item.started",
    "item": {
        "id": "item_1",
        "type": "command_execution",
        "command": "bash -lc ls",
        "status": "in_progress",
    },
})

ITEM_COMPLETED_COMMAND_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_1",
        "type": "command_execution",
        "command": "bash -lc ls",
        "aggregated_output": "docs\nsdk\nexamples\n",
        "exit_code": 0,
        "status": "completed",
    },
})

ITEM_COMPLETED_COMMAND_FAILED_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_2",
        "type": "command_execution",
        "command": "bash -lc 'false'",
        "aggregated_output": "",
        "exit_code": 1,
        "status": "failed",
    },
})

ITEM_COMPLETED_AGENT_MESSAGE_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_3",
        "type": "agent_message",
        "text": "Repo contains docs, sdk, and examples directories.",
    },
})

ITEM_COMPLETED_REASONING_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_4",
        "type": "reasoning",
        "summary": "Listing files to understand layout.",
    },
})

ITEM_STARTED_MCP_LINE = json.dumps({
    "type": "item.started",
    "item": {
        "id": "item_5",
        "type": "mcp_tool_call",
        "server": "ai-council",
        "tool": "explore_entity",
        "arguments": {"fqn": "my.module"},
        "status": "in_progress",
    },
})

ITEM_COMPLETED_MCP_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_5",
        "type": "mcp_tool_call",
        "server": "ai-council",
        "tool": "explore_entity",
        "arguments": {"fqn": "my.module"},
        "result": "Entity: my.module (Package)",
        "status": "completed",
    },
})

ITEM_COMPLETED_MCP_ERROR_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_6",
        "type": "mcp_tool_call",
        "server": "ai-council",
        "tool": "explore_entity",
        "arguments": {"fqn": "missing"},
        "result": "Error: not found",
        "status": "failed",
    },
})

ITEM_COMPLETED_FILE_CHANGE_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_7",
        "type": "file_change",
        "changes": [{"path": "src/foo.py", "kind": "modified"}],
        "status": "completed",
    },
})

ITEM_COMPLETED_WEB_SEARCH_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_8",
        "type": "web_search",
        "query": "asyncio subprocess kill",
        "status": "completed",
    },
})

ITEM_COMPLETED_TODO_LIST_LINE = json.dumps({
    "type": "item.completed",
    "item": {
        "id": "item_9",
        "type": "todo_list",
        "items": [{"task": "fix bug", "done": False}],
        "status": "completed",
    },
})

ITEM_UPDATED_LINE = json.dumps({
    "type": "item.updated",
    "item": {
        "id": "item_1",
        "type": "command_execution",
        "command": "bash -lc ls",
        "status": "in_progress",
    },
})

TURN_COMPLETED_LINE = json.dumps({
    "type": "turn.completed",
    "usage": {
        "input_tokens": 24763,
        "cached_input_tokens": 24448,
        "output_tokens": 122,
    },
})

TURN_FAILED_LINE = json.dumps({
    "type": "turn.failed",
    "error": {"message": "Rate limit exceeded", "code": "rate_limit"},
})

ERROR_LINE = json.dumps({
    "type": "error",
    "message": "Internal failure",
})


# -------------------------------------------------------------------------
# Parser tests
# -------------------------------------------------------------------------


class TestParseCodexStreamLine:
    """Pure parser: Codex JSONL → list[ServerMessage] | None."""

    def test_thread_started_returns_session_started(self) -> None:
        msgs = parse_codex_stream_line(THREAD_STARTED_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "session_started"
        assert msg["session_id"] == "0199a213-81c0-7800-8aa1-bbab2a035a53"
        # Codex doesn't include model in thread.started yet (per
        # github.com/openai/codex/issues/14736); empty string is acceptable.
        assert "model" in msg

    def test_turn_started_skipped(self) -> None:
        # turn.started has no payload we care about; bridge-side it's noise.
        assert parse_codex_stream_line(TURN_STARTED_LINE) == []

    def test_item_started_command_returns_tool_start(self) -> None:
        msgs = parse_codex_stream_line(ITEM_STARTED_COMMAND_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "tool_start"
        assert msg["tool_use_id"] == "item_1"
        assert msg["tool"] == "command_execution"
        assert msg["input"] == {"command": "bash -lc ls"}

    def test_item_completed_command_returns_tool_result(self) -> None:
        msgs = parse_codex_stream_line(ITEM_COMPLETED_COMMAND_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "tool_result"
        assert msg["tool_use_id"] == "item_1"
        assert "docs" in msg["content"]
        assert msg["is_error"] is False

    def test_item_completed_command_failed_marks_error(self) -> None:
        msgs = parse_codex_stream_line(ITEM_COMPLETED_COMMAND_FAILED_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "tool_result"
        assert msg["is_error"] is True

    def test_item_completed_agent_message_returns_text_delta(self) -> None:
        msgs = parse_codex_stream_line(ITEM_COMPLETED_AGENT_MESSAGE_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "text_delta"
        assert msg["text"] == "Repo contains docs, sdk, and examples directories."

    def test_item_completed_reasoning_returns_thinking_delta(self) -> None:
        msgs = parse_codex_stream_line(ITEM_COMPLETED_REASONING_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "thinking_delta"
        assert "Listing files" in msg["text"]

    def test_item_started_mcp_tool_call_returns_tool_start(self) -> None:
        msgs = parse_codex_stream_line(ITEM_STARTED_MCP_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "tool_start"
        assert msg["tool_use_id"] == "item_5"
        # Tool name namespaced as MCP server::tool so UI can reuse the
        # mcp__... rendering it already does for Claude.
        assert msg["tool"] == "ai-council::explore_entity"
        assert msg["input"] == {"fqn": "my.module"}

    def test_item_completed_mcp_tool_call_returns_tool_result(self) -> None:
        msgs = parse_codex_stream_line(ITEM_COMPLETED_MCP_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "tool_result"
        assert msg["tool_use_id"] == "item_5"
        assert "Entity: my.module" in msg["content"]
        assert msg["is_error"] is False

    def test_item_completed_mcp_failed_marks_error(self) -> None:
        msgs = parse_codex_stream_line(ITEM_COMPLETED_MCP_ERROR_LINE)
        assert msgs is not None
        msg = msgs[0]
        assert msg["type"] == "tool_result"
        assert msg["is_error"] is True

    def test_item_completed_file_change_skipped(self) -> None:
        # File-change events are surfaced via diff panel (T6.5) reading
        # working-tree state, not via the chat stream — the runner drops
        # them (matches Claude pattern of not emitting per-edit events).
        assert parse_codex_stream_line(ITEM_COMPLETED_FILE_CHANGE_LINE) == []

    def test_item_completed_web_search_skipped(self) -> None:
        assert parse_codex_stream_line(ITEM_COMPLETED_WEB_SEARCH_LINE) == []

    def test_item_completed_todo_list_skipped(self) -> None:
        assert parse_codex_stream_line(ITEM_COMPLETED_TODO_LIST_LINE) == []

    def test_item_updated_skipped(self) -> None:
        # item.updated is mid-execution progress — no protocol message;
        # only item.started / item.completed produce events.
        assert parse_codex_stream_line(ITEM_UPDATED_LINE) == []

    def test_turn_completed_returns_turn_complete(self) -> None:
        msgs = parse_codex_stream_line(TURN_COMPLETED_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "turn_complete"
        assert "cost_usd" not in msg, "tokens only — no price rides a turn"
        # session_id is empty string here — turn.completed doesn't repeat
        # the thread_id (clients track it from thread.started).
        assert msg["session_id"] == ""

    def test_turn_completed_attaches_normalised_usage(self) -> None:
        # T9.2: the normalised token breakdown rides on turn_complete.
        # Codex input_tokens INCLUDES cache → non-cached = input - cached.
        # The stream names no model (github.com/openai/codex/issues/14736): the runner's own one is used.
        msgs = parse_codex_stream_line(TURN_COMPLETED_LINE, "gpt-5")
        assert msgs is not None
        msg = msgs[0]
        assert msg["type"] == "turn_complete"  # narrow union → TurnCompleteResponse
        assert msg["usage"] == {"reported": True, "models": [{
            "model": "gpt-5", "input_tokens": 24763 - 24448, "output_tokens": 122, "cache_read_tokens": 24448,
            "cache_creation_tokens": 0, "cache_creation_five_minute_tokens": 0, "cache_creation_one_hour_tokens": 0,
            "thinking_tokens": 0}]}

    def test_turn_failed_returns_error(self) -> None:
        msgs = parse_codex_stream_line(TURN_FAILED_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "error"
        assert "Rate limit" in msg["message"]
        assert msg["code"] == "codex_turn_failed"

    def test_top_level_error_returns_error(self) -> None:
        msgs = parse_codex_stream_line(ERROR_LINE)
        assert msgs is not None
        assert len(msgs) == 1
        msg = msgs[0]
        assert msg["type"] == "error"
        assert "Internal failure" in msg["message"]
        assert msg["code"] == "codex_error"

    def test_invalid_json_returns_none(self) -> None:
        assert parse_codex_stream_line("not json") is None

    def test_empty_line_returns_empty_list(self) -> None:
        assert parse_codex_stream_line("") == []
        assert parse_codex_stream_line("   ") == []

    def test_unknown_top_level_type_returns_none(self) -> None:
        # An unrecognised top-level type bubbles up as None so the caller
        # logs the line for diagnostics — same contract as the Claude
        # parser (`parse_stream_line`).
        raw = json.dumps({"type": "future_event_type", "data": 42})
        assert parse_codex_stream_line(raw) is None

    def test_unknown_item_type_returns_none(self) -> None:
        # Unknown item.type → loud (None) so we surface schema drift; we
        # explicitly skip known-but-unmapped types (file_change etc.).
        raw = json.dumps({
            "type": "item.completed",
            "item": {"id": "x", "type": "future_item_type"},
        })
        assert parse_codex_stream_line(raw) is None

    def test_item_payload_must_be_dict(self) -> None:
        # Defensive: a malformed item field (e.g. None, list) returns None
        # rather than crashing the runner mid-stream.
        raw = json.dumps({"type": "item.completed", "item": None})
        assert parse_codex_stream_line(raw) is None


# -------------------------------------------------------------------------
# Command-builder tests
# -------------------------------------------------------------------------


class TestBuildCodexCommand:
    """Pure command-line builder: BridgeSettings + per-call args → argv list."""

    def test_basic_command(self) -> None:
        settings = BridgeSettings(codex_binary="codex", codex_model="gpt-5")
        cmd = build_codex_command(
            settings=settings,
            message="hello",
            session_id=None,
            mcp_config_path="",
        )
        # Subcommand is `exec` — non-interactive run.
        assert cmd[0] == "codex"
        assert cmd[1] == "exec"
        # --json before any sandbox/approval flags, prompt last.
        assert "--json" in cmd
        assert "--model" in cmd
        idx = cmd.index("--model")
        assert cmd[idx + 1] == "gpt-5"
        # Final positional is the prompt.
        assert cmd[-1] == "hello"

    def test_default_dev_mode_off_uses_read_only_sandbox(self) -> None:
        settings = BridgeSettings()
        cmd = build_codex_command(
            settings=settings,
            message="hi",
            session_id=None,
            mcp_config_path="",
        )
        assert "--sandbox" in cmd
        idx = cmd.index("--sandbox")
        assert cmd[idx + 1] == "read-only"

    def test_dev_mode_uses_workspace_write_sandbox(self) -> None:
        settings = BridgeSettings()
        cmd = build_codex_command(
            settings=settings,
            message="edit foo.py",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        idx = cmd.index("--sandbox")
        assert cmd[idx + 1] == "workspace-write"

    def test_settings_sandbox_override_takes_precedence_when_dev_mode_off(self) -> None:
        # Operators can pin the read-only sandbox to a tighter custom
        # value via env (BridgeSettings.codex_sandbox); we honour it.
        settings = BridgeSettings(codex_sandbox="danger-full-access")
        cmd = build_codex_command(
            settings=settings,
            message="hi",
            session_id=None,
            mcp_config_path="",
        )
        idx = cmd.index("--sandbox")
        assert cmd[idx + 1] == "danger-full-access"

    def test_dev_mode_overrides_settings_sandbox(self) -> None:
        # dev_mode=True is the workspace-task posture: workspace-write
        # always, regardless of settings (mirror of T7.2.b for Claude
        # where dev_mode forces --permission-mode default).
        settings = BridgeSettings(codex_sandbox="read-only")
        cmd = build_codex_command(
            settings=settings,
            message="edit",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        idx = cmd.index("--sandbox")
        assert cmd[idx + 1] == "workspace-write"

    def test_approval_policy_always_never(self) -> None:
        # Codex's `exec --json` cannot surface approvals via JSONL stream
        # (per OpenAI docs developers.openai.com/codex/cli/reference);
        # the safe posture for non-interactive bridged use is always
        # `--ask-for-approval never` — sandbox is the safety net. T7.3.d
        # documents the divergence from ADR-026 §3.
        settings = BridgeSettings()
        cmd = build_codex_command(
            settings=settings,
            message="hi",
            session_id=None,
            mcp_config_path="",
        )
        assert "--ask-for-approval" in cmd
        idx = cmd.index("--ask-for-approval")
        assert cmd[idx + 1] == "never"

    def test_resume_session_uses_resume_subcommand(self) -> None:
        # Codex `exec resume <session_id> "follow-up"` is the documented
        # resume syntax (NOT `--resume <id>` — that's Claude). The
        # builder swaps `exec` for `exec resume <id>` when session_id is
        # supplied.
        settings = BridgeSettings()
        cmd = build_codex_command(
            settings=settings,
            message="follow up",
            session_id="thread-abc-123",
            mcp_config_path="",
        )
        assert cmd[0] == "codex"
        assert cmd[1] == "exec"
        assert cmd[2] == "resume"
        assert cmd[3] == "thread-abc-123"
        assert cmd[-1] == "follow up"

    def test_no_resume_when_no_session(self) -> None:
        settings = BridgeSettings()
        cmd = build_codex_command(
            settings=settings,
            message="first msg",
            session_id=None,
            mcp_config_path="",
        )
        assert "resume" not in cmd

    def test_attachments_appended_as_xml_tags(self) -> None:
        # Attachment XML tags mirror the Claude builder format (T7.2.a)
        # so the assistant's tool-use surface (Read) sees the same
        # framing regardless of vendor. Codex doesn't have a native
        # attachment slot, so we inline the path tags into the prompt.
        settings = BridgeSettings()
        cmd = build_codex_command(
            settings=settings,
            message="describe diagram",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[
                ("/tmp/img.png", "image/png", "img.png"),
                ("/tmp/data.csv", "text/csv", "data.csv"),
            ],
        )
        prompt = cmd[-1]
        assert "describe diagram" in prompt
        assert '<attached_image path="/tmp/img.png" />' in prompt
        assert '<attached_file path="/tmp/data.csv" name="data.csv" />' in prompt

    def test_no_attachments_leaves_prompt_unchanged(self) -> None:
        settings = BridgeSettings()
        cmd = build_codex_command(
            settings=settings,
            message="hello",
            session_id=None,
            mcp_config_path="",
            attachment_paths=None,
        )
        assert cmd[-1] == "hello"


# -------------------------------------------------------------------------
# Runner conformance + dev-mode/permission-router properties
# -------------------------------------------------------------------------


class TestCodexRunnerSkeleton:
    """T7.3.a — class shape, ctor, properties, Runner conformance."""

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    def test_default_dev_mode_is_false(self, settings: BridgeSettings) -> None:
        runner = CodexRunner(settings)
        assert runner.dev_mode is False

    def test_dev_mode_true_persists(self, settings: BridgeSettings) -> None:
        runner = CodexRunner(settings, dev_mode=True)
        assert runner.dev_mode is True

    def test_is_running_false_initially(self, settings: BridgeSettings) -> None:
        runner = CodexRunner(settings)
        assert runner.is_running is False

    def test_last_stderr_empty_initially(self, settings: BridgeSettings) -> None:
        runner = CodexRunner(settings)
        assert runner.last_stderr == ""

    def test_isinstance_runner_protocol(self, settings: BridgeSettings) -> None:
        from claude_bridge.runner_protocol import Runner

        runner = CodexRunner(settings)
        assert isinstance(runner, Runner)


class TestCodexRunnerPermissionStubs:
    """T7.3.a — answer_* stubs MUST be loud rather than silent.

    Codex `exec --json` cannot surface approvals via the JSONL stream
    (per OpenAI docs); the stub raises NotImplementedError with a clear
    message pointing to the divergence from ADR-026 §3 and where the
    real surface will land. Real plumbing arrives with T7.3.d.
    """

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    @pytest.mark.asyncio
    async def test_answer_permission_raises_documented_error(
        self, settings: BridgeSettings,
    ) -> None:
        runner = CodexRunner(settings)
        with pytest.raises(NotImplementedError, match="Codex"):
            await runner.answer_permission("req-1", "allow")

    @pytest.mark.asyncio
    async def test_answer_question_raises_documented_error(
        self, settings: BridgeSettings,
    ) -> None:
        runner = CodexRunner(settings)
        with pytest.raises(NotImplementedError, match="Codex"):
            await runner.answer_question("q-1", "answer text")

    @pytest.mark.asyncio
    async def test_cancel_noop_when_no_process(self, settings: BridgeSettings) -> None:
        runner = CodexRunner(settings)
        await runner.cancel()  # Must not raise.


class TestCodexRunnerRunTurn:
    """T7.3.c — subprocess plumbing for ``codex exec --json``.

    Mirrors ``TestClaudeCodeRunner`` in
    ``tests/unit/test_claude_bridge/test_claude_code_runner.py`` —
    same ``MockStdout`` + ``patch(...asyncio.create_subprocess_exec)``
    pattern, just feeding Codex JSONL lines instead of Claude
    stream-json.
    """

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    @pytest.fixture
    def runner(self, settings: BridgeSettings) -> CodexRunner:
        return CodexRunner(settings)

    async def test_run_turn_streams_messages(self, runner: CodexRunner) -> None:
        """run_turn yields parsed messages as Codex JSONL lines arrive."""
        lines = [
            THREAD_STARTED_LINE,
            TURN_STARTED_LINE,
            ITEM_COMPLETED_AGENT_MESSAGE_LINE,
            TURN_COMPLETED_LINE,
        ]

        mock_process = MagicMock()
        mock_process.stdout = MockStdout([line.encode() + b"\n" for line in lines])
        mock_process.stderr = None
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.codex_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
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

    async def test_run_turn_unparsed_lines_are_logged_not_yielded(
        self, runner: CodexRunner,
    ) -> None:
        """Lines that fail to parse are logged but don't break the stream."""
        good = THREAD_STARTED_LINE
        garbage = "this is not json"
        end = TURN_COMPLETED_LINE

        mock_process = MagicMock()
        mock_process.stdout = MockStdout([
            good.encode() + b"\n",
            garbage.encode() + b"\n",
            end.encode() + b"\n",
        ])
        mock_process.stderr = None
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.codex_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            async for msg in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                collected.append(msg)

        # Garbage line filtered out; only the two real events come through.
        types = [m["type"] for m in collected]
        assert types == ["session_started", "turn_complete"]

    async def test_run_turn_no_output_yields_nothing(self, runner: CodexRunner) -> None:
        mock_process = MagicMock()
        mock_process.stdout = MockStdout([])
        mock_process.stderr = None
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.codex_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            async for msg in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                collected.append(msg)

        assert collected == []

    async def test_last_stderr_captured_after_run(self, runner: CodexRunner) -> None:
        """Codex stderr is captured into ``last_stderr`` for diagnostics."""
        mock_stderr = AsyncMock()
        mock_stderr.read = AsyncMock(return_value=b"codex error: bad model\n")

        mock_process = MagicMock()
        mock_process.stdout = MockStdout([])
        mock_process.stderr = mock_stderr
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        with patch(
            "claude_bridge.codex_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            async for _ in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                pass  # pragma: no cover

        assert runner.last_stderr == "codex error: bad model\n"

    async def test_last_stderr_reset_between_runs(self, runner: CodexRunner) -> None:
        """Each ``run_turn`` resets ``last_stderr`` at the start."""
        # First run: stderr produced
        mock_stderr_1 = AsyncMock()
        mock_stderr_1.read = AsyncMock(return_value=b"first error")

        mock_process_1 = MagicMock()
        mock_process_1.stdout = MockStdout([])
        mock_process_1.stderr = mock_stderr_1
        mock_process_1.wait = AsyncMock(return_value=0)
        mock_process_1.returncode = 0

        with patch(
            "claude_bridge.codex_runner.asyncio.create_subprocess_exec",
            return_value=mock_process_1,
        ):
            async for _ in runner.run_turn(
                message="m1",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                pass  # pragma: no cover

        assert runner.last_stderr == "first error"

        # Second run: no stderr — last_stderr must reset.
        mock_process_2 = MagicMock()
        mock_process_2.stdout = MockStdout([TURN_COMPLETED_LINE.encode() + b"\n"])
        mock_process_2.stderr = None
        mock_process_2.wait = AsyncMock(return_value=0)
        mock_process_2.returncode = 0

        with patch(
            "claude_bridge.codex_runner.asyncio.create_subprocess_exec",
            return_value=mock_process_2,
        ):
            async for _ in runner.run_turn(
                message="m2",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                pass

        assert runner.last_stderr == ""

    async def test_run_turn_passes_cwd_and_command_to_subprocess(
        self, runner: CodexRunner,
    ) -> None:
        """Subprocess is spawned with build_codex_command argv + project_path cwd."""
        mock_process = MagicMock()
        mock_process.stdout = MockStdout([])
        mock_process.stderr = None
        mock_process.wait = AsyncMock(return_value=0)
        mock_process.returncode = 0

        with patch(
            "claude_bridge.codex_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ) as create_mock:
            async for _ in runner.run_turn(
                message="hello",
                project_path="/tmp/myproj",
                session_id=None,
                mcp_config_path="",
            ):
                pass  # pragma: no cover

        # First positional args = argv tokens; first must be the binary name.
        called_args, called_kwargs = create_mock.call_args
        assert called_args[0] == "codex"
        assert called_args[1] == "exec"
        # cwd must point at the task's project_path.
        assert called_kwargs["cwd"] == "/tmp/myproj"

    async def test_cancel_terminates_running_process(self, runner: CodexRunner) -> None:
        """``cancel`` sends SIGTERM and awaits exit."""
        mock_process = MagicMock()
        mock_process.returncode = None
        mock_process.terminate = MagicMock()
        mock_process.wait = AsyncMock(return_value=-15)

        runner._process = mock_process  # noqa: SLF001 — testing internals
        await runner.cancel()
        mock_process.terminate.assert_called_once()

    async def test_cancel_noop_when_no_process(self, runner: CodexRunner) -> None:
        """``cancel`` is safe with no active subprocess (idempotent)."""
        await runner.cancel()  # Must not raise.
