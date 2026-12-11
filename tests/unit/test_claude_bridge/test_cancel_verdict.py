"""Stop must report what it ACHIEVED, never merely that it was asked.

The defect these pin: ``cancel()`` wrote an ``interrupt`` control frame to the
CLI's stdin, swallowed any failure with ``contextlib.suppress``, and returned
``None``. The UI read that silence as success and reset its streaming state at
once. But the control protocol is stream-json over stdin/stdout, and **a CLI
executing a tool is not reading its stdin** — measured, and recorded in the
knowledge entry "Idle watchdog stands down while a tool runs", which rejected a
liveness probe for exactly this reason. So the one moment a user reaches for
Stop -- a long tool call -- is exactly the moment the request lands in a pipe
nobody reads, while the screen says "stopped".

Every test here runs against a session that IGNORES the interrupt, which is the
state the old code reported as success. That is the input on which the broken
version answers wrongly; a check that only exercised an obedient CLI would pass
against both versions and prove nothing.
"""

from __future__ import annotations

import asyncio
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.runner_protocol import CancelOutcome


@pytest.fixture
def settings() -> BridgeSettings:
    return BridgeSettings(jwt_secret="test-secret")  # type: ignore[call-arg]


@pytest.fixture
def runner(settings: BridgeSettings) -> ClaudeCodeRunner:
    return ClaudeCodeRunner(settings)


def _live_cp(runner: ClaudeCodeRunner, *, interrupt: AsyncMock | None = None) -> MagicMock:
    """Wire the runner up as if a control-protocol turn were in flight."""
    session = MagicMock()
    session.interrupt = interrupt or AsyncMock()
    process = MagicMock()
    process.returncode = None
    # reap() drains the pipes on its way out; a MagicMock here would be awaited.
    process.communicate = AsyncMock(return_value=(b"", b""))
    runner._cp_session = session  # noqa: SLF001
    runner._cp_process = process  # noqa: SLF001
    runner._cp_turn_active = True  # noqa: SLF001
    return session


class TestNothingToStop:
    async def test_fresh_runner_reports_nothing_to_stop(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """No process, no session — a truthful "there was nothing running".

        Distinct from STOPPED on purpose: the UI may clear its spinner on both,
        but only one of them means a turn was actually ended.
        """
        assert await runner.cancel() is CancelOutcome.NOTHING_TO_STOP

    async def test_control_protocol_between_turns_reports_nothing_to_stop(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """A persistent session with no turn in flight has nothing to interrupt."""
        _live_cp(runner)
        runner._cp_turn_active = False  # noqa: SLF001

        assert await runner.cancel() is CancelOutcome.NOTHING_TO_STOP


class TestControlProtocolVerdict:
    async def test_interrupt_that_is_never_acted_on_is_unconfirmed(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """THE regression bar.

        The turn stays active for the whole confirmation window — the CLI is
        busy in a tool and never read the frame. The old code returned None here
        and the UI printed "stopped". Anything but UNCONFIRMED is the defect
        coming back.
        """
        _live_cp(runner)

        outcome = await runner.cancel(confirm_within=0.05)

        assert outcome is CancelOutcome.UNCONFIRMED

    async def test_interrupt_the_turn_obeys_is_stopped(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """The healthy path: the turn ends inside the window, so we can prove it."""
        _live_cp(runner)

        async def _end_turn_shortly() -> None:
            await asyncio.sleep(0.01)
            runner._cp_turn_active = False  # noqa: SLF001

        task = asyncio.create_task(_end_turn_shortly())
        try:
            outcome = await runner.cancel(confirm_within=2.0)
        finally:
            await task

        assert outcome is CancelOutcome.STOPPED

    async def test_a_failed_interrupt_write_is_never_reported_as_stopped(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """``contextlib.suppress`` around the write turned a failure into silence.

        A write that raised means the frame never left the process, so the turn
        certainly was not stopped by it.
        """
        _live_cp(runner, interrupt=AsyncMock(side_effect=BrokenPipeError("gone")))

        outcome = await runner.cancel(confirm_within=0.05)

        assert outcome is not CancelOutcome.STOPPED

    async def test_verdict_without_a_window_still_reports_the_ask(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """Default (no window) keeps every existing caller's behaviour.

        ``cancel()`` is called from cleanup paths and from the workspace, which
        want neither a bounded wait nor an escalation. They still get a verdict,
        and it is honestly UNCONFIRMED rather than a cheerful STOPPED.
        """
        session = _live_cp(runner)

        outcome = await runner.cancel()

        session.interrupt.assert_awaited_once()
        assert outcome is CancelOutcome.UNCONFIRMED


class TestEscalation:
    async def test_an_ignored_interrupt_escalates_to_terminating_the_process(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """A stop the user asked for must not end at a polite request."""
        _live_cp(runner)
        # The stand-in is a MagicMock; the attribute is a read-only property on
        # the real Process, so the cast is about the double, not the subject.
        proc = cast("MagicMock", runner._cp_process)  # noqa: SLF001

        async def _die() -> int:
            proc.returncode = -15
            runner._cp_turn_active = False  # noqa: SLF001
            return -15

        proc.wait = AsyncMock(side_effect=_die)
        proc.terminate = MagicMock()

        outcome = await runner.cancel(confirm_within=0.05, escalate=True)

        proc.terminate.assert_called_once()
        assert outcome is CancelOutcome.STOPPED

    async def test_escalation_that_cannot_prove_death_stays_unconfirmed(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        """If even the signal cannot be shown to have worked, say so."""
        _live_cp(runner)
        # The stand-in is a MagicMock; the attribute is a read-only property on
        # the real Process, so the cast is about the double, not the subject.
        proc = cast("MagicMock", runner._cp_process)  # noqa: SLF001
        proc.terminate = MagicMock()
        proc.kill = MagicMock()
        proc.wait = AsyncMock(side_effect=TimeoutError)

        outcome = await runner.cancel(confirm_within=0.05, escalate=True)

        assert outcome is CancelOutcome.UNCONFIRMED


class TestLegacyProcessPath:
    async def test_terminating_a_legacy_process_is_stopped(
        self, runner: ClaudeCodeRunner,
    ) -> None:
        proc = MagicMock()
        proc.returncode = None
        proc.terminate = MagicMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))

        async def _die() -> int:
            proc.returncode = -15
            return -15

        proc.wait = AsyncMock(side_effect=_die)
        runner._process = proc  # noqa: SLF001

        outcome = await runner.cancel()

        proc.terminate.assert_called_once()
        assert outcome is CancelOutcome.STOPPED


class TestOutcomeIsATypeNotABoolean:
    def test_only_proven_outcomes_license_saying_the_turn_is_over(self) -> None:
        """Guards the split the delivery-verdict convention requires.

        "Proven that it is over" and "we could not tell" must stay separable, so
        the UI cannot render the second as the first. An edit that collapses
        these to a bool has to delete this test, which is the point.
        """
        proven = {o for o in CancelOutcome if o.proves_the_turn_is_over}

        assert proven == {CancelOutcome.STOPPED, CancelOutcome.NOTHING_TO_STOP}
        assert not CancelOutcome.UNCONFIRMED.proves_the_turn_is_over
