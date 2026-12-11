"""A knowledge-base call in the transcript opens the gate however long the transcript is.

The transcript signal was `grep … transcript | { grep -qF "$TERRITORY"; }` under `pipefail`. The
second grep leaves at its first match; when the first has more to write than a pipe buffer holds,
it dies on the closed pipe, the pipeline's status is that death, and a MATCH reads as a miss — the
agent that consulted the base about this very territory is refused for it. The size that matters is
the number of knowledge calls in the conversation, which only grows (the same class as ADR-175 #9
and `a-pipeline-s-exit-status-must-never-gate-a-destructive-action`,
whose measured mechanism this is).

Deterministic by construction: ~1 MB of matching lines with the match on the first, so the writer
always outlives the reader's first read.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.test_hooks.gate_stand import gate_refused
from tests.unit.test_hooks.test_the_user_can_waive_the_gate_for_this_session import _Stand


def _consultations(n: int) -> list[dict]:
    records = []
    for i in range(n):
        call = f"toolu_long_{i:06d}"
        records.append({"type": "assistant", "message": {"role": "assistant", "content": [{
            "type": "tool_use", "id": call, "name": "mcp__ai-council__list_knowledge",
            "input": {"name_match": "services/api", "note": "x" * 200},
        }]}})
    return records


@pytest.fixture
def stand(tmp_path: Path) -> _Stand:
    return _Stand(tmp_path)


def test_control_one_consultation_opens_the_gate(stand: _Stand) -> None:
    assert stand.run(stand.transcript(*_consultations(1))) == ""


def test_many_consultations_open_it_too(stand: _Stand) -> None:
    transcript = stand.transcript(*_consultations(4000))
    assert transcript.stat().st_size > 1_000_000, "precondition: more than any pipe buffer holds"
    assert stand.run(transcript) == "", (
        "the agent consulted the base about this territory 4000 times and was refused — the "
        "transcript signal read a match as a miss"
    )


def test_a_consultation_about_another_territory_does_not_open_it(stand: _Stand) -> None:
    """The negative half: the in-process match must still be about THIS territory."""
    other = [json.loads(json.dumps(r).replace("services/api", "packages/other")) for r in _consultations(3)]
    assert gate_refused(stand.run(stand.transcript(*other)))
