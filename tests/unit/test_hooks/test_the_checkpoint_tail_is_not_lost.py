"""A checkpoint tail nobody collected is delivered instead of dropped.

The Stop checkpoint splits: the operator sees a short head through `reason`, and the bulk is
queued for the agent's next tool call, off their screen. But Stop is precisely the moment there
may never BE a next tool call — a turn that answers in prose makes none, and the remainder is
lost with nothing anywhere saying so.

Measured 2026-08-25, on a session that had just been told the checklist was partial: it read the
four Code Quality lines, reported on them as if they were the whole checklist, and stopped. The
notice was accurate and read as optional.

The repair does not guess. `deliver-to-agent` ERASES what it hands over, so a queue file still
present at the next Stop is proof the agent never collected it — and the tail then goes through
`reason`, the only channel Stop has. It lands on the operator's screen, which is the trade:
this branch is reached only when the quiet channel provably failed.
"""
from __future__ import annotations

import json
import os
import subprocess
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import current_state_root

TAIL = "### Documentation & Knowledge\nTHE-REMAINDER-NOBODY-COLLECTED"


@pytest.fixture
def session() -> Iterator[Path]:
    """A session that has already had its checkpoint fire."""
    directory = current_state_root() / f"pytest-{uuid.uuid4()}"
    (directory / "pending-delivery").mkdir(parents=True, exist_ok=True)
    (directory / "completion-check").write_text("")
    try:
        yield directory
    finally:
        for path in sorted(directory.rglob("*"), reverse=True):
            path.rmdir() if path.is_dir() else path.unlink()
        directory.rmdir()


def _stop(session_id: str) -> str:
    """The end of a turn, through the program as Claude Code's registration runs it (HK-3.3), its hooks
    root beside the state root so nothing of the machine's own is read."""
    payload = json.dumps({"hook_event_name": "Stop", "session_id": session_id,
                          "cwd": str(Path.cwd())})
    hooks_root = current_state_root().with_name(current_state_root().name + ".hooks-root")
    done = subprocess.run(  # noqa: S603
        [str(program()), "--agent", "claude-code", "completion-check"],
        input=payload, capture_output=True, text=True, check=False,
        env={**os.environ, "AI_COUNCIL_HOOKS_ROOT": str(hooks_root)},
    )
    assert done.returncode == 0, f"a Stop hook must never exit non-zero: {done.stderr[:300]}"
    return done.stdout


def test_an_uncollected_tail_is_delivered_at_the_next_stop(session: Path) -> None:
    """The defect: the agent stops in prose and the rest of its checklist evaporates."""
    (session / "pending-delivery" / "checkpoint").write_text(TAIL)

    out = _stop(session.name)

    assert out.strip(), "the hook said nothing and the tail is gone"
    payload = json.loads(out)
    assert payload["decision"] == "block"
    assert TAIL in payload["reason"], "the tail was not in what came back"


def test_the_tail_is_delivered_once_and_then_cleared(session: Path) -> None:
    """Otherwise the session can never finish: every Stop re-delivers the same text."""
    (session / "pending-delivery" / "checkpoint").write_text(TAIL)

    _stop(session.name)

    assert not (session / "pending-delivery" / "checkpoint").exists()
    assert _stop(session.name).strip() == "", "the rescue fired twice on one tail"


def test_a_session_that_collected_its_tail_hears_nothing(session: Path) -> None:
    """`deliver-to-agent` erases what it hands over, so an empty queue means it arrived. The
    rescue must not re-deliver on the strength of the checkpoint having fired."""
    assert _stop(session.name).strip() == ""


def test_an_empty_queue_file_is_not_a_delivery(session: Path) -> None:
    """A zero-length file is debris, not a checkpoint — blocking the stop to hand over nothing
    would leave the agent unable to finish with nothing to act on."""
    (session / "pending-delivery" / "checkpoint").write_text("")

    assert _stop(session.name).strip() == ""
