"""A correction is not started in less time than the attempt it repeats.

`run_agent`'s `timeout_seconds` is the budget for the WHOLE call, corrections included, and each
attempt gets what is LEFT. So the decision "is there time for a correction" is the one place where
a doomed second attempt gets started — and `MIN_CORRECTION_SECONDS` alone cannot make it, because
15 seconds is a sensible floor for a 1 200 s agent budget and nonsense for a call whose first
attempt took 221.

## The run that bought this test (host worker log, 2026-10-21, live stand)

    10:49:48  agent_runner: claude took 221.0 s over 3 turn(s), cost $0.5806 — for short: 4 tasks
    10:49:48  Retrying with the model's own error: ... its grounds are not in their sources ...
    10:50:04  agent_runner: claude timed out after 16s — for short: 4 tasks
    10:50:04  Self-correction attempt 2 failed: agent run timed out

The short tier of a knowledge review (KR-8) carries a 240 s budget. The first attempt spent 221 of
it, 19 remained, 19 is above the 15 s floor — so a correction was started with 16 seconds to redo
work that had just taken 221, and it could not end any other way. The cost is exactly what the
constant's own comment forbids: "An attempt that gets killed halfway is worse than a named skip:
it costs the time AND reports nothing." It also cost the four tasks their cheap tier: with no
accepted verdict they were handed to the agent, which is the expense KR-8 exists to avoid.

## What is pinned here

The attempt that just ran is the measurement of what the next one needs, so the budget left must
be at least that — with `MIN_CORRECTION_SECONDS` kept as the floor for an attempt that was quick.
The test drives the REAL `run_agent` and reads what it hands `_spawn_agent`; the clock is scripted
through `agent_runner._now`, which exists for exactly this ("Indirected so tests can drive the
budget arithmetic without sleeping") and had no test before this one.

The stand-in is the spawn, and it answers with the producer's own `AgentOutcome` — the double
decides nothing about time: `_now` does.
"""

from __future__ import annotations

from typing import Any

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.agent_runner import REGENERATE, AgentOutcome, run_agent

#: What the model "replies" every time. It never satisfies `_never_usable`, so every run of this
#: test wants a correction and the budget arithmetic is the only thing that decides.
_REPLY = '{"findings": []}'


class _Clock:
    """A monotonic clock the test moves by hand, in the shape `agent_runner._now` is called in."""

    def __init__(self) -> None:
        self.at = 1_000.0

    def __call__(self) -> float:
        return self.at


class _Spawns:
    """Records the timeout each attempt was handed, and charges the clock for the attempt."""

    def __init__(self, clock: _Clock, cost_seconds: float) -> None:
        self._clock = clock
        self._cost = cost_seconds
        self.timeouts: list[int] = []

    async def __call__(self, **kwargs: Any) -> AgentOutcome:
        self.timeouts.append(int(kwargs["timeout_seconds"]))
        self._clock.at += self._cost
        return AgentOutcome(ok=True, stdout=_REPLY)


def _never_usable(_text: str) -> tuple[Any, str | None]:
    """Every answer is unusable, so a correction is always wanted."""
    return None, "the answer is not usable"


async def _run(
    monkeypatch: pytest.MonkeyPatch, *, budget: int, attempt_cost: float,
) -> tuple[Any, _Spawns]:
    clock = _Clock()
    spawns = _Spawns(clock, attempt_cost)
    monkeypatch.setattr(agent_runner, "_now", clock)
    monkeypatch.setattr(agent_runner, "_spawn_agent", spawns)
    result = await run_agent(
        claude_binary="claude",
        model="m",
        cwd="/tmp",  # noqa: S108 — never opened: the spawn is the stand-in
        prompt="p",
        timeout_seconds=budget,
        validate=_never_usable,
        correct=REGENERATE,
        json_schema="{}",
        label="short: 4 tasks",
    )
    return result, spawns


@pytest.mark.asyncio
async def test_a_correction_is_declined_when_less_time_is_left_than_the_attempt_took(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The live case: 221 s of a 240 s budget spent, so the 19 s left cannot repeat it."""
    result, spawns = await _run(monkeypatch, budget=240, attempt_cost=221.0)

    assert len(spawns.timeouts) == 1, (
        f"a second attempt was started with {spawns.timeouts[1:]}s to redo work that had just "
        "taken 221s; it can only be killed halfway, and it costs the time and the cheap tier"
    )
    assert result.skipped, "the skip is not named, so the record cannot say why no correction ran"
    assert "221" in result.skipped, (
        f"the reason does not name what the attempt took, so a reader cannot tell a budget that "
        f"is too small from a model that was slow once: {result.skipped!r}"
    )


@pytest.mark.asyncio
async def test_a_correction_runs_when_the_budget_holds_another_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control. A quick attempt leaves room, and the correction is handed what is left."""
    result, spawns = await _run(monkeypatch, budget=240, attempt_cost=20.0)

    assert len(spawns.timeouts) == 2, (
        "no correction was attempted although 220s of the 240s budget remained for an attempt "
        "that took 20s — the rule declines too much"
    )
    assert spawns.timeouts[1] >= 20, (
        f"the correction was handed {spawns.timeouts[1]}s, less than the {20}s the attempt it "
        "repeats took"
    )
    assert not result.skipped, f"a correction ran, so nothing was skipped: {result.skipped!r}"


@pytest.mark.asyncio
async def test_the_floor_still_holds_for_an_attempt_that_cost_almost_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An instant attempt must not license a correction with two seconds left.

    Without the floor the rule would read "left >= 0" for a fast failure — a refusal the CLI
    returns in a moment is exactly the case where a correction is worth trying, and exactly the
    case where "as long as the last attempt" is no protection at all.
    """
    result, spawns = await _run(
        monkeypatch, budget=agent_runner.MIN_CORRECTION_SECONDS - 5, attempt_cost=0.5,
    )

    assert len(spawns.timeouts) == 1, "the floor no longer binds a budget below it"
    assert result.skipped, "the skip below the floor is not named"
