"""An agent that is briefly absent has not ended the user's work.

The same mistake as the gateway's false ``AGENT_DISCONNECTED``, one layer out.
There the fix was "a stream ending is not the agent leaving"; here it is "the
agent being unreachable for a moment is not the turn failing".

Observed 2026-08-05, task ddc545bb, twice — once during an investigation restart
and once during a deploy:

    The workspace agent could not be reached, so this turn never started:
    no agent connected for vm_id=6009e311-37a0-49d6-af3f-30d6e7ea9c06

The user's message was popped off the queue, the dispatch failed, a terminal
error row was written, and the message was never run. Two defects behind one
symptom:

1. **The retry window did not cover the event.** ``maximum_attempts=2`` with a
   2-second first interval, against an agent restart that takes 15-60 s. The
   dispatch activity's own docstring says ``FAILED_PRECONDITION`` means "the op
   never started, so a retry is safe" — the retry was permitted, there was just
   no time in which to make it. The low cap exists for a DIFFERENT cause: a
   dispatch TIMEOUT must never be re-dispatched under the same request_id (that
   is a duplicate turn, two workers in one stand). That case is already handled
   where it belongs — ``non_retryable=True`` on the timeout — so the cap was
   punishing the safe case to protect against one already covered.

2. **The failure told the reader nothing they could act on.** ``no agent
   connected for vm_id=6009e311-…`` is a fact about our internals. The reader of
   a chat page does not know what a vm_id is, whether it is their fault, or what
   to press next.
"""
from __future__ import annotations

import inspect
from datetime import timedelta

import pytest
from orchestrator_service.workflows import task_lifecycle as tl


class TestTheRetryWindowCoversAnAgentRestart:
    """A restart is the ordinary case — deploys, upgrades, a crash and respawn.
    The window has to outlast it, or every deploy fails whatever was queued."""

    def test_the_turn_dispatch_has_its_own_policy(self) -> None:
        """Signals (cancel, answer, interject) must keep the FAST policy: a
        cancel delivered 90 s late is not a cancel. Only the turn dispatch waits
        for the agent to come back."""
        assert hasattr(tl, "_TURN_DISPATCH_RETRY")
        assert tl._TURN_DISPATCH_RETRY is not tl._PROMPT_DISPATCH_RETRY  # noqa: SLF001

    def test_it_outlasts_a_restart(self) -> None:
        policy = tl._TURN_DISPATCH_RETRY  # noqa: SLF001

        assert policy.maximum_attempts is not None
        window = _worst_case_window(policy)
        assert window >= timedelta(seconds=90), (
            f"the retry window is {window}; an agent restart takes 15-60 s, so "
            f"the dispatch gives up while the agent is still coming back"
        )

    def test_it_does_not_wait_forever(self) -> None:
        """A genuinely dead agent must still produce a terminal row — the user
        gets an answer either way, and a turn that hangs is the failure mode
        every other fix this week was about."""
        policy = tl._TURN_DISPATCH_RETRY  # noqa: SLF001

        assert policy.maximum_attempts not in (0, None), (
            "unbounded retries leave the turn pending with no terminal row"
        )
        assert _worst_case_window(policy) <= timedelta(minutes=10)

    def test_the_signal_policy_stays_quick(self) -> None:
        assert _worst_case_window(tl._PROMPT_DISPATCH_RETRY) <= timedelta(  # noqa: SLF001
            seconds=60,
        )


def _worst_case_window(policy: object) -> timedelta:
    """Total time the policy can spend before giving up."""
    attempts = getattr(policy, "maximum_attempts", 0) or 0
    initial = getattr(policy, "initial_interval", timedelta(0)) or timedelta(0)
    maximum = getattr(policy, "maximum_interval", initial) or initial
    coefficient = getattr(policy, "backoff_coefficient", 2.0) or 2.0
    total, interval = timedelta(0), initial
    for _ in range(max(0, attempts - 1)):
        total += interval
        interval = min(maximum, interval * coefficient)
    return total


class TestTheTimeoutStaysNonRetryable:
    """The reason the cap was low. Re-dispatching a timed-out turn under the
    same request_id starts a SECOND worker in the same stand — the collision
    this week's work was spent removing. Widening the window must not reopen it.
    """

    def test_a_dispatch_timeout_is_marked_non_retryable(self) -> None:
        from orchestrator_service.activities import dispatch_agent  # noqa: PLC0415

        src = inspect.getsource(dispatch_agent.dispatch_to_agent)

        assert "non_retryable=True" in src
        assert "DISPATCH_TIMEOUT_ERROR_TYPE" in src


class TestTheFailureTellsTheReaderWhatToDo:
    """`Carry the cause into the user-visible failure record` requires a
    `Next step:` that names WHO fixes it — a vm_id does not."""

    @pytest.mark.parametrize(
        "reason",
        [
            "no agent connected for vm_id=6009e311-37a0-49d6-af3f-30d6e7ea9c06",
            "activity Heartbeat timeout",
        ],
    )
    def test_it_names_a_next_step(self, reason: str) -> None:
        message = tl.turn_dispatch_failure_message(reason)

        assert "Next step:" in message
        assert reason in message, "the literal cause must survive for support"

    def test_it_says_the_work_was_not_started_not_lost(self) -> None:
        """The distinction the reader needs: nothing ran, so resending is safe —
        it will not duplicate work already done."""
        message = tl.turn_dispatch_failure_message("no agent connected").lower()

        assert "never started" in message
        # Asserted on intent, not phrasing: the reader must be told to send it
        # again AND that doing so is safe. Without the second half a careful
        # person hesitates, unsure whether half a turn already ran.
        assert "again" in message
        assert "safe" in message

    def test_it_does_not_blame_the_reader_for_our_outage(self) -> None:
        """An agent unreachable because OUR service was down is not something
        the user resolves by reconnecting anything."""
        message = tl.turn_dispatch_failure_message("no agent connected")

        assert "vm" in message.lower(), "say which thing is offline"


class TestTheLostTerminalIsHonest:
    """Incident 50952b78: turns that had worked for an hour were terminalized
    with "nothing ran … safe to re-send". A lost dispatch CANNOT know that —
    its message must say so and name the check that resolves it."""

    def test_it_names_the_uncertainty(self) -> None:
        message = tl.turn_dispatch_lost_message("connection reset")

        assert "cannot tell whether it ran" in message

    def test_it_points_at_the_diff_before_resending(self) -> None:
        message = tl.turn_dispatch_lost_message("connection reset")

        assert "diff" in message
        assert "again" in message

    def test_the_literal_cause_survives(self) -> None:
        message = tl.turn_dispatch_lost_message(
            "contact lost during dispatch: connection reset",
        )

        assert "connection reset" in message

    def test_it_does_not_claim_the_turn_never_started(self) -> None:
        """"nothing ran and nothing was changed" is the incident's
        UNCONDITIONAL lie; the lost message may only use the phrase inside
        its diff conditional."""
        message = tl.turn_dispatch_lost_message("connection reset")

        assert "never started" not in message
        assert "nothing ran and nothing was changed" not in message


class TestTerminalClassificationFollowsTheProof:
    """``dispatch_failed`` ("nothing ran") is reserved for the provable case;
    every other failure shape is ``dispatch_lost``."""

    def _wrapped(self, cause: BaseException) -> BaseException:
        wrapper = Exception("Activity task failed")
        wrapper.__cause__ = cause
        return wrapper

    def test_never_started_maps_to_dispatch_failed(self) -> None:
        from temporalio.exceptions import ApplicationError

        exc = self._wrapped(
            ApplicationError(
                "refused before start: no agent connected",
                type="AgentDispatchNeverStarted",
            ),
        )
        code, message = tl.turn_failure_terminal(exc)

        assert code == "dispatch_failed"
        assert "never started" in message
        assert "no agent connected" in message

    def test_lost_maps_to_dispatch_lost(self) -> None:
        from temporalio.exceptions import ApplicationError

        exc = self._wrapped(
            ApplicationError(
                "contact lost: connection reset",
                type="AgentDispatchLost",
            ),
        )
        code, message = tl.turn_failure_terminal(exc)

        assert code == "dispatch_lost"
        assert "cannot tell whether it ran" in message

    def test_untyped_failures_are_lost_not_failed(self) -> None:
        """Anything without the never-started proof (an untyped activity
        failure, a heartbeat timeout) must not inherit the "safe to re-send"
        claim."""
        exc = self._wrapped(RuntimeError("heartbeat timeout of 30 seconds"))
        code, message = tl.turn_failure_terminal(exc)

        assert code == "dispatch_lost"
        assert "never started" not in message
