"""A task about work that never landed asks about the text its line reads (ADR-233 BR-D5; BR-4.4d-2b; R-KR-54).

The task's hash is what its verdict is applied against (`claim_application`): raised with the head's hash on a line
that reads another text, the verdict is refused there as stale. The sweep reads the entries' heads in one statement
and has the line read again the ones it holds a revision of (`claim_line_text.on_the_line_s_text`) — on the line of
each task.

What this file does NOT prove: that the reread answers with the line's text. That is the borrowed and own-position
detections' integration tests, which go through the same reread on a real Neo4j and real git:
`tests/integration/test_a_code_task_asks_about_the_text_its_line_reads_neo4j.py` and
`tests/integration/test_the_review_sweep_takes_the_text_of_each_line_neo4j.py`. The world in which a waiting work
goes overdue on a line that reads a merged-in revision is not built there; this file holds the wiring.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from graph_service.domain import claim_line_text, claim_reviews
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_reviews import REASON_WORK_NOT_LANDED, SweepReport
from graph_service.domain.uncommitted import OverdueWork
from graph_service.repository import Neo4jRepository

from tests.unit.test_graph_service.test_a_decision_is_not_checked_against_code import (
    LINE,
    MAIN,
    PID,
    QUIET,
    REPO_ID,
    _entry,
    _fake,
)

pytestmark = pytest.mark.requirement("R-KR-54")

OVERDUE = (OverdueWork(entry_fqn=_entry("x"), line_fqn=MAIN, over="c0", files=("m.py",)),)


class _Reread:
    """`on_the_line_s_text` as the line answers: each held row with ``answer`` as its hash, or none at all."""

    def __init__(self, answer: str | None) -> None:
        self.answer = answer
        self.lines: list[ReviewLine] = []

    async def __call__(
        self, _repo: Neo4jRepository, line: ReviewLine, positions: Sequence[Mapping[str, Any]],
    ) -> list[Mapping[str, Any]]:
        self.lines.append(line)
        if self.answer is None:
            return []
        return [{**row, "content_hash": self.answer} for row in positions]


async def _not_landed(monkeypatch: pytest.MonkeyPatch, reread: _Reread) -> list[claim_reviews.RequestSpec]:
    monkeypatch.setattr(claim_line_text, "on_the_line_s_text", reread)
    return await claim_reviews._work_not_landed(
        _fake(entries=[_entry("x")]), PID, OVERDUE, {MAIN: LINE}, QUIET, report=SweepReport(),
    )


async def test_the_task_carries_the_hash_its_line_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    reread = _Reread("h-the-line-reads")

    specs = await _not_landed(monkeypatch, reread)

    assert [(s.reasons, s.entry_hash) for s in specs] == [((REASON_WORK_NOT_LANDED,), "h-the-line-reads")]
    assert reread.lines == [ReviewLine(PID, REPO_ID, "main")], "read again on the task's own line"


async def test_no_task_about_an_entry_its_line_reads_as_deleted(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await _not_landed(monkeypatch, _Reread(None)) == []
