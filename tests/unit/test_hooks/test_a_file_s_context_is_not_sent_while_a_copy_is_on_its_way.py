"""A file's context is not rendered again while a copy is still on its way to the reader.

Measured 2026-11-02 (`knowledge/note/3433a7ec69ed48ca88a73c807d38f182`): one write of a file, three
refusals. `context.sh` queued the context on the first attempt; the model rebuilt the write for more
than 60 s, the per-file throttle expired, and `context.sh`, running beside the drain that was handing
that very copy over, queued a second one. The next attempt was refused with the same text again,
under a refusal that had just promised "the same call, sent again, is let through".

The server cannot stop this: it withholds only what the reader is recorded as holding, and that is
recorded once the hand-over is confirmed, on the call after.

The hooks are the real ones, taken from the table the installer executes; only the network is
replaced, and the channel narrowed so that a small context takes the queue's road.

WHAT TURNS THESE RED, each seen on a copy of the package: not asking at all; not looking in the
queue; not looking in the debts; counting a dead drain's claim; looking in another reader's queue.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.test_a_denied_read_carries_the_file_s_knowledge import FILE, _Stand

CONTEXT = "council-hooks context"
DELIVERY = "council-hooks deliver-to-agent"
POINTER = "queued WHOLE"


class _Narrow(_Stand):
    """Any context takes the queue's road."""

    def _env(self) -> dict[str, str]:
        return {**super()._env(), "AI_COUNCIL_CONTEXT_BUDGET_CHARS": "100"}

    # -- the hooks, one at a time: which of two parallel processes lands first is chosen by the test
    def context(self, **extra: object) -> dict[str, object]:
        return self.round("PreToolUse", "Read", self.touch, only=frozenset({CONTEXT}), **extra)[CONTEXT]

    def delivery(self, call: str, **extra: object) -> dict[str, object]:
        return self.round("PreToolUse", "Read", self.touch, only=frozenset({DELIVERY}),
                          tool_use_id=call, **extra)[DELIVERY]

    @property
    def touch(self) -> dict[str, object]:
        return {"file_path": str(self.proj / FILE)}

    # -- what the client writes
    def refused(self, call: str, reason: object) -> None:
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": call, "name": "Read"}]}}) + "\n")
            out.write(json.dumps({"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": call, "is_error": True,
                "content": f"PreToolUse:Read hook error: {reason}"}]}}) + "\n")

    # -- what the hooks left
    @property
    def asked_server(self) -> int:
        """The file-context renders asked for; the rules route shares the stand's server and log."""
        lines = self.asked.read_text().splitlines() if self.asked.exists() else []
        return len([line for line in lines if "/hooks/file-context" in line])

    @property
    def _root(self) -> Path:
        return Path(hook_isolation_env()["AI_COUNCIL_STATE_ROOT"]) / self.session

    def queued(self, agent: str = "") -> list[Path]:
        return [p for p in self._root.rglob("pending-delivery/context-*")
                if p.is_file() and (agent in str(p) if agent else "agents" not in p.parts)]

    def age_the_throttle(self) -> None:
        """What a model rebuilding a long write for more than a minute does to the 60 s window."""
        old = time.time() - 300
        for seen in self._root.rglob("seen/*"):
            os.utime(seen, (old, old))


@pytest.fixture
def stand(tmp_path: Path) -> _Narrow:
    return _Narrow(tmp_path)


def _reason(answer: dict[str, object]) -> str:
    return str(answer.get("permissionDecisionReason", "")) if answer.get("permissionDecision") == "deny" else ""


def test_control_a_context_takes_the_queue_s_road_and_the_throttle_can_be_aged(stand: _Narrow) -> None:
    assert POINTER in str(stand.context().get("additionalContext"))
    assert stand.asked_server == 1
    assert len(stand.queued()) == 1

    # Control of the throttle itself: unaged it answers without any of what is under test.
    stand.context()
    assert stand.asked_server == 1


def test_a_copy_waiting_in_the_queue_is_not_rendered_again(stand: _Narrow) -> None:
    stand.context()
    stand.age_the_throttle()

    answer = stand.context()

    assert stand.asked_server == 1, "the server was asked for a context that is still in the queue"
    assert answer == {}


@pytest.mark.parametrize("context_first", [True, False], ids=["context-first", "drain-first"])
def test_the_measured_sequence_ends_with_the_call_let_through(stand: _Narrow, context_first: bool) -> None:
    """Both orders, because the client starts the two hooks side by side on one call."""
    stand.context()
    stand.age_the_throttle()

    if context_first:
        stand.context()
        reason = _reason(stand.delivery("toolu_second"))
    else:
        reason = _reason(stand.delivery("toolu_second"))
        stand.context()

    assert reason, "control: the drain did not hand the queued context over"
    assert stand.asked_server == 1, "a second copy was rendered beside the one being handed over"
    assert stand.queued() == []

    stand.refused("toolu_second", reason)
    assert _reason(stand.delivery("toolu_third")) == "", (
        "the call was refused again after the refusal said it would be let through"
    )


def test_once_the_reader_holds_it_the_file_is_rendered_again(stand: _Narrow) -> None:
    """The skip lasts while the copy is on its way, and not a moment longer."""
    stand.context()
    reason = _reason(stand.delivery("toolu_second"))
    stand.refused("toolu_second", reason)
    assert _reason(stand.delivery("toolu_third")) == ""
    stand.age_the_throttle()

    stand.context()

    assert stand.asked_server == 2


def test_a_copy_another_hook_s_refusal_lost_is_handed_over_once_more_not_rendered(stand: _Narrow) -> None:
    stand.context()
    stand.delivery("toolu_second")
    stand.refused("toolu_second", "BLOCKED by the AI Council KB-first gate: Read was not executed.")
    stand.age_the_throttle()

    reason = _reason(stand.delivery("toolu_third"))
    stand.context()

    assert reason, "the copy the model never received was not handed over again"
    assert stand.asked_server == 1


def test_a_drain_at_work_holds_the_copy_and_a_dead_one_does_not(stand: _Narrow) -> None:
    """A drain killed mid-way leaves its claim behind. Counted for ever, the file would go silent."""
    stand.context()
    item = stand.queued()[0]
    claim = item.parent / ".claimed-99999"
    claim.mkdir()
    item.rename(claim / item.name)
    stand.age_the_throttle()

    stand.context()
    assert stand.asked_server == 1, "a copy a running drain holds was rendered again"

    old = time.time() - 300
    os.utime(claim, (old, old))
    stand.age_the_throttle()
    stand.context()
    assert stand.asked_server == 2, "a dead drain's claim silenced the file's context"


def test_another_reader_s_copy_does_not_silence_this_one(stand: _Narrow) -> None:
    """A subagent shares the session id and has a window of its own."""
    stand.context()
    stand.age_the_throttle()

    stand.context(agent_id="subagent1", agent_type="general-purpose")

    assert stand.asked_server == 2


def test_the_refusal_does_not_promise_more_than_the_hook_knows(stand: _Narrow) -> None:
    """Two refusals in a row remain an ordinary case: the first call can leave more in the queue."""
    stand.context()

    reason = _reason(stand.delivery("toolu_second"))

    assert "the same call, sent again, goes through unless more was queued meanwhile" in " ".join(reason.split())
    assert "is let through" not in reason


def test_a_refusal_without_the_rulebook_does_not_call_itself_the_rulebook(stand: _Narrow) -> None:
    """The queue carries a file's rules and entries, some of them by name only."""
    stand.context()

    reason = _reason(stand.delivery("toolu_second"))

    assert "rulebook" not in reason.lower()
    assert "not a list of names" not in " ".join(reason.split())
