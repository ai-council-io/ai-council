"""A redelivered RunPrompt must not put a second worker in the stand.

The dispatch is a Temporal activity with a 10-second heartbeat timeout awaiting a
turn that runs for minutes. A late heartbeat — busy gateway, agent reconnect, a
paused container — makes Temporal retry the activity, and the retry carries the
SAME ``request_id``. Nothing downstream noticed: the handler registered a runner
under that id (overwriting the live one) and started a second ``claude -p``.

Observed live 2026-08-05 on task ddc545bb:

    Pending Activities: 1
      Type       dispatch_to_agent
      Attempt    2
      LastFailure  {"message":"activity Heartbeat timeout", …}

and two workers in one stand directory, editing the same files. The turn's own
events then interleave two agents' work under one id.

Idempotency belongs on the agent because it is the only party that knows a turn
is already running — the dispatcher cannot tell a retry from a fresh turn, and
the gateway forwards whatever it is given.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import AgentMessage, RunPromptRequest
from council_agent.handlers.run_prompt import run_prompt
from council_agent.turn.context import RunPromptOutcome

TASK = "11111111-1111-1111-1111-111111111111"


class _Runner:
    """Records whether anything asked it to run a turn."""

    def __init__(self) -> None:
        self.turns = 0

    def run_turn(self, **kwargs: object) -> object:
        self.turns += 1

        async def _empty():  # noqa: ANN202
            return
            yield

        return _empty()

    async def interject(self, content: str) -> bool:
        return False

    async def cancel(self) -> None:
        return

    async def answer_permission(self, request_id: str, decision: str) -> None:
        return

    async def answer_question(self, request_id: str, answer: str) -> None:
        return


async def _run(
    request_id: str, registry: dict, tmp_path: Path, runner: _Runner,
) -> RunPromptOutcome:
    (tmp_path / f"task-{TASK}").mkdir(parents=True, exist_ok=True)
    sent: list[AgentMessage] = []

    async def _send(msg: AgentMessage) -> None:
        sent.append(msg)

    return await run_prompt(
        RunPromptRequest(
            task_id=TASK, message="do the thing", provider="claude-code",
        ),
        work_dir=tmp_path,
        send=_send,
        request_id=request_id,
        runner_registry=registry,
        runner_provider=lambda **_kw: runner,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
class TestARedeliveryIsRefused:
    async def test_no_second_worker_is_started(self, tmp_path: Path) -> None:
        live = _Runner()
        registry = {"turn-1": live}
        second = _Runner()

        await _run("turn-1", registry, tmp_path, second)

        assert second.turns == 0, "a redelivery started a second worker"

    async def test_it_reports_the_reason(self, tmp_path: Path) -> None:
        registry = {"turn-1": _Runner()}

        outcome = await _run("turn-1", registry, tmp_path, _Runner())

        assert "already in flight" in outcome.error

    async def test_the_running_turn_keeps_its_runner(
        self, tmp_path: Path,
    ) -> None:
        """The registry entry is what CancelTurn / AnswerQuestion / Interject
        resolve against. Overwriting it points every later signal at a worker
        nobody is reading."""
        live = _Runner()
        registry = {"turn-1": live}

        await _run("turn-1", registry, tmp_path, _Runner())

        assert registry["turn-1"] is live

    async def test_a_different_request_id_still_runs(
        self, tmp_path: Path,
    ) -> None:
        """The guard is about redelivery, not about one turn at a time — a task
        that legitimately starts a new turn must be unaffected."""
        registry = {"turn-1": _Runner()}
        fresh = _Runner()

        outcome = await _run("turn-2", registry, tmp_path, fresh)

        assert outcome.error == "" or "already in flight" not in outcome.error
        assert fresh.turns == 1
