"""A supervised turn ends once — when supervision is done, not before.

The completion oracle is the persisted terminal row (ADR-043 I3): the UI derives
"this turn is over" from it, and so does the human deciding whether to type. A
supervised turn is *worker → mentor review → possibly steer → worker again*, and
the runner emits a ``turn_complete`` at the end of EVERY one of those runner
invocations. Forwarding the first one told everybody the turn was over while the
mentor was still reading and the worker was about to be re-driven.

Observed live on 2026-08-05, task ddc545bb:

    12:53:28  system | turn_complete          ← UI: "done"
    12:56:32  mentor | mentor_note            ← three real defects found
    12:56:44  assistant | "All three are real. Let me confirm each and fix."
    12:57:00+ the worker edits files for several more minutes

The old code documented this as a deliberate trade-off — "the mentor can only
judge a turn that has ENDED, so the terminal frame necessarily precedes the
steer... withholding it risks never releasing it if the mentor hangs". The first
half is true of the RUNNER turn and says nothing about the Council turn. The
second half is a real risk, and it is already covered: the gateway's
``TurnSupervisor`` watchdog owns the turn's budget on a clock nothing here can
stop, and writes a terminal itself when it expires. So the turn can safely stay
open until supervision closes it.

The cost figures come out right as a side effect. The old first terminal carried
only the FIRST runner turn's cost; the handler then accumulated across steer
rounds into state that nothing terminal ever read again.
"""
from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.agent.v1 import PromptEvent
from council_agent.turn import events
from council_agent.turn.events import _serialize_event, _TurnState  # noqa: PLC2701


def _spent(model: str = "claude-sonnet-5-5", **counts: int) -> dict[str, Any]:
    """A leg's tokens as the bridge reports them (`claude_bridge.token_extractors`)."""
    return {"reported": True, "models": [{"model": model, **counts}]}


def _turn_complete(session: str = "s1", **counts: int) -> dict[str, Any]:
    return {
        "type": "turn_complete",
        "session_id": session,
        "duration_ms": 1000,
        "usage": _spent("claude-sonnet-5-5", **counts) if counts else {"models": [], "reported": False},
    }


def _output(usage: Any) -> int:  # noqa: ANN401 — a betterproto TokenUsage
    return sum(m.output_tokens for m in usage.models)


def _emit(state: _TurnState, msg: dict[str, Any]) -> PromptEvent | None:
    """The runner speaks the bridge's loose dicts; the serializer's annotation
    names the shape it expects, not a runtime type."""
    return _serialize_event(
        msg,  # type: ignore[arg-type]
        request_id="req-1", state=state, now_unix_nanos=lambda: 1,
    )


class TestASupervisedTurnHoldsItsTerminal:
    def test_without_deferral_the_terminal_goes_straight_out(self) -> None:
        """The serializer's own contract, kept honest independently of what the
        handler chooses — ``defer_terminal`` is what decides, nothing else."""
        state = _TurnState(defer_terminal=False)

        evt = _emit(state, _turn_complete())

        assert evt is not None
        assert evt.turn_complete is not None
        assert state.terminal_emitted is True

    def test_the_runner_s_terminal_is_not_forwarded(self) -> None:
        """This is the row the UI reads as 'done'. While the mentor may still
        re-drive the worker, sending it is a lie."""
        state = _TurnState(defer_terminal=True)

        evt = _emit(state, _turn_complete())

        assert evt is None, "the runner's turn_complete reached the UI mid-turn"
        assert state.terminal_emitted is False

    def test_the_figures_are_still_captured(self) -> None:
        """Withholding the frame must not lose what it carried — the handler
        accumulates these across steer rounds and the final terminal reports
        the total."""
        state = _TurnState(defer_terminal=True)

        _emit(state, _turn_complete(session="s-final", output_tokens=7))

        assert _output(state.usage) == 7 and _output(state.unrecorded) == 7
        assert state.session_id == "s-final"
        assert state.duration_ms == 1000

    def test_the_handler_still_knows_the_runner_stopped(self) -> None:
        """The steer loop runs BECAUSE the runner turn ended. Deferring the
        outbound frame must not hide that from the code that drives it."""
        state = _TurnState(defer_terminal=True)

        _emit(state, _turn_complete())

        assert state.runner_terminal_seen is True

    def test_it_still_counts_as_real_work(self) -> None:
        """``produced_output`` gates the auth-retry guard: a turn that streamed
        a full result must never be retried as if it had 401'd on the first
        call, whether or not its terminal was forwarded."""
        state = _TurnState(defer_terminal=True)

        _emit(state, _turn_complete())

        assert state.produced_output is True


class TestAnErrorStillEndsTheTurnImmediately:
    """An error is not a pause for review — the steer loop is gated on
    ``last_error_code`` and will not re-drive, so holding it back would strand
    the turn for the whole budget."""

    def test_the_error_is_forwarded_even_when_deferring(self) -> None:
        state = _TurnState(defer_terminal=True)

        evt = _emit(state, {
            "type": "error", "message": "boom", "code": "claude_error",
        })

        assert evt is not None
        assert evt.error is not None
        assert state.error_emitted is True


class TestTheTurnCountsItsTokens:
    """A turn's tokens by model and kind, summed over its legs — and each token recorded once.

    The history sums the tokens of every event it records (a leg's turn_complete, an error, the deferred
    terminal). Until 2026-10-28 each recorded a dollar figure that was the CLI process's running total,
    and the budget summed those: a turn steered twice was counted three times over.
    """

    def test_a_leg_s_tokens_land_in_state_per_model(self) -> None:
        state = _TurnState()

        evt = _emit(state, _turn_complete(input_tokens=100, output_tokens=20, cache_read_tokens=7))

        assert evt is not None and evt.turn_complete is not None
        (model,) = evt.turn_complete.usage.models
        assert (model.model, model.input_tokens, model.output_tokens, model.cache_read_tokens) == (
            "claude-sonnet-5-5", 100, 20, 7)
        assert state.usage.reported is True and _output(state.usage) == 20

    def test_legs_accumulate_per_model_and_kind(self) -> None:
        state = _TurnState(defer_terminal=True)

        for _ in range(3):
            _emit(state, _turn_complete(input_tokens=100, output_tokens=20))
        _emit(state, {**_turn_complete(), "usage": _spent("claude-haiku-4-5", output_tokens=5)})

        by_model = {m.model: m for m in state.usage.models}
        assert by_model["claude-sonnet-5-5"].input_tokens == 300
        assert by_model["claude-sonnet-5-5"].output_tokens == 60
        assert by_model["claude-haiku-4-5"].output_tokens == 5

    def test_every_token_rides_exactly_one_recorded_event(self) -> None:
        """Deferred legs wait; an error carries its own leg and whatever waited; the terminal carries
        the rest. Summed over what was recorded, the turn is counted once."""
        state = _TurnState(defer_terminal=True)
        recorded = []

        assert _emit(state, _turn_complete(output_tokens=10)) is None, "a deferred leg emits nothing"
        err = _emit(state, {"type": "error", "message": "boom", "code": "claude_error",
                            "usage": _spent(output_tokens=1)})
        assert err is not None and err.error is not None
        recorded.append(err.error.usage)
        _emit(state, _turn_complete(output_tokens=100))
        recorded.append(events._take_unrecorded(state))  # noqa: SLF001 — the terminal's own share

        assert [_output(u) for u in recorded] == [11, 100]
        assert sum(_output(u) for u in recorded) == _output(state.usage) == 111
        assert _output(events._take_unrecorded(state)) == 0, "taken once, then empty"  # noqa: SLF001

    def test_a_runner_that_reports_no_tokens_is_unknown_not_zero(self) -> None:
        state = _TurnState()

        evt = _emit(state, _turn_complete())

        assert evt is not None and evt.turn_complete is not None
        assert evt.turn_complete.usage.reported is False and evt.turn_complete.usage.models == []
        assert state.usage.reported is False


class TestTheTurnIsNeverLeftOpen:
    """Deferral is a promise to terminalize LATER, so every exit from the
    supervised section has to keep it."""

    @pytest.mark.parametrize("error_emitted", [False, True])
    def test_the_fallback_condition_still_fires_after_deferral(
        self, *, error_emitted: bool,
    ) -> None:
        state = _TurnState(defer_terminal=True, error_emitted=error_emitted)
        _emit(state, _turn_complete())

        needs_terminal = not state.terminal_emitted and not state.error_emitted

        # A deferred turn_complete leaves the turn owing exactly one terminal;
        # an errored one already sent its own.
        assert needs_terminal is not error_emitted
