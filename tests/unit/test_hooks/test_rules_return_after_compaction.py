"""What a compaction falsifies is dropped; what it leaves true survives.

Two kinds of state claim something about the conversation's WINDOW rather than about its history:
the rulebook marker ("the rules are in this window") and the `seen/` throttle ("this file's context
went into this window a moment ago"). Compaction is the event that empties the window, so both stop
being true the moment it happens.

Since 7a they live IN the window — `<agent dir>/window-<N>`, where N counts the compactions in the
reader's own transcript (`council-hooks/src/window.rs`) — so a compaction is simply a new, empty
directory, and that holds for a subagent too, whose compaction fires no hook at all.

Everything ELSE survives, and must: the KB-gate markers and the completion checkpoint answer "what
HAPPENED", which compaction does not undo, and a parked delivery nobody read is still owed.

## What the `seen/` half is worth, stated because its name overstates it

`seen/` is NOT the mechanism that suppresses knowledge, and a fresh one does not bring back a single
withheld entry. It is a rate limiter on the CALL, keyed per file for a minute (the context hook), and it
does not know what entries the response will contain. Per-entry suppression belongs to the
producer — graph-service asks telemetry what this session was already handed inside
`knowledge_redelivery_minutes` (`knowledge/decision/2f342e9fe4af409692752c36f23264cf`). Measured with
a control by session `ai-council-4f` on its compacted session `02e8ccc2`, 2026-09-09: emptying all 31
markers by hand changed nothing in what the next delivery withheld. It is kept in the window for the
reason it is true, not for a benefit.
"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests import council_hooks_program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.program_place import place, rulebook_marker


def _session_start(session_id: str, source: str, transcript: Path) -> None:
    payload = json.dumps({"hook_event_name": "SessionStart", "session_id": session_id, "source": source,
                          "transcript_path": str(transcript)})
    subprocess.run(  # noqa: S603
        [str(council_hooks_program.program()), "--agent", "claude-code", "cleanup-dedup"],
        input=payload, capture_output=True, text=True, check=False,
        env={**os.environ, **hook_isolation_env(), "AI_COUNCIL_HOOKS_ROOT": str(transcript.parent / "hooks-root")},
    )


class _Session:
    """A live-looking session: a transcript, a first window holding window state, and history beside it."""

    def __init__(self, tmp_path: Path) -> None:
        self.id = f"pytest-{uuid.uuid4()}"
        self.dir = place("session", self.id)
        self.transcript = tmp_path / f"{self.id}.jsonl"
        self.transcript.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n",
                                   encoding="utf-8")
        first = self.window()
        rulebook_marker(first, "proj-a").write_text("")
        rulebook_marker(first, "proj-b").write_text("")
        (first / "seen").mkdir(exist_ok=True)
        (first / "seen" / "somefile").write_text("")
        (self.dir / "kb-consulted-proj-a").write_text("")
        (self.dir / "completion-checkpoint").write_text("")
        (self.dir / "pending-delivery").mkdir(exist_ok=True)
        (self.dir / "pending-delivery" / "context-owed").write_text("owed")

    def window(self) -> Path:
        return place("window", self.id, "", str(self.transcript))

    def marker(self, project: str) -> Path:
        return rulebook_marker(self.window(), project)

    def compact(self) -> None:
        """What the client writes, and the hook it fires (which no longer has to do anything)."""
        with self.transcript.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "system", "subtype": "compact_boundary",
                                 "content": "Conversation compacted"}, separators=(",", ":")) + "\n")
        _session_start(self.id, "compact", self.transcript)

    def remove(self) -> None:
        for path in sorted(self.dir.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        self.dir.rmdir()


@pytest.fixture
def session(tmp_path: Path) -> Iterator[_Session]:
    live = _Session(tmp_path)
    try:
        yield live
    finally:
        live.remove()


def test_control_before_a_compaction_the_window_holds_its_state(session: _Session) -> None:
    """Everything below asserts state is ABSENT, which a helper that never finds it would satisfy."""
    assert session.marker("proj-a").exists()
    assert (session.window() / "seen" / "somefile").exists()


def test_a_compaction_drops_the_rulebook_marker(session: _Session) -> None:
    """The defect: the delivery is gone from the window, the marker says it is not."""
    session.compact()
    assert not session.marker("proj-a").exists(), (
        "the marker outlived the delivery it stands for — the rest of the session has no rules"
    )


def test_a_compaction_drops_the_context_throttle(session: _Session) -> None:
    session.compact()
    assert not (session.window() / "seen" / "somefile").exists(), (
        "the throttle still says this file was covered in a window that was rewritten"
    )


def test_a_compaction_touches_nothing_outside_the_window(session: _Session) -> None:
    """These answer what HAPPENED — the knowledge base was consulted, the checkpoint ran, a delivery
    is owed. Compaction undoes none of it."""
    session.compact()
    assert (session.dir / "kb-consulted-proj-a").exists(), "the live session's KB gate was re-armed"
    assert (session.dir / "completion-checkpoint").exists(), "the checkpoint was wiped mid-task"
    assert (session.dir / "pending-delivery" / "context-owed").exists(), "an owed delivery was dropped"


@pytest.mark.parametrize("source", ["startup", "resume"])
def test_only_a_compaction_moves_the_window(session: _Session, source: str) -> None:
    """`resume` replays the transcript, so the delivery comes back with it; `startup` is a new session
    id and never sees this directory. Neither writes a boundary, and the window does not move."""
    _session_start(session.id, source, session.transcript)
    assert session.marker("proj-a").exists(), f"source={source} re-delivered the rulebook for no reason"
    assert (session.window() / "seen" / "somefile").exists(), f"source={source} reset the throttle"


def test_a_compaction_here_leaves_another_live_session_alone(session: _Session, tmp_path: Path) -> None:
    """Agents run side by side. Re-delivering into a session that never compacted spends its window on
    rules it already has."""
    neighbour = _Session(tmp_path)
    try:
        session.compact()
        assert neighbour.marker("proj-a").exists(), "a neighbour's rulebook marker went with this compaction"
        assert (neighbour.window() / "seen" / "somefile").exists()
    finally:
        neighbour.remove()


def test_every_project_the_session_worked_in_is_re_delivered(session: _Session) -> None:
    """The marker is per project — a session can move between them — and compaction empties the window
    for all of them at once, not for whichever one is current."""
    session.compact()
    window = session.window()
    left = sorted(p.name for p in window.glob(rulebook_marker(window, "*").name))
    assert left == [], f"still claiming delivery for {left}"
