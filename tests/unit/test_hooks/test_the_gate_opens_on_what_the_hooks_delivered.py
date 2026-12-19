"""CD-4: the KB-first gate checks that the knowledge about a place REACHED the agent, and does not make
the agent fetch it again with a call of its own.

`context.sh` asks the knowledge base about the file a call touches — on Read, Bash, Edit, MultiEdit and
Write, beside the gate, in parallel. Until CD-4 the gate did not look: the first touch of a place was
refused while the answer rode beside the refusal, and the agent then asked the base the same question
itself. Measured on keycloak-bench (`knowledge/note/1635132d283a4998b1b42301b36887d4`): 6.3 gate
refusals a run, each followed by the `brief_me_on` the hook had in effect already answered.

What the gate does now, by what became of `context.sh`'s question on THIS call:
- the answer was printed beside the call, or the base holds nothing for the file: a read goes through;
  a write is refused once, with the answer beside the refusal — knowledge has to come before a change
  is composed — and the same call sent again goes through;
- the answer is too large for that channel and was queued: refused, saying so; on the next call the
  queue's drain refuses with the answer, and the gate stays silent rather than collide with it;
- asking failed: refused, and the refusal names the failure.

The hooks are the real ones, started side by side from the table the installer executes; only the
network is replaced.

WHAT TURNS THESE RED: a gate that ignores `context.sh`; one that reads the outcome at once instead of
waiting for the parallel hook; one that takes another call's or another agent's outcome; a write let
through on an answer the agent has not read; a gate that refuses beside the drain.
"""

from __future__ import annotations

import collections
import importlib.util
import json
import os
import sys
import time
import uuid
from pathlib import Path

import pytest

from tests.hook_invocation_gate import hook_place
from tests.unit.test_hooks.bash_3_2 import install_bash_3_2
from tests.unit.test_hooks.gate_stand import gate_refused
from tests.unit.test_hooks.test_a_denied_read_carries_the_file_s_knowledge import (
    BODY,
    FILE,
    _context,
    _Stand,
)
from tests.unit.test_hooks.test_hook_discipline import _registrations

#: The delivery instrument, a tool of the checkout (it does not ship with the hooks).
AUDIT = Path(__file__).resolve().parents[3] / "scripts" / "internal" / "delivery_audit.py"
GATE = "council-hooks kb-gate"
CONTEXT = "council-hooks context"
DELIVERY = "council-hooks deliver-to-agent"
NOTHING_LINE = "nothing about this file is recorded that you have not already been shown"
NO_QUESTION = "No question to the knowledge base is needed"
COMPACTION = {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}


class _World(_Stand):
    """The stand of the Read-delivery tests, with the knowledge base's answer chosen by the test."""

    def __init__(self, tmp_path: Path, *, answer: str = "entries", slow_s: float = 0.0,
                 queue_all: bool = False, bash_dir: Path | None = None) -> None:
        super().__init__(tmp_path)
        self.queue_all = queue_all
        self.bash_dir = bash_dir
        if answer == "nothing":
            (tmp_path / "context.json").write_text("", encoding="utf-8")
        self.council.delay_s = slow_s
        if answer == "failure":
            self.council.refuse_with = 503

    def _env(self) -> dict[str, str]:
        env = super()._env()
        if self.queue_all:
            env["AI_COUNCIL_CONTEXT_BUDGET_CHARS"] = "100"
        if self.bash_dir is not None:
            env["PATH"] = f"{self.bash_dir}:{env['PATH']}"
        return env

    def touch(self, tool: str, *, call: str = "", agent: str = "",
              only: frozenset[str] | None = None) -> dict[str, dict[str, object]]:
        extra: dict[str, object] = {"tool_use_id": call or "toolu_" + uuid.uuid4().hex[:20]}
        if agent:
            extra.update({"agent_id": agent, "agent_type": "general-purpose"})
        return self.round("PreToolUse", tool, _input(self, tool), only=only, **extra)

    def compact(self) -> None:
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps(COMPACTION) + "\n")

    def client_records_refusal(self, call: str, reason: object, *, tool: str = "Read") -> None:
        """What Claude Code writes for a refused call — the record the refusal witness reads."""
        with self.transcript.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": call, "name": tool}]}}) + "\n")
            out.write(json.dumps({"type": "user", "message": {"content": [{
                "type": "tool_result", "tool_use_id": call, "is_error": True,
                "content": f"PreToolUse:{tool} hook error: {reason}"}]}}) + "\n")


#: One input per tool `context.sh` rides on — the place is FILE's, a new file beside it for a write.
def _input(world: _Stand, tool: str) -> dict[str, object]:
    path = str(world.proj / FILE)
    fresh = str(world.proj / Path(FILE).parent / "RealmKeyCache.java")
    return {
        "Read": {"file_path": path},
        "Bash": {"command": f"cat {path}"},
        "Edit": {"file_path": path, "old_string": "class", "new_string": "final class"},
        "MultiEdit": {"file_path": path, "edits": [{"old_string": "class", "new_string": "final class"}]},
        "Write": {"file_path": fresh, "content": "class RealmKeyCache {}\n"},
        # The file itself: a two-segment directory is the territory `services`, not `services/keys`.
        "Grep": {"pattern": "DefaultKeyManager", "path": path},
    }[tool]


READS = ("Read", "Bash")
WRITES = ("Edit", "MultiEdit", "Write")


def _gate(answers: dict[str, dict[str, object]]) -> dict[str, object]:
    return answers.get(GATE, {})


def _refused_by_gate(answers: dict[str, dict[str, object]]) -> bool:
    gate = _gate(answers)
    return gate.get("permissionDecision") == "deny" and gate_refused(
        str(gate.get("permissionDecisionReason", "")))


def _reason(answers: dict[str, dict[str, object]], script: str = GATE) -> str:
    return str(answers.get(script, {}).get("permissionDecisionReason", ""))


def _context_hook_tools() -> set[str]:
    """The tools `context.sh` runs on before a call, read off the table the installer executes."""
    (matcher,) = {reg.matcher for reg in _registrations()
                  if reg.script == CONTEXT and reg.event == "PreToolUse"}
    return set(matcher.split("|"))


def test_every_tool_the_context_hook_rides_on_has_a_case_here() -> None:
    assert _context_hook_tools() == set(READS + WRITES), (
        "context.sh now runs on another set of tools; give each its case in this file, because the "
        f"gate's answer depends on whether the call reads or writes: {_context_hook_tools()}"
    )


@pytest.mark.parametrize("tool", READS)
def test_a_read_of_an_unasked_place_goes_through_with_what_the_base_holds(
    tool: str, tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    first = world.touch(tool)
    assert BODY in _context(first), f"control: the entries about the file did not arrive: {first}"
    assert not _refused_by_gate(first), (
        f"the entries about the file reached the agent beside this {tool}, and the gate still refused "
        f"it — the agent will now ask the base the same question itself: {_reason(first)}"
    )


def test_a_read_where_the_base_holds_nothing_goes_through_and_says_so(tmp_path: Path) -> None:
    world = _World(tmp_path, answer="nothing")
    first = world.touch("Read")
    assert not _refused_by_gate(first), f"the base was asked and holds nothing: {_reason(first)}"
    assert NOTHING_LINE in _context(first), (
        f"the agent was not told the base was asked for it and had nothing: {first}"
    )
    second = world.touch("Grep")
    assert not _refused_by_gate(second), "the place was asked about and did not stay open"
    assert NOTHING_LINE not in _context(second), "the line about an empty answer came twice"


def test_the_place_stays_open_for_a_tool_the_context_hook_does_not_ride(tmp_path: Path) -> None:
    world = _World(tmp_path)
    assert not _refused_by_gate(world.touch("Read")), "control: the Read was refused"
    after = world.touch("Grep")
    assert not _refused_by_gate(after), (
        f"the place's knowledge reached the agent, and a Grep of the same place was refused: {_reason(after)}"
    )


@pytest.mark.parametrize("tool", WRITES)
def test_a_write_of_an_unasked_place_is_refused_once_and_carries_the_answer(
    tool: str, tmp_path: Path,
) -> None:
    world = _World(tmp_path)
    first = world.touch(tool)
    assert _refused_by_gate(first), (
        f"a {tool} composed before its place's knowledge arrived went through: {first}"
    )
    assert BODY in _context(first), f"the refusal came without the entries about the file: {first}"
    assert NO_QUESTION in _reason(first), (
        f"the refusal still sends the agent to ask the base for what it was just given: {_reason(first)}"
    )
    again = world.touch(tool)
    assert not _refused_by_gate(again), (
        f"the same {tool}, sent again after the answer arrived, was refused: {_reason(again)}"
    )


def test_a_write_where_the_base_holds_nothing_goes_through(tmp_path: Path) -> None:
    world = _World(tmp_path, answer="nothing")
    first = world.touch("Write")
    assert not _refused_by_gate(first), (
        f"there was nothing to read before writing, and the write was refused: {_reason(first)}"
    )


def test_a_read_is_refused_naming_the_failure_when_the_base_could_not_be_asked(tmp_path: Path) -> None:
    world = _World(tmp_path, answer="failure")
    first = world.touch("Read")
    assert _refused_by_gate(first), f"nothing reached the agent and the Read went through: {first}"
    reason = _reason(first)
    assert "tried to ask the knowledge base about" in reason and FILE in reason, (
        f"the refusal does not say that asking for the agent failed, or about what: {reason}"
    )
    assert "503" in reason, f"the refusal does not name how asking failed: {reason}"


def test_an_answer_slower_than_the_gate_is_waited_for(tmp_path: Path) -> None:
    world = _World(tmp_path, slow_s=1.5)
    first = world.touch("Read")
    assert BODY in _context(first), f"control: the slow answer did not arrive: {first}"
    assert not _refused_by_gate(first), (
        f"the gate decided before the hook beside it had its answer: {_reason(first)}"
    )


def test_a_queued_answer_costs_the_queue_s_refusal_and_no_question(tmp_path: Path) -> None:
    world = _World(tmp_path, queue_all=True)
    # The drain is left out of the first round: on the program the context hook parks its answer in
    # tens of milliseconds, so a drain started beside it may already carry it on the same call — two
    # refusals on one call, the order `test_a_file_s_context_is_not_sent_while_a_copy_is_on_its_way`
    # drives. This test is about the round where the drain found nothing yet.
    first = world.touch("Read", only=frozenset({GATE, CONTEXT}))
    assert BODY not in _context(first), "control: the answer was printed, not queued"
    assert _refused_by_gate(first), f"the Read went through before its queued answer arrived: {first}"
    assert "queued" in _reason(first) and NO_QUESTION in _reason(first), (
        f"the refusal does not say the answer is on its way, or sends the agent to ask: {_reason(first)}"
    )
    call = "toolu_" + uuid.uuid4().hex[:20]
    second = world.touch("Read", call=call)
    assert BODY in _reason(second, DELIVERY), f"control: the drain did not hand the answer over: {second}"
    assert _gate(second) == {}, (
        "the gate refused beside the drain that carried the answer — the client hands over ONE "
        f"refusal, so one of the two is lost: {_gate(second)}"
    )
    world.client_records_refusal(call, _reason(second, DELIVERY))
    third = world.touch("Read")
    assert not any(a.get("permissionDecision") == "deny" for a in third.values()), (
        f"the answer arrived and the Read was still refused: {third}"
    )


def _unrelated_drain(world: _World, call: str = "") -> dict[str, dict[str, object]]:
    return world.round(
        "PreToolUse", "Bash", {"command": "pwd"}, only=frozenset({DELIVERY}),
        tool_use_id=call or "toolu_" + uuid.uuid4().hex[:20],
    )


def _queue_for_unrelated_call(world: _World) -> tuple[str, str]:
    first = world.touch("Read", only=frozenset({GATE, CONTEXT}))
    assert _refused_by_gate(first) and "queued" in _reason(first)
    call = "toolu_" + uuid.uuid4().hex[:20]
    handed = _reason(_unrelated_drain(world, call), DELIVERY)
    assert BODY in handed
    return call, handed


@pytest.mark.parametrize("compact", [False, True])
def test_a_receipt_on_an_unrelated_call_opens_the_file_s_own_place(
    tmp_path: Path, compact: bool,
) -> None:
    world = _World(tmp_path, queue_all=True)
    call, handed = _queue_for_unrelated_call(world)
    assert _refused_by_gate(world.touch("Grep", only=frozenset({GATE})))
    state = hook_place("session", world.session)
    (seen,) = state.glob("window-*/seen/*")
    old = time.time() - 90
    os.utime(seen, (old, old))
    world.client_records_refusal(call, handed, tool="Bash")
    if compact:
        world.compact()
    _unrelated_drain(world)
    assert _refused_by_gate(world.touch("Grep", only=frozenset({GATE}))) == compact
    if not compact:
        other = world.proj / "other" / "unread.py"
        other.parent.mkdir()
        other.write_text("x = 1\n")
        assert _refused_by_gate(world.round(
            "PreToolUse", "Grep", {"pattern": "x", "path": str(other)}, only=frozenset({GATE}),
        ))
        before = world.asked.read_text()
        world.touch("Read", only=frozenset({CONTEXT}))
        assert world.asked.read_text() == before, "the receipt did not refresh the file's delivery"


def test_a_batch_of_calls_cannot_exhaust_the_wait_before_the_client_records_the_result(
    tmp_path: Path,
) -> None:
    world = _World(tmp_path, queue_all=True)
    call, handed = _queue_for_unrelated_call(world)
    # This is the order a parallel batch can take: every hook checks before the client writes.
    for _ in range(11):
        assert BODY not in _reason(_unrelated_drain(world), DELIVERY), "the same item was sent again"
    world.client_records_refusal(call, handed, tool="Bash")
    _unrelated_drain(world)
    assert not _refused_by_gate(world.touch("Grep", only=frozenset({GATE})))


def test_a_lost_handover_keeps_the_place_for_its_retry(tmp_path: Path) -> None:
    world = _World(tmp_path, queue_all=True)
    first, _ = _queue_for_unrelated_call(world)
    world.client_records_refusal(first, "Only the other hook's refusal reached the client.", tool="Bash")
    retry = "toolu_" + uuid.uuid4().hex[:20]
    handed = _reason(_unrelated_drain(world, retry), DELIVERY)
    assert BODY in handed, "the recorded loss must send the answer again immediately"
    assert _refused_by_gate(world.touch("Grep", only=frozenset({GATE})))
    world.client_records_refusal(retry, handed, tool="Bash")
    _unrelated_drain(world)
    assert not _refused_by_gate(world.touch("Grep", only=frozenset({GATE})))


def test_another_call_s_answer_does_not_open_this_one(tmp_path: Path) -> None:
    world = _World(tmp_path)
    asked = "toolu_" + uuid.uuid4().hex[:20]
    world.touch("Read", call=asked, only=frozenset({CONTEXT}))
    other = world.touch("Read", only=frozenset({GATE}))
    assert _refused_by_gate(other), f"a call opened on an answer given to another call: {other}"
    same = world.touch("Read", call=asked, only=frozenset({GATE}))
    assert not _refused_by_gate(same), f"control: the call's own answer did not open it: {_reason(same)}"


def test_one_agent_s_answer_does_not_open_the_place_for_another(tmp_path: Path) -> None:
    world = _World(tmp_path)
    sub = world.touch("Read", agent="a" * 17)
    assert not _refused_by_gate(sub), f"control: the subagent's own answer did not open it: {_reason(sub)}"
    main = world.touch("Grep")
    assert _refused_by_gate(main), "the subagent's answer opened the place for the main agent"


def test_a_compaction_rearms_the_place_and_the_next_answer_opens_it(tmp_path: Path) -> None:
    world = _World(tmp_path)
    assert not _refused_by_gate(world.touch("Read")), "control: the Read was refused"
    world.compact()
    assert _refused_by_gate(world.touch("Grep")), (
        "the answer given before the compaction still opened the place after it"
    )
    again = world.touch("Read")
    assert BODY in _context(again), f"control: the answer did not come again after the compaction: {again}"
    assert not _refused_by_gate(again), f"the new answer did not open the place: {_reason(again)}"


@pytest.fixture(scope="module")
def bash_3_2(tmp_path_factory: pytest.TempPathFactory) -> Path:
    found = install_bash_3_2(tmp_path_factory.mktemp("bash-3.2"))
    if isinstance(found, str):
        pytest.skip(f"bash 3.2 is not available here, so this check did not run: {found}")
    return found


def test_the_gate_waits_for_the_answer_under_bash_3_2(bash_3_2: Path, tmp_path: Path) -> None:
    world = _World(tmp_path, slow_s=0.5, bash_dir=bash_3_2)
    first = world.touch("Read")
    assert BODY in _context(first), f"control: the answer did not arrive under bash 3.2: {first}"
    assert not _refused_by_gate(first), f"under bash 3.2 the gate did not wait: {_reason(first)}"


def _audit(world: _Stand) -> object:
    spec = importlib.util.spec_from_file_location("delivery_audit_for_cd4", AUDIT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("case", ["write", "queued"])
def test_the_instrument_does_not_count_a_question_after_a_carried_answer_as_obedience(
    case: str, tmp_path: Path,
) -> None:
    """`delivery_audit.py` reads a knowledge call after a gate refusal as compliance. After a refusal
    that brought the answer itself, the agent was asked to send the call again — a question then is
    not obedience, and counting it so would credit the gate with the very brief_me_on CD-4 removes."""
    world = _World(tmp_path, queue_all=case == "queued")
    body = _reason(world.touch("Write" if case == "write" else "Read"))
    assert gate_refused(body), f"control: the real gate did not refuse: {body}"
    audit = _audit(world)
    counts: collections.Counter[str] = collections.Counter()
    ledger = audit.GateLedger(counts)  # type: ignore[attr-defined]
    ledger.refused(body, 0)
    ledger.asked()
    assert counts["gate.refusals"] == 1, counts
    assert counts["gate.refusals_with_the_answer"] == 1, (
        f"the refusal that carried the answer was not counted apart: {dict(counts)}"
    )
    assert counts["gate.complied_after_refusal"] == 0, (
        f"a question after a refusal that carried the answer was counted as obeying it: {dict(counts)}"
    )
