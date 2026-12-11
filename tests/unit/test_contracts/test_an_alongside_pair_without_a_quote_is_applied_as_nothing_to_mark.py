"""An `alongside` pair verdict with no grounds, as the worker now accepts it (KR-58), is taken by every
reader downstream exactly as one with grounds: the applier marks nothing, the calibration counts it as
the pair it is, and no mark is read off it.

The verdict is not written by hand: it is the one `read_answer` accepts and `verdict_json` stores —
the bytes the orchestrator records on the request — so a reader that needs a quote would fail here.
"""

from __future__ import annotations

import json

import pytest
from ai_council_shared import knowledge_review as kr
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR, TIER_SHORT, KnowledgeReviewItem
from graph_service.domain.claim_application import (
    APPLICATION_APPLIED,
    CAUSE_NOTHING_TO_MARK,
    EntryNow,
    ReviewedVerdict,
    plan_pair_verdict,
)
from graph_service.domain.claim_review_calibration import PROBE_UNREPLACED_JUDGED, score_calibration
from graph_service.domain.claim_reviews import REQUEST_ANSWERED

pytestmark = pytest.mark.requirement("R-KR-16", "R-KR-25")

PID = "11111111-2222-3333-4444-555555555555"
NEWER, OLDER = f"{PID}::knowledge/note/new", f"{PID}::knowledge/note/old"
LINE = f"{PID}::branch/r/main"
WRITTEN = "2026-11-01T00:00:00+00:00"


def _stored(grounds: list[dict[str, str]]) -> str:
    """An alongside verdict as the worker reads and stores it — or a failure if it is not accepted."""
    item = KnowledgeReviewItem(
        request_fqn=f"{PID}::claim-review/1", task=KNOWLEDGE_REVIEW_TASK_PAIR, entry_fqn=NEWER,
        other_entry_fqn=OLDER, reasons=["similar_entry"],
    )
    verdict = {
        "task": "1", "outcome": kr.REVIEWED, "reason": "", "kind": "", "still_holds": "", "divergence": "",
        "relation": kr.ALONGSIDE, "what": "", "checked_symbols": [], "grounds": grounds,
    }
    reading = kr.read_answer({kr.ANSWER_KEY: [verdict]}, [item], TIER_SHORT)
    assert reading.problem is None, reading.problem
    return kr.verdict_json(reading.verdicts[item.request_fqn], item)


_QUOTED = [{"source": "other_entry", "ref": "", "quote": "the old one"}]


def _verdict(answer_json: str) -> ReviewedVerdict:
    return ReviewedVerdict(
        request_fqn=f"{PID}::claim-review/1", task=KNOWLEDGE_REVIEW_TASK_PAIR, entry_fqn=NEWER,
        other_entry_fqn=OLDER, line_fqn=LINE, incarnation="1", answer=json.loads(answer_json),
        reviewed_hash="h-new", other_reviewed_hash="h-old", position_hash=None, checked_sha="c9",
        checked_committed_at=WRITTEN, fingerprints=None, unresolved=(), run_id="run-1",
        model="claude-sonnet-5-5", answered_by=("claude-sonnet-5-5",), first_answered_by=("claude-sonnet-5-5",),
        confirmed_by=(), passes=1, prompt_identity="kr-1", answered_at=WRITTEN, tier=TIER_SHORT,
    )


@pytest.mark.parametrize("grounds", [[], _QUOTED], ids=["no-grounds", "quoted"])
def test_the_applier_marks_nothing_for_it(grounds: list[dict[str, str]]) -> None:
    entries = {NEWER: EntryNow("h-new", WRITTEN, reviewable=True), OLDER: EntryNow("h-old", WRITTEN, reviewable=True)}

    plan = plan_pair_verdict(
        _verdict(_stored(grounds)), project_id=PID, incarnation="1", positions={}, entries=entries,
    )

    assert (plan.ops, plan.state, plan.cause) == ((), APPLICATION_APPLIED, CAUSE_NOTHING_TO_MARK)


def test_no_mark_is_read_off_it() -> None:
    assert kr.marks_of(_stored([])) == kr.marks_of(_stored(_QUOTED)) == frozenset()


def test_the_calibration_counts_it_as_the_same_unreplaced_pair() -> None:
    def scored(answer: str) -> dict[str, object]:
        row = {
            "kind": PROBE_UNREPLACED_JUDGED, "status": REQUEST_ANSWERED, "answer": answer, "expected": [],
            "partners": [], "first_answered_by": ["claude-sonnet-5-5"], "prompt_identity": "kr-1",
            "entry": NEWER, "diff_shown": False, "cause": "",
        }
        return score_calibration([row], change_share=0.018).as_properties()

    without, quoted = scored(_stored([])), scored(_stored(_QUOTED))

    assert without == quoted
    assert (without["unreplaced"], without["claimed"]) == (1, 0)
