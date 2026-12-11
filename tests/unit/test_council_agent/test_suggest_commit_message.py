"""Tests for the ``suggest_commit_message`` handler (T8.2.a, ADR-026).

The handler picks one of the three vendor runners — ClaudeCodeRunner /
CodexRunner / GeminiCLIRunner — based on the request's ``provider``
field, spawns it once with the supplied prompt against the task's
stand directory, and drains the resulting event stream into a single
commit-message string via ``extract_commit_message_from_events``.

Tests use a stub Runner (matches the runner Protocol surface) instead
of subprocess plumbing — the real runner subprocess paths are covered
in ``tests/unit/test_claude_bridge/test_{claude_code,codex,gemini}_runner.py``.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import SuggestCommitMessageRequest
from claude_bridge.protocol import (
    ServerMessage,
    SessionStartedResponse,
    TextDeltaResponse,
    TurnCompleteResponse,
)
from council_agent.handlers.suggest_commit_message import (
    SuggestCommitMessageOutcome,
    suggest_commit_message,
)

# ---------------------------------------------------------------------------
# Stub Runner — implements the Runner Protocol surface used by the handler.
# ---------------------------------------------------------------------------


class _StubRunner:
    """Records the run_turn arguments + emits a fixed event sequence."""

    last_instance: _StubRunner | None = None

    def __init__(
        self,
        settings: Any,
        *,
        log: Any | None = None,
        dev_mode: bool = False,
        oneshot: bool = False,
        model: str = "",
    ) -> None:
        self.settings = settings
        self.log = log
        self.dev_mode = dev_mode
        # ``oneshot`` was added to ClaudeCodeRunner so suggest-commit-
        # message can disable the analyst system prompt + tool whitelist
        # that were dragging multi-line drafts down to one-liners. The
        # handler passes it for provider == "claude-code"; the stub
        # records it so tests can assert on the contract.
        self.oneshot = oneshot
        self.model = model
        self.run_turn_args: dict[str, Any] | None = None
        self.events: list[ServerMessage] = [
            SessionStartedResponse(
                type="session_started", session_id="s1", model="stub"
            ),
            TextDeltaResponse(type="text_delta", text="feat(test): "),
            TextDeltaResponse(type="text_delta", text="stub message"),
            TurnCompleteResponse(
                type="turn_complete", session_id="s1",
                duration_ms=1, usage={"models": [], "reported": False},
            ),
        ]
        type(self).last_instance = self

    async def run_turn(
        self,
        *,
        message: str,
        project_path: str,
        session_id: str | None,
        mcp_config_path: str,
        attachment_paths: list[tuple[str, str, str]] | None = None,
    ) -> AsyncIterator[ServerMessage]:
        # Real Runner.run_turn is an async-generator function (``async def``
        # with ``yield`` inside) — calling it returns an AsyncIterator
        # immediately, NOT a coroutine. Earlier the stub returned a
        # coroutine that resolved to an iterator, which let the handler's
        # incorrect ``await runner.run_turn(...)`` pass tests while
        # blowing up in production. Mirroring the real shape here keeps
        # the test honest.
        self.run_turn_args = {
            "message": message,
            "project_path": project_path,
            "session_id": session_id,
            "mcp_config_path": mcp_config_path,
            "attachment_paths": attachment_paths,
        }
        for event in self.events:
            yield event

    async def interject(self, content: str) -> bool:

        """Runner-protocol member; these fakes drive no live turn."""

        return False


    async def cancel(self) -> None: ...
    async def answer_permission(self, request_id: str, decision: str) -> None: ...
    async def answer_question(self, question_id: str, answer: str) -> None: ...


def _patch_runner_factories(monkeypatch: pytest.MonkeyPatch, runner_cls: type) -> None:
    """Replace all three runner factories with the stub."""
    import council_agent.handlers.suggest_commit_message as mod

    monkeypatch.setitem(mod._RUNNER_FACTORIES, "claude-code", runner_cls)
    monkeypatch.setitem(mod._RUNNER_FACTORIES, "codex", runner_cls)
    monkeypatch.setitem(mod._RUNNER_FACTORIES, "gemini", runner_cls)


@pytest.fixture
def task_dir(tmp_path: Path) -> tuple[Path, Path]:
    """Build ``<tmp>/work/task-abc`` (work_dir, task_dir)."""
    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    return work_dir, task_dir


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="", prompt="p", provider="claude-code", model="sonnet"
            ),
            work_dir=tmp_path,
        )
        assert isinstance(out, SuggestCommitMessageOutcome)
        assert "task_id" in out.error

    async def test_disallowed_task_id_rejected(self, tmp_path: Path) -> None:
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="../etc", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=tmp_path,
        )
        assert "disallowed" in out.error.lower()

    async def test_missing_task_dir_rejected(self, tmp_path: Path) -> None:
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="ghost", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=tmp_path,
        )
        assert "does not exist" in out.error

    async def test_empty_prompt_rejected(self, task_dir: tuple[Path, Path]) -> None:
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="", provider="claude-code",
                model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert "prompt" in out.error

    async def test_unknown_provider_rejected(
        self, task_dir: tuple[Path, Path]
    ) -> None:
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="bogus",
                model="x",
            ),
            work_dir=work_dir,
        )
        assert "provider" in out.error.lower()
        assert "bogus" in out.error


# ---------------------------------------------------------------------------
# Provider selection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestProviderSelection:
    async def test_claude_code_uses_claude_code_runner(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import council_agent.handlers.suggest_commit_message as mod

        captured: dict[str, type] = {}

        class _Cls(_StubRunner):
            def __init__(
                self,
                settings: Any,
                *,
                log: Any | None = None,
                dev_mode: bool = False,
                oneshot: bool = False,
                model: str = "",
            ) -> None:
                captured["used"] = type(self)
                super().__init__(
                    settings, log=log, dev_mode=dev_mode, oneshot=oneshot,
                )

        monkeypatch.setitem(mod._RUNNER_FACTORIES, "claude-code", _Cls)

        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert captured["used"] is _Cls

    async def test_codex_uses_codex_runner(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import council_agent.handlers.suggest_commit_message as mod

        captured: dict[str, type] = {}

        class _Cls(_StubRunner):
            def __init__(
                self,
                settings: Any,
                *,
                log: Any | None = None,
                dev_mode: bool = False,
            ) -> None:
                captured["used"] = type(self)
                super().__init__(settings, log=log, dev_mode=dev_mode)

        monkeypatch.setitem(mod._RUNNER_FACTORIES, "codex", _Cls)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="codex", model="gpt-5"
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert captured["used"] is _Cls

    async def test_gemini_uses_gemini_runner(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import council_agent.handlers.suggest_commit_message as mod

        captured: dict[str, type] = {}

        class _Cls(_StubRunner):
            def __init__(
                self,
                settings: Any,
                *,
                log: Any | None = None,
                dev_mode: bool = False,
            ) -> None:
                captured["used"] = type(self)
                super().__init__(settings, log=log, dev_mode=dev_mode)

        monkeypatch.setitem(mod._RUNNER_FACTORIES, "gemini", _Cls)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="gemini",
                model="gemini-2.5-pro",
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert captured["used"] is _Cls


# ---------------------------------------------------------------------------
# Happy path / runner integration
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestRunTurnContract:
    async def test_passes_prompt_and_task_path_to_runner(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_runner_factories(monkeypatch, _StubRunner)
        work_dir, t_dir = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="please summarise the diff",
                provider="claude-code", model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert _StubRunner.last_instance is not None
        args = _StubRunner.last_instance.run_turn_args
        assert args is not None
        assert args["message"] == "please summarise the diff"
        # project_path must point at the resolved task dir, not the work dir.
        assert args["project_path"] == str(t_dir.resolve())
        # One-shot — no session resume.
        assert args["session_id"] is None
        # No attachments for commit-message generation.
        assert args["attachment_paths"] is None

    async def test_returns_extracted_commit_message(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_runner_factories(monkeypatch, _StubRunner)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commit_message == "feat(test): stub message"

    async def test_claude_code_runner_is_built_in_oneshot_mode(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``suggest_commit_message`` MUST instantiate the Claude runner
        with ``oneshot=True`` so the analyst system prompt + tool
        whitelist are suppressed. Without this, the model treats
        commit-message generation as an exploration task and the
        extractor (which only consumes ``text_delta``) drops the
        body that goes out as ``tool_*`` events. Regression guard."""
        _patch_runner_factories(monkeypatch, _StubRunner)
        work_dir, _ = task_dir
        await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert _StubRunner.last_instance is not None
        assert _StubRunner.last_instance.oneshot is True
        assert _StubRunner.last_instance.dev_mode is False

    async def test_codex_and_gemini_are_not_built_in_oneshot_mode(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Today only the Claude runner accepts ``oneshot``; the others
        keep their existing behavior. This pins the contract so a future
        oneshot rollout to Codex/Gemini becomes an explicit code change
        rather than a silent runtime difference."""
        _patch_runner_factories(monkeypatch, _StubRunner)
        work_dir, _ = task_dir
        for provider in ("codex", "gemini"):
            await suggest_commit_message(
                SuggestCommitMessageRequest(
                    task_id="abc", prompt="p", provider=provider, model="m",
                ),
                work_dir=work_dir,
            )
            assert _StubRunner.last_instance is not None
            assert _StubRunner.last_instance.oneshot is False, (
                f"{provider} runner unexpectedly received oneshot=True"
            )

    async def test_model_override_threads_into_runner_settings(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A non-empty ``model`` flips the corresponding settings field
        for the chosen provider — proves the per-task model override
        actually reaches the runner."""
        _patch_runner_factories(monkeypatch, _StubRunner)
        work_dir, _ = task_dir
        await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="codex",
                model="gpt-4o",
            ),
            work_dir=work_dir,
        )
        assert _StubRunner.last_instance is not None
        # codex_model is the BridgeSettings field that ClaudeCodeRunner /
        # CodexRunner / GeminiCLIRunner respectively consume; here we
        # check the codex side received the override.
        assert _StubRunner.last_instance.settings.codex_model == "gpt-4o"

    async def test_empty_model_keeps_runner_default(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_runner_factories(monkeypatch, _StubRunner)
        work_dir, _ = task_dir
        await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code", model=""
            ),
            work_dir=work_dir,
        )
        assert _StubRunner.last_instance is not None
        # No per-task choice was made: the runner is handed an empty model and falls
        # back to its own DEFAULT_CLAUDE_MODEL at turn time (ADR-207). The handler
        # must not invent a model here.
        assert _StubRunner.last_instance.model == ""


# ---------------------------------------------------------------------------
# Error propagation
# ---------------------------------------------------------------------------


class _ErrorRunner(_StubRunner):
    """Stub that emits an `error` event mid-stream."""

    def __init__(
        self,
        settings: Any,
        *,
        log: Any | None = None,
        dev_mode: bool = False,
        oneshot: bool = False,
        model: str = "",
    ) -> None:
        super().__init__(
                settings, log=log, dev_mode=dev_mode, oneshot=oneshot, model=model,
            )
        from claude_bridge.protocol import ErrorResponse

        self.events = [
            TextDeltaResponse(type="text_delta", text="partial"),
            ErrorResponse(
                type="error", message="model unavailable", code="api_error"
            ),
        ]


class _SilentRunner(_StubRunner):
    """Stub whose stream ends without ever sending turn_complete."""

    def __init__(
        self,
        settings: Any,
        *,
        log: Any | None = None,
        dev_mode: bool = False,
        oneshot: bool = False,
        model: str = "",
    ) -> None:
        super().__init__(
                settings, log=log, dev_mode=dev_mode, oneshot=oneshot, model=model,
            )
        self.events = [TextDeltaResponse(type="text_delta", text="x")]


@pytest.mark.asyncio
class TestErrorPropagation:
    async def test_runner_error_event_surfaces_in_outcome_error(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_runner_factories(monkeypatch, _ErrorRunner)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert out.response.commit_message == ""
        assert "api_error" in out.error
        assert "model unavailable" in out.error

    async def test_stream_without_turn_complete_surfaces_error(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _patch_runner_factories(monkeypatch, _SilentRunner)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert out.response.commit_message == ""
        assert "without turn_complete" in out.error


# ---------------------------------------------------------------------------
# Budget enforcement
# ---------------------------------------------------------------------------


class _HangingRunner(_StubRunner):
    """Stub that streams nothing and never finishes — models the incident
    2026-08-07 runner stuck in an agentic tool loop: stdout is busy, the
    idle watchdog never fires, and without a wall-clock bound the handler
    would wait forever."""

    def __init__(
        self,
        settings: Any,
        *,
        log: Any | None = None,
        dev_mode: bool = False,
        oneshot: bool = False,
        model: str = "",
    ) -> None:
        super().__init__(
                settings, log=log, dev_mode=dev_mode, oneshot=oneshot, model=model,
            )
        self.cancelled = False

    async def run_turn(
        self,
        *,
        message: str,
        project_path: str,
        session_id: str | None,
        mcp_config_path: str,
        attachment_paths: list[tuple[str, str, str]] | None = None,
    ) -> AsyncIterator[ServerMessage]:
        import asyncio

        # Async-generator shape (yield present) mirrors the real runner;
        # the sleep makes the first yield unreachable in test time — the
        # extractor's ``async for`` blocks until wait_for cancels it.
        while True:
            await asyncio.sleep(3600)
            yield TextDeltaResponse(type="text_delta", text="never")

    async def cancel(self) -> None:
        self.cancelled = True


@pytest.mark.asyncio
class TestBudgetEnforcement:
    async def test_hanging_runner_is_stopped_by_the_request_budget(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The budget Council rides on the request MUST bound the runner:
        the handler returns an honest error instead of waiting for a
        subprocess that never finishes (and the gateway's DEADLINE race
        is won by the agent because of the grace margin)."""
        import council_agent.handlers.suggest_commit_message as mod

        monkeypatch.setattr(mod, "_GRACE_SECONDS", 0.9)
        _patch_runner_factories(monkeypatch, _HangingRunner)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet", timeout_seconds=1,
            ),
            work_dir=work_dir,
        )
        assert out.response.commit_message == ""
        assert "timed out" in out.error
        assert "1s" in out.error

    async def test_hanging_runner_is_cancelled_on_timeout(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Timeout must kill the runner subprocess — a cancelled draft is
        not allowed to keep burning vendor tokens on the VM."""
        import council_agent.handlers.suggest_commit_message as mod

        monkeypatch.setattr(mod, "_GRACE_SECONDS", 0.9)
        _patch_runner_factories(monkeypatch, _HangingRunner)
        work_dir, _ = task_dir
        await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet", timeout_seconds=1,
            ),
            work_dir=work_dir,
        )
        last = _HangingRunner.last_instance
        assert isinstance(last, _HangingRunner)
        assert last.cancelled is True

    async def test_zero_budget_falls_back_to_agent_default(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``timeout_seconds=0`` (old Council / unset field) → the
        agent-side default still bounds the run; it is never «no bound»."""
        import council_agent.handlers.suggest_commit_message as mod

        monkeypatch.setattr(mod, "_DEFAULT_TIMEOUT_SECONDS", 1)
        monkeypatch.setattr(mod, "_GRACE_SECONDS", 0.9)
        _patch_runner_factories(monkeypatch, _HangingRunner)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet",
            ),
            work_dir=work_dir,
        )
        assert "timed out" in out.error

    async def test_fast_runner_is_not_interrupted_by_the_budget(
        self, task_dir: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A draft that lands inside the budget is returned normally —
        the enforcement wrapper must not alter the happy path."""
        _patch_runner_factories(monkeypatch, _StubRunner)
        work_dir, _ = task_dir
        out = await suggest_commit_message(
            SuggestCommitMessageRequest(
                task_id="abc", prompt="p", provider="claude-code",
                model="sonnet", timeout_seconds=300,
            ),
            work_dir=work_dir,
        )
        assert out.error == ""
        assert out.response.commit_message == "feat(test): stub message"
