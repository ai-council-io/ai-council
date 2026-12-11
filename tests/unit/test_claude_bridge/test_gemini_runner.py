"""Tests for Gemini CLI runner — single-object JSON parsing + command builder.

T7.4 from `knowledge/note/22e46db9d2f748d8b6475262d79d8eba` (P7 multi-runner support, ADR-026).

This file covers T7.4.a (skeleton + ``build_gemini_command``) and
T7.4.b (``parse_gemini_output``). Subprocess plumbing (``run_turn``)
lands in T7.4.c.

**Format note** (vs Codex / Claude): Gemini CLI's `--output-format json`
emits a SINGLE end-of-run JSON object (not per-event stream). The
runner therefore awaits full subprocess completion before emitting a
synthesised event sequence. This matches the roadmap §7.4 wording
(«Top-level response + stats.models.*.tokens parsing»).
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from claude_bridge.config import BridgeSettings
from claude_bridge.gemini_runner import (
    GeminiCLIRunner,
    build_gemini_command,
    parse_gemini_output,
)
from claude_bridge.protocol import ServerMessage

# -------------------------------------------------------------------------
# Fixture payloads — mirror real `gemini --output-format json` output.
# Schema sourced from gemini-cli docs (geminicli.com/docs/cli/headless/,
# google-gemini.github.io/gemini-cli/docs/cli/headless.html) and the
# JSON-format PR (#8119).
# -------------------------------------------------------------------------


SUCCESS_OUTPUT = json.dumps({
    "response": "Hello! How can I help today?",
    "stats": {
        "models": {
            "gemini-2.5-pro": {
                "api": {"totalRequests": 1, "totalErrors": 0, "totalLatencyMs": 1234},
                "tokens": {
                    "prompt": 12,
                    "candidates": 8,
                    "total": 20,
                    "cached": 0,
                    "thoughts": 0,
                    "tool": 0,
                },
            },
        },
        "tools": {
            "totalCalls": 0,
            "totalSuccess": 0,
            "totalFail": 0,
            "totalDurationMs": 0,
        },
    },
    "error": None,
})


SUCCESS_OUTPUT_WITH_TOOLS = json.dumps({
    "response": "Done. Created the file.",
    "stats": {
        "models": {
            "gemini-2.5-pro": {
                "tokens": {"total": 250, "prompt": 100, "candidates": 50},
            },
        },
        "tools": {"totalCalls": 2, "totalSuccess": 2, "totalFail": 0},
        "files": {"totalLinesAdded": 5, "totalLinesRemoved": 0},
    },
    "error": None,
})


ERROR_OUTPUT = json.dumps({
    "response": "",
    "stats": {"models": {}},
    "error": {
        "code": "QUOTA_EXCEEDED",
        "message": "Rate limit exceeded; try again in 60 seconds.",
    },
})


ERROR_OUTPUT_STRING_ONLY = json.dumps({
    "response": "",
    "stats": {"models": {}},
    "error": "Plain string error",
})


# -------------------------------------------------------------------------
# Parser tests
# -------------------------------------------------------------------------


class TestParseGeminiOutput:
    """Pure parser: full stdout text → list[ServerMessage]."""

    def test_success_emits_session_text_turn_sequence(self) -> None:
        msgs = parse_gemini_output(SUCCESS_OUTPUT)
        assert msgs is not None
        types = [m["type"] for m in msgs]
        # Synthesised sequence — session_started first so the UI can wire
        # session bookkeeping, then the response as one text_delta, then
        # turn_complete to close out cleanly.
        assert types == ["session_started", "text_delta", "turn_complete"]

    def test_success_text_delta_carries_response(self) -> None:
        msgs = parse_gemini_output(SUCCESS_OUTPUT)
        assert msgs is not None
        text_msgs = [m for m in msgs if m["type"] == "text_delta"]
        assert len(text_msgs) == 1
        assert text_msgs[0]["text"] == "Hello! How can I help today?"

    def test_turn_complete_attaches_normalised_usage(self) -> None:
        # T9.2: SUCCESS_OUTPUT carries stats.models[*].tokens
        # {prompt:12, candidates:8, cached:0, thoughts:0}.
        msgs = parse_gemini_output(SUCCESS_OUTPUT)
        assert msgs is not None
        turn = next(m for m in msgs if m["type"] == "turn_complete")
        assert turn["usage"] == {"reported": True, "models": [{
            "model": "gemini-2.5-pro", "input_tokens": 12, "output_tokens": 8, "cache_read_tokens": 0,
            "cache_creation_tokens": 0, "cache_creation_five_minute_tokens": 0, "cache_creation_one_hour_tokens": 0,
            "thinking_tokens": 0}]}

    def test_success_session_started_picks_first_model_name(self) -> None:
        # Gemini's JSON output doesn't carry a session id; we surface
        # the model name as the only available identifier so the UI's
        # vendor-label has something to render.
        msgs = parse_gemini_output(SUCCESS_OUTPUT)
        assert msgs is not None
        sess = next(m for m in msgs if m["type"] == "session_started")
        assert sess["model"] == "gemini-2.5-pro"
        # No real session id available — empty string keeps the protocol
        # shape intact without misleading the UI into reusing a stale id.
        assert sess["session_id"] == ""

    def test_success_with_tools_still_emits_three_events(self) -> None:
        # tools.totalCalls > 0 doesn't change the event sequence — we
        # don't get per-call events from gemini's single-object output,
        # so we don't synthesise tool_start/tool_result either. The
        # diff panel (T6.5) shows the actual file changes.
        msgs = parse_gemini_output(SUCCESS_OUTPUT_WITH_TOOLS)
        assert msgs is not None
        assert len(msgs) == 3

    def test_success_turn_complete_carries_no_price(self) -> None:
        msgs = parse_gemini_output(SUCCESS_OUTPUT)
        assert msgs is not None
        turn = next(m for m in msgs if m["type"] == "turn_complete")
        assert "cost_usd" not in turn
        assert turn["session_id"] == ""

    def test_error_object_emits_session_then_error(self) -> None:
        msgs = parse_gemini_output(ERROR_OUTPUT)
        assert msgs is not None
        types = [m["type"] for m in msgs]
        # session_started first (so UI initialises) then error — no
        # text_delta and no turn_complete because the turn didn't
        # actually complete.
        assert types == ["session_started", "error"]
        err = msgs[1]
        assert err["type"] == "error"
        assert "Rate limit" in err["message"]
        assert err["code"] == "gemini_error"

    def test_error_string_value(self) -> None:
        # error can be either a structured object or a plain string.
        msgs = parse_gemini_output(ERROR_OUTPUT_STRING_ONLY)
        assert msgs is not None
        err = next(m for m in msgs if m["type"] == "error")
        assert "Plain string error" in err["message"]

    def test_invalid_json_returns_single_error(self) -> None:
        # Garbage stdout (e.g. CLI crashed before printing JSON) MUST
        # surface as one error event, never silently empty.
        msgs = parse_gemini_output("not even json {{{")
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "error"
        assert msgs[0]["code"] == "gemini_invalid_output"

    def test_empty_output_returns_single_error(self) -> None:
        msgs = parse_gemini_output("")
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "error"
        assert msgs[0]["code"] == "gemini_empty_output"

    def test_missing_response_field_uses_empty_string(self) -> None:
        # Defensive: a partial JSON missing `response` should still
        # produce a valid sequence (empty text_delta is harmless).
        raw = json.dumps({"stats": {}, "error": None})
        msgs = parse_gemini_output(raw)
        assert msgs is not None
        text_msg = next(m for m in msgs if m["type"] == "text_delta")
        assert text_msg["text"] == ""

    def test_missing_stats_models_keeps_empty_model_label(self) -> None:
        raw = json.dumps({"response": "ok", "stats": {}, "error": None})
        msgs = parse_gemini_output(raw)
        assert msgs is not None
        sess = next(m for m in msgs if m["type"] == "session_started")
        assert sess["model"] == ""

    def test_top_level_array_returns_error(self) -> None:
        # Gemini schema requires a top-level object; an array is a
        # protocol violation — surface as error, don't try to be clever.
        msgs = parse_gemini_output("[1, 2, 3]")
        assert msgs is not None
        assert len(msgs) == 1
        assert msgs[0]["type"] == "error"


# -------------------------------------------------------------------------
# Command-builder tests
# -------------------------------------------------------------------------


class TestBuildGeminiCommand:
    def test_basic_command(self) -> None:
        settings = BridgeSettings(gemini_binary="gemini", gemini_model="gemini-2.5-pro")
        cmd = build_gemini_command(
            settings=settings,
            message="hello",
            session_id=None,
            mcp_config_path="",
        )
        assert cmd[0] == "gemini"
        # Headless prompt lives in `--prompt` (or `-p`).
        assert "--prompt" in cmd or "-p" in cmd
        assert "hello" in cmd
        assert "--output-format" in cmd
        idx = cmd.index("--output-format")
        assert cmd[idx + 1] == "json"
        assert "--model" in cmd
        idx = cmd.index("--model")
        assert cmd[idx + 1] == "gemini-2.5-pro"

    def test_default_dev_mode_off_no_yolo(self) -> None:
        # Read-only chat: no --yolo, only safe approval mode.
        settings = BridgeSettings()
        cmd = build_gemini_command(
            settings=settings,
            message="hi",
            session_id=None,
            mcp_config_path="",
        )
        # `--yolo` is dev-mode-only — read-only chat must not enable it.
        assert "--yolo" not in cmd
        assert "-y" not in cmd

    def test_dev_mode_enables_yolo(self) -> None:
        # Workspace task: --yolo to skip every confirmation. Same
        # spirit as Codex `--ask-for-approval never` + workspace-write
        # sandbox: gemini-cli doesn't surface approvals via --output-format
        # json, so yolo + sandbox is the safety net.
        settings = BridgeSettings()
        cmd = build_gemini_command(
            settings=settings,
            message="edit",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        assert "--yolo" in cmd

    def test_settings_approval_mode_passthrough_when_dev_mode_off(self) -> None:
        # Operators can pin a tighter approval mode via env without
        # going through dev_mode. Default is "default" (interactive
        # approvals — safe for read-only chat which never edits).
        settings = BridgeSettings(gemini_approval_mode="default")
        cmd = build_gemini_command(
            settings=settings,
            message="hi",
            session_id=None,
            mcp_config_path="",
        )
        assert "--approval-mode" in cmd
        idx = cmd.index("--approval-mode")
        assert cmd[idx + 1] == "default"

    def test_dev_mode_skips_approval_mode_flag(self) -> None:
        # When --yolo is set, --approval-mode is moot — the gemini CLI
        # accepts both but having both is noise. We drop --approval-mode
        # in dev_mode for cleanliness.
        settings = BridgeSettings(gemini_approval_mode="default")
        cmd = build_gemini_command(
            settings=settings,
            message="edit",
            session_id=None,
            mcp_config_path="",
            dev_mode=True,
        )
        assert "--approval-mode" not in cmd

    def test_session_id_logged_but_not_passed(self) -> None:
        # Gemini CLI doesn't document a headless session-resume flag;
        # we accept session_id per the Runner protocol contract but
        # don't pass anything to the CLI. Logging happens inside
        # build_gemini_command (no flag added). Asserts that no resume
        # flag sneaks in.
        settings = BridgeSettings()
        cmd = build_gemini_command(
            settings=settings,
            message="follow up",
            session_id="some-id",
            mcp_config_path="",
        )
        assert "--resume" not in cmd
        # gemini's `--checkpoint` is for save-state — not the same as
        # session resume; we don't pass it either.
        assert "--checkpoint" not in cmd

    def test_attachments_appended_as_xml_tags(self) -> None:
        # Same XML-tag inlining as Claude/Codex builders so the model
        # gets a uniform attachment surface across vendors.
        settings = BridgeSettings()
        cmd = build_gemini_command(
            settings=settings,
            message="describe diagram",
            session_id=None,
            mcp_config_path="",
            attachment_paths=[
                ("/tmp/img.png", "image/png", "img.png"),
                ("/tmp/data.csv", "text/csv", "data.csv"),
            ],
        )
        # The --prompt argument carries the wrapped text.
        idx = cmd.index("--prompt") if "--prompt" in cmd else cmd.index("-p")
        prompt = cmd[idx + 1]
        assert "describe diagram" in prompt
        assert '<attached_image path="/tmp/img.png" />' in prompt
        assert '<attached_file path="/tmp/data.csv" name="data.csv" />' in prompt

    def test_no_attachments_leaves_prompt_unchanged(self) -> None:
        settings = BridgeSettings()
        cmd = build_gemini_command(
            settings=settings,
            message="hello",
            session_id=None,
            mcp_config_path="",
            attachment_paths=None,
        )
        idx = cmd.index("--prompt") if "--prompt" in cmd else cmd.index("-p")
        assert cmd[idx + 1] == "hello"


# -------------------------------------------------------------------------
# Runner conformance + skeleton tests
# -------------------------------------------------------------------------


class TestGeminiRunnerSkeleton:
    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    def test_default_dev_mode_is_false(self, settings: BridgeSettings) -> None:
        runner = GeminiCLIRunner(settings)
        assert runner.dev_mode is False

    def test_dev_mode_true_persists(self, settings: BridgeSettings) -> None:
        runner = GeminiCLIRunner(settings, dev_mode=True)
        assert runner.dev_mode is True

    def test_is_running_false_initially(self, settings: BridgeSettings) -> None:
        runner = GeminiCLIRunner(settings)
        assert runner.is_running is False

    def test_last_stderr_empty_initially(self, settings: BridgeSettings) -> None:
        runner = GeminiCLIRunner(settings)
        assert runner.last_stderr == ""

    def test_isinstance_runner_protocol(self, settings: BridgeSettings) -> None:
        from claude_bridge.runner_protocol import Runner

        runner = GeminiCLIRunner(settings)
        assert isinstance(runner, Runner)


class TestGeminiRunnerPermissionStubs:
    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    @pytest.mark.asyncio
    async def test_answer_permission_raises_documented_error(
        self, settings: BridgeSettings,
    ) -> None:
        runner = GeminiCLIRunner(settings)
        with pytest.raises(NotImplementedError, match="Gemini"):
            await runner.answer_permission("req-1", "allow")

    @pytest.mark.asyncio
    async def test_answer_question_raises_documented_error(
        self, settings: BridgeSettings,
    ) -> None:
        runner = GeminiCLIRunner(settings)
        with pytest.raises(NotImplementedError, match="Gemini"):
            await runner.answer_question("q-1", "answer text")

    @pytest.mark.asyncio
    async def test_cancel_noop_when_no_process(self, settings: BridgeSettings) -> None:
        runner = GeminiCLIRunner(settings)
        await runner.cancel()  # Must not raise.


class TestGeminiRunnerRunTurn:
    """T7.4.c — subprocess plumbing for ``gemini -p ... --output-format json``.

    Differs from claude/codex: gemini emits ONE end-of-run JSON object,
    so the runner awaits full subprocess completion (via
    ``proc.communicate()``), parses the captured stdout via
    :func:`parse_gemini_output`, and yields the resulting events
    in one batch.
    """

    @pytest.fixture
    def settings(self) -> BridgeSettings:
        return BridgeSettings()

    @pytest.fixture
    def runner(self, settings: BridgeSettings) -> GeminiCLIRunner:
        return GeminiCLIRunner(settings)

    async def test_run_turn_streams_synthesised_sequence(
        self, runner: GeminiCLIRunner,
    ) -> None:
        """Successful turn yields session_started → text_delta → turn_complete."""
        mock_process = MagicMock()
        mock_process.communicate = AsyncMock(return_value=(SUCCESS_OUTPUT.encode(), b""))
        mock_process.returncode = 0

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.gemini_runner.asyncio.create_subprocess_exec",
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
        assert types == ["session_started", "text_delta", "turn_complete"]
        text_msg = next(m for m in collected if m["type"] == "text_delta")
        assert "Hello" in text_msg["text"]

    async def test_run_turn_error_payload_yields_session_then_error(
        self, runner: GeminiCLIRunner,
    ) -> None:
        mock_process = MagicMock()
        mock_process.communicate = AsyncMock(return_value=(ERROR_OUTPUT.encode(), b""))
        mock_process.returncode = 0

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.gemini_runner.asyncio.create_subprocess_exec",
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
        assert types == ["session_started", "error"]

    async def test_run_turn_empty_stdout_yields_error_event(
        self, runner: GeminiCLIRunner,
    ) -> None:
        # CLI crashed before writing JSON — parser produces a single
        # error event; runner forwards it without inventing extra
        # session_started boilerplate.
        mock_process = MagicMock()
        mock_process.communicate = AsyncMock(return_value=(b"", b""))
        mock_process.returncode = 1

        collected: list[ServerMessage] = []
        with patch(
            "claude_bridge.gemini_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            async for msg in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                collected.append(msg)

        assert len(collected) == 1
        assert collected[0]["type"] == "error"

    async def test_run_turn_captures_stderr_into_last_stderr(
        self, runner: GeminiCLIRunner,
    ) -> None:
        mock_process = MagicMock()
        mock_process.communicate = AsyncMock(
            return_value=(SUCCESS_OUTPUT.encode(), b"some warning text\n"),
        )
        mock_process.returncode = 0

        with patch(
            "claude_bridge.gemini_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ):
            async for _ in runner.run_turn(
                message="hi",
                project_path="/tmp/proj",
                session_id=None,
                mcp_config_path="",
            ):
                pass  # pragma: no cover

        assert runner.last_stderr == "some warning text\n"

    async def test_last_stderr_reset_between_runs(
        self, runner: GeminiCLIRunner,
    ) -> None:
        # First run produces stderr.
        mock_process_1 = MagicMock()
        mock_process_1.communicate = AsyncMock(
            return_value=(SUCCESS_OUTPUT.encode(), b"first error"),
        )
        mock_process_1.returncode = 0

        with patch(
            "claude_bridge.gemini_runner.asyncio.create_subprocess_exec",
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

        # Second run: clean stderr — last_stderr must reset.
        mock_process_2 = MagicMock()
        mock_process_2.communicate = AsyncMock(
            return_value=(SUCCESS_OUTPUT.encode(), b""),
        )
        mock_process_2.returncode = 0

        with patch(
            "claude_bridge.gemini_runner.asyncio.create_subprocess_exec",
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
        self, runner: GeminiCLIRunner,
    ) -> None:
        mock_process = MagicMock()
        mock_process.communicate = AsyncMock(return_value=(SUCCESS_OUTPUT.encode(), b""))
        mock_process.returncode = 0

        with patch(
            "claude_bridge.gemini_runner.asyncio.create_subprocess_exec",
            return_value=mock_process,
        ) as create_mock:
            async for _ in runner.run_turn(
                message="hello",
                project_path="/tmp/myproj",
                session_id=None,
                mcp_config_path="",
            ):
                pass  # pragma: no cover

        called_args, called_kwargs = create_mock.call_args
        assert called_args[0] == "gemini"
        assert called_kwargs["cwd"] == "/tmp/myproj"

    async def test_cancel_terminates_running_process(
        self, runner: GeminiCLIRunner,
    ) -> None:
        mock_process = MagicMock()
        mock_process.returncode = None
        mock_process.terminate = MagicMock()
        mock_process.wait = AsyncMock(return_value=-15)

        runner._process = mock_process  # noqa: SLF001 — testing internals
        await runner.cancel()
        mock_process.terminate.assert_called_once()

    async def test_cancel_noop_when_no_process(
        self, runner: GeminiCLIRunner,
    ) -> None:
        await runner.cancel()  # Must not raise.
