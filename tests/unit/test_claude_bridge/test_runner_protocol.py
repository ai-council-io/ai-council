"""Tests for the Runner Protocol seam (T7.1, ADR-026).

Locks the structural contract: anything that satisfies the four async
methods (`run_turn`, `cancel`, `answer_permission`, `answer_question`)
must be acceptable as a `Runner`. Concrete vendor runners
(ClaudeCodeRunner / CodexRunner / GeminiRunner) are tested separately;
this file only validates the seam.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

import pytest
from claude_bridge.runner_protocol import Runner

if TYPE_CHECKING:
    from claude_bridge.protocol import ServerMessage


class _FakeConformingRunner:
    """Minimal class that satisfies the Runner protocol structurally."""

    def __init__(self) -> None:
        self.cancel_called = False
        self.permission_calls: list[tuple[str, str]] = []
        self.question_calls: list[tuple[str, str]] = []
        self.run_calls: list[dict[str, object]] = []

    async def run_turn(
        self,
        *,
        message: str,
        project_path: str,
        session_id: str | None,
        mcp_config_path: str,
        attachment_paths: list[tuple[str, str, str]] | None = None,
    ) -> AsyncIterator[ServerMessage]:
        self.run_calls.append(
            {
                "message": message,
                "project_path": project_path,
                "session_id": session_id,
                "mcp_config_path": mcp_config_path,
                "attachment_paths": attachment_paths,
            },
        )
        # Async-generator method must contain a yield to be a generator.
        if False:  # pragma: no cover - placeholder
            yield  # type: ignore[unreachable]

    async def interject(self, content: str) -> bool:

        """Runner-protocol member; these fakes drive no live turn."""

        return False


    async def cancel(self) -> None:
        self.cancel_called = True

    async def answer_permission(self, request_id: str, decision: str) -> None:
        self.permission_calls.append((request_id, decision))

    async def answer_question(self, question_id: str, answer: str) -> None:
        self.question_calls.append((question_id, answer))

    async def close(self) -> None:
        self.cancel_called = True


def _take_runner(runner: Runner) -> Runner:
    """Static-typing seam — anything passed here must be a Runner.

    Pyright/mypy will reject calls with non-conforming types at static-
    check time. At runtime, isinstance(runner, Runner) covers the same
    surface via @runtime_checkable.
    """
    return runner


class TestRunnerProtocolStructure:
    def test_fake_conforming_runner_passes_typing_seam(self) -> None:
        fake = _FakeConformingRunner()
        # Static type-check passes (pyright). isinstance check confirms
        # at runtime that all four methods are present.
        assert isinstance(fake, Runner)
        # Round-trip — preserves identity.
        assert _take_runner(fake) is fake

    def test_missing_method_fails_runtime_isinstance(self) -> None:
        class _Incomplete:
            async def run_turn(
                self,
                *,
                message: str,
                project_path: str,
                session_id: str | None,
                mcp_config_path: str,
                attachment_paths: list[tuple[str, str, str]] | None = None,
            ) -> AsyncIterator[ServerMessage]:
                if False:  # pragma: no cover - placeholder
                    yield  # type: ignore[unreachable]

            async def interject(self, content: str) -> bool:

                """Runner-protocol member; these fakes drive no live turn."""

                return False


            async def cancel(self) -> None:
                pass

            # Deliberately NO answer_permission / answer_question.

        incomplete = _Incomplete()
        assert not isinstance(incomplete, Runner)


class TestRunnerProtocolMethods:
    @pytest.mark.asyncio
    async def test_cancel_is_awaitable(self) -> None:
        fake = _FakeConformingRunner()
        await fake.cancel()
        assert fake.cancel_called is True

    @pytest.mark.asyncio
    async def test_answer_permission_records_request_id_and_decision(
        self,
    ) -> None:
        fake = _FakeConformingRunner()
        await fake.answer_permission("req-1", "allow")
        await fake.answer_permission("req-2", "deny")
        assert fake.permission_calls == [("req-1", "allow"), ("req-2", "deny")]

    @pytest.mark.asyncio
    async def test_answer_question_accepts_empty_answer(self) -> None:
        # Empty answer is valid per T6.7 wire contract — must not raise.
        fake = _FakeConformingRunner()
        await fake.answer_question("q-1", "")
        await fake.answer_question("q-2", "real reply")
        assert fake.question_calls == [("q-1", ""), ("q-2", "real reply")]

    @pytest.mark.asyncio
    async def test_run_turn_is_async_generator(self) -> None:
        fake = _FakeConformingRunner()
        # Iterate — exhausts immediately on the placeholder generator.
        results: list[ServerMessage] = []
        async for msg in fake.run_turn(
            message="hi",
            project_path="/tmp/proj",
            session_id=None,
            mcp_config_path="/tmp/mcp.json",
        ):
            results.append(msg)
        assert results == []
        assert fake.run_calls == [
            {
                "message": "hi",
                "project_path": "/tmp/proj",
                "session_id": None,
                "mcp_config_path": "/tmp/mcp.json",
                "attachment_paths": None,
            },
        ]

    @pytest.mark.asyncio
    async def test_run_turn_propagates_attachment_paths(self) -> None:
        fake = _FakeConformingRunner()
        attachments = [("/tmp/a.png", "image/png", "a.png")]
        async for _ in fake.run_turn(
            message="describe",
            project_path="/tmp/proj",
            session_id="sess-9",
            mcp_config_path="/tmp/mcp.json",
            attachment_paths=attachments,
        ):
            pass
        assert fake.run_calls[0]["attachment_paths"] == attachments
        assert fake.run_calls[0]["session_id"] == "sess-9"
