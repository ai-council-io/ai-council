"""Unit tests for ``council_agent.runner_factory`` (P6.5, T6.10.b)."""
from __future__ import annotations

from typing import Any

import pytest
from council_agent.runner_factory import (
    SUPPORTED_PROVIDERS,
    UnknownProviderError,
    build_runner_for_workspace,
)


class _FakeRunner:
    """Minimal Runner-protocol-conforming stub for factory tests."""

    def __init__(
        self,
        settings: Any,  # noqa: ANN401 — opaque to the factory test
        *,
        log: Any = None,  # noqa: ANN401
        model: str = "",
        dev_mode: bool = False,
        permission_router: Any = None,  # noqa: ANN401
        mentor_bypass_hook: bool = False,
        question_router: Any = None,  # noqa: ANN401
        permission_decider: Any = None,  # noqa: ANN401
        plan_reviewer: Any = None,  # noqa: ANN401
        exec_target: Any = None,  # noqa: ANN401
        child_environment: Any = None,  # noqa: ANN401
    ) -> None:
        self.settings = settings
        self.log = log
        self.model = model
        self.dev_mode = dev_mode
        self.permission_router = permission_router
        self.mentor_bypass_hook = mentor_bypass_hook
        self.question_router = question_router
        self.permission_decider = permission_decider
        self.plan_reviewer = plan_reviewer
        self.exec_target = exec_target
        self.child_environment = child_environment

    async def run_turn(  # noqa: PLR6301, ANN201 — protocol stub
        self, **kwargs: Any,  # noqa: ARG002, ANN401
    ):
        return
        yield  # type: ignore[unreachable]

    async def interject(self, content: str) -> bool:

        """Runner-protocol member; these fakes drive no live turn."""

        return False


    async def cancel(self) -> None:  # noqa: PLR6301
        return

    async def answer_permission(  # noqa: PLR6301
        self, request_id: str, decision: str,
    ) -> None:
        _ = request_id, decision

    async def answer_question(  # noqa: PLR6301
        self, question_id: str, answer: str,
    ) -> None:
        _ = question_id, answer

    async def close(self) -> None:  # noqa: PLR6301
        return


class _FakeSettings:
    """Stub :class:`BridgeSettings` — only the fields the factory mutates.

    No ``claude_model``: the Claude model is a turn input passed to the runner's
    constructor (ADR-207), not a setting the factory writes.
    """

    def __init__(self) -> None:
        self.codex_model = "codex-default"
        self.gemini_model = "gemini-default"


def _ctors() -> dict[str, Any]:
    return {
        "claude-code": _FakeRunner,
        "codex": _FakeRunner,
        "gemini": _FakeRunner,
    }


class TestSupportedProviders:
    def test_supported_providers_match_default_registry(self) -> None:
        from council_agent.runner_factory import DEFAULT_RUNNER_CTORS

        assert frozenset(DEFAULT_RUNNER_CTORS.keys()) == SUPPORTED_PROVIDERS

    def test_unknown_provider_raises(self) -> None:
        with pytest.raises(UnknownProviderError, match="anthropic-direct"):
            build_runner_for_workspace(
                provider="anthropic-direct",
                model="",
                settings=_FakeSettings(),  # type: ignore[arg-type]
                runner_ctors=_ctors(),
            )


class TestClaudeCodeProvider:
    def test_claude_code_gets_permission_router(self) -> None:
        runner, router = build_runner_for_workspace(
            provider="claude-code",
            model="",
            settings=_FakeSettings(),  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        # PermissionRouter is required for ClaudeCodeRunner in dev_mode.
        assert router is not None
        # Runner instance exposes the router via the constructor.
        assert isinstance(runner, _FakeRunner)
        assert runner.permission_router is router
        assert runner.dev_mode is True

    def test_claude_code_always_injects_router_and_deciders(self) -> None:
        # Control protocol is the sole path now — claude-code unconditionally
        # gets the question router + the static permission decider + the mentor's
        # plan reviewer (triage). The live mentor's steer is NOT wired here.
        runner, _router = build_runner_for_workspace(
            provider="claude-code", model="",
            settings=_FakeSettings(),  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        assert isinstance(runner, _FakeRunner)
        assert runner.question_router is not None
        assert runner.permission_decider is not None
        assert runner.plan_reviewer is not None

    def test_model_override_reaches_the_runner(self) -> None:
        runner, _router = build_runner_for_workspace(
            provider="claude-code",
            model="claude-sonnet-4-5",
            settings=_FakeSettings(),  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        assert isinstance(runner, _FakeRunner)
        assert runner.model == "claude-sonnet-4-5"

    def test_empty_model_leaves_the_runner_its_default(self) -> None:
        runner, _router = build_runner_for_workspace(
            provider="claude-code",
            model="",
            settings=_FakeSettings(),  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        assert isinstance(runner, _FakeRunner)
        # Empty means "no per-task choice": the runner falls back to its own
        # DEFAULT_CLAUDE_MODEL at turn time. The factory must not invent one here.
        assert runner.model == ""


class TestCodexAndGemini:
    def test_codex_gets_no_router(self) -> None:
        runner, router = build_runner_for_workspace(
            provider="codex",
            model="gpt-5",
            settings=_FakeSettings(),  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        # Codex has no in-stream approval channel — no router.
        assert router is None
        assert isinstance(runner, _FakeRunner)
        assert runner.permission_router is None
        assert runner.dev_mode is True

    def test_codex_model_override(self) -> None:
        settings = _FakeSettings()
        build_runner_for_workspace(
            provider="codex",
            model="gpt-5",
            settings=settings,  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        assert settings.codex_model == "gpt-5"

    def test_gemini_gets_no_router(self) -> None:
        runner, router = build_runner_for_workspace(
            provider="gemini",
            model="",
            settings=_FakeSettings(),  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        assert router is None
        assert isinstance(runner, _FakeRunner)
        assert runner.dev_mode is True

    def test_gemini_model_override(self) -> None:
        settings = _FakeSettings()
        build_runner_for_workspace(
            provider="gemini",
            model="gemini-2.5-pro",
            settings=settings,  # type: ignore[arg-type]
            runner_ctors=_ctors(),
        )
        assert settings.gemini_model == "gemini-2.5-pro"


class TestRuntimeProtocolCheck:
    def test_non_runner_constructor_raises_type_error(self) -> None:
        class NotARunner:
            def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401, ARG002
                pass

        with pytest.raises(TypeError, match="non-Runner"):
            build_runner_for_workspace(
                provider="codex",
                model="",
                settings=_FakeSettings(),  # type: ignore[arg-type]
                runner_ctors={
                    "codex": NotARunner,  # type: ignore[dict-item]
                },
            )
