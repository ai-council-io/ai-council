"""KC-0.2: "the knowledge base was asked about this territory" lives in the agent's current WINDOW.

The gate remembered a consultation for the whole session — its marker lived in the agent's
directory and its transcript check read the whole file, on purpose surviving compaction. The
agent does not survive it: after a compaction its context holds a summary, not the answer it was
given. Measured in the incident of 2026-09-28 (`knowledge/note/7fa1aaacf8f1424a84b6f00b99e23295`):
`services/telemetry-service` was asked about at 10:28, four compactions happened before 20:00, the
summary said nothing about ADR-090, and at 20:00 the gate let the agent read that code on a
consultation it no longer remembered.

Owner decision KC-D3 (`knowledge/decision/f2cac282223d44b48db682e2ea61e447`): refusals after a
compaction are acceptable when needed — the first touch of a territory in a new window, not every
call. These tests drive the real `kb-gate.sh` and `council-hooks kb-marker` against a transcript carrying the
client's own `compact_boundary` record.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tests.council_hooks_program import hook_command
from tests.unit.test_hooks.gate_stand import GateStand, read_of, refused

KB_CALL = {"type": "assistant", "message": {"role": "assistant", "content": [
    {"type": "tool_use", "id": "toolu_kb", "name": "mcp__ai-council__brief_me_on",
     "input": {"target": "services/api"}}]}}
COMPACTION = {"type": "system", "subtype": "compact_boundary", "content": "Conversation compacted"}
READ = {"type": "assistant", "message": {"role": "assistant", "content": [
    {"type": "tool_use", "id": "toolu_read", "name": "Read", "input": {"file_path": "services/api/x.py"}}]}}


@pytest.fixture
def stand(tmp_path: Path) -> GateStand:
    return GateStand(tmp_path)


def _asked(stand: GateStand, agent_id: str = "") -> None:
    """The PostToolUse `council-hooks kb-marker` gets after a knowledge call, with the transcript it names."""
    body: dict[str, object] = {
        "hook_event_name": "PostToolUse", "session_id": stand.session,
        "transcript_path": str(stand.parent), "cwd": str(stand.proj),
        "tool_name": "mcp__ai-council__brief_me_on", "tool_input": {"target": "services/api"},
    }
    if agent_id:
        body.update({"agent_id": agent_id, "agent_type": "general-purpose"})
    proc = subprocess.run(  # noqa: S603
        hook_command(stand.hooks, "kb-marker"),
        input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
        cwd=str(stand.proj), env=stand.env(),
    )
    assert proc.returncode == 0, proc.stderr


def _read_code(stand: GateStand, **kw: str) -> dict:
    return stand.run("Read", read_of(stand.proj / "services/api/x.py"), **kw)


def test_a_consultation_before_a_compaction_does_not_open_the_next_window(stand: GateStand) -> None:
    """The transcript half: a knowledge call above the last `compact_boundary` is one the agent no
    longer holds, so the first touch of the territory in the new window is refused."""
    stand.write(stand.parent, KB_CALL, READ, COMPACTION)
    assert refused(_read_code(stand)), "a consultation from before the compaction opened the new window"


def test_a_consultation_in_this_window_opens_it(stand: GateStand) -> None:
    """The control: the same call AFTER the compaction opens the gate — the refusal above is about
    the window, not about the transcript shape."""
    stand.write(stand.parent, READ, COMPACTION, KB_CALL)
    assert not refused(_read_code(stand))


def test_the_marker_of_the_previous_window_does_not_open_this_one(stand: GateStand) -> None:
    """The marker half: `council-hooks kb-marker` wrote its marker in the window the call happened in, and a
    compaction since then leaves it behind."""
    stand.write(stand.parent, READ)
    assert refused(_read_code(stand)), "the control: before any consultation the gate refuses"
    stand.write(stand.parent, KB_CALL)
    _asked(stand)
    assert not refused(_read_code(stand)), "a consultation in this window did not open it"

    stand.write(stand.parent, COMPACTION, READ)
    assert refused(_read_code(stand)), "the marker from before the compaction opened the new window"


def test_the_new_window_is_refused_once_per_territory(stand: GateStand) -> None:
    """KC-D3: a refusal on the first touch of a territory in the new window, not on every call —
    one consultation after the compaction opens it again."""
    stand.write(stand.parent, KB_CALL)
    _asked(stand)
    stand.write(stand.parent, COMPACTION, READ)
    assert refused(_read_code(stand))

    stand.write(stand.parent, KB_CALL)
    _asked(stand)
    assert not refused(_read_code(stand))
    assert not refused(_read_code(stand)), "a second touch of the same territory was refused again"


def test_a_subagent_is_judged_by_its_own_window(stand: GateStand) -> None:
    """A compaction of the PARENT's transcript is not the subagent's: its window is its own
    transcript, and its consultation stays good until IT compacts."""
    agent = "a" + "1" * 16
    own = stand.subagent_transcript(agent)
    stand.write(own, KB_CALL)
    _asked(stand, agent_id=agent)
    assert not refused(_read_code(stand, agent_id=agent))

    stand.write(stand.parent, COMPACTION)
    assert not refused(_read_code(stand, agent_id=agent)), "the parent's compaction re-armed the subagent"

    stand.write(own, COMPACTION)
    assert refused(_read_code(stand, agent_id=agent)), "the subagent's own compaction did not re-arm it"
