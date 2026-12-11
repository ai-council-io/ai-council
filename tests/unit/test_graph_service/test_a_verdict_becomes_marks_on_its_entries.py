"""The pure half of applying a knowledge-review verdict (ADR-195 §6, KC-2.7, KC-2.19): what
operations a task's verdict becomes on its entries' positions.

A code verdict becomes one operation on its entry's position on the line: an entry that holds is
recorded as checked on this code, one that no longer holds is MARKED — a description outdated since
the commit, a decision as the code diverging from it, a measurement never marked by code (R-KR-13…15).
A pair verdict becomes a relation between the two entries' positions — «replaces» (R-KR-25) or
«disputes» (R-KR-31) — and nothing for «alongside». No operation restates an entry (R-KR-48).

The graph half — the delta, compare-and-set, the read-back, undo, the race with an author's edit,
what holds a verdict — runs against a real Neo4j in
`tests/integration/test_a_verdict_is_applied_as_a_delta_neo4j.py`.

WHAT TURNS THESE RED: a decision marked outdated; a description's divergence dropped; a measurement
checked against code; a verdict applied over an entry edited since it was read; a «replaced by» drawn
the wrong way; a relation to an entry without a position written to nothing; a borrowed position
changed on the line it was borrowed from; «alongside» drawing an edge; a code verdict whose checked
symbols and grounds do not reach its position, or a pair verdict that drops them (KR-10).
"""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from ai_council_shared.agent_job_contract import (
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    KnowledgeReviewItem,
)
from ai_council_shared.knowledge_review import ANSWER_KEY, REVIEWED, read_answer
from graph_service.domain.claim_application import (
    APPLICATION_APPLIED,
    APPLICATION_REFUSED,
    APPLICATION_STALE,
    CAUSE_NOTHING_TO_MARK,
    EntryNow,
    Plan,
    ReviewedVerdict,
    plan_code_verdict,
    plan_pair_verdict,
)
from graph_service.domain.claims import (
    ClaimContent,
    CodeCheck,
    Ground,
    Provenance,
    StoredClaim,
    claim_fqn_for,
    invalid_reason,
    is_outdated,
)

pytestmark = pytest.mark.requirement("R-KR-13", "R-KR-14", "R-KR-15", "R-KR-23", "R-KR-25", "R-KR-31", "R-KR-48")

PID = "p"
LINE = "p::branch/r/main"
BASE = "p::branch/r/develop"
ENTRY = "p::knowledge/note/new"
OTHER = "p::knowledge/note/old"
CHECK = CodeCheck(commit="c9", fingerprints={"python_function/m.f": "fp1"})
WRITTEN = "2026-09-29T00:00:00+00:00"
NEWER_CODE = "2026-10-01T00:00:00Z"
OLDER_CODE = "2026-09-20T00:00:00Z"


def _code_answer(**overrides: object) -> dict[str, object]:
    answer: dict[str, object] = {
        "form": KNOWLEDGE_REVIEW_TASK_CODE, "entry_fqn": ENTRY, "other_entry_fqn": "",
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "code_description",
        "still_holds": "yes", "divergence": "", "relation": "", "what": "",
        "grounds": [{"source": "diff", "ref": "", "quote": "lines = [l for l in lines if l]"}],
        "checked_symbols": ["f"],
    }
    answer.update(overrides)
    return answer


def _pair_answer(relation: str, what: str = "new says 8 000, old says 2 000") -> dict[str, object]:
    return {
        "form": KNOWLEDGE_REVIEW_TASK_PAIR, "entry_fqn": ENTRY, "other_entry_fqn": OTHER,
        "task": "1", "outcome": "reviewed", "reason": "", "kind": "", "still_holds": "",
        "divergence": "", "relation": relation, "what": what,
        "grounds": [{"source": "other_entry", "ref": "", "quote": "2 000"}], "checked_symbols": [],
    }


def _verdict(**overrides: object) -> ReviewedVerdict:
    fields: dict[str, object] = {
        "request_fqn": "p::claim-review/1", "task": KNOWLEDGE_REVIEW_TASK_CODE, "entry_fqn": ENTRY,
        "other_entry_fqn": "", "line_fqn": LINE, "incarnation": "1", "answer": _code_answer(),
        "reviewed_hash": "h1", "other_reviewed_hash": "", "position_hash": None,
        "checked_sha": "c9", "checked_committed_at": NEWER_CODE, "fingerprints": None,
        "unresolved": (), "run_id": "run-1", "model": "sonnet", "answered_by": ("claude-sonnet-5",),
        "first_answered_by": ("claude-sonnet-5",), "confirmed_by": (), "passes": 1,
        "prompt_identity": "kr-1", "answered_at": "2026-10-01T01:00:00+00:00",
    }
    fields.update(overrides)
    return ReviewedVerdict(**fields)  # type: ignore[arg-type]


def _pair(relation: str, what: str = "new says 8 000, old says 2 000") -> ReviewedVerdict:
    return _verdict(
        task=KNOWLEDGE_REVIEW_TASK_PAIR, other_entry_fqn=OTHER, answer=_pair_answer(relation, what),
        other_reviewed_hash="h-old",
    )


def _code(verdict: ReviewedVerdict | None = None, *, entry: EntryNow | None = None) -> Plan:
    return plan_code_verdict(
        verdict or _verdict(),
        entry=entry if entry is not None else EntryNow("h1", WRITTEN, reviewable=True),
        check=CHECK,
    )


def _position(entry: str, *, line: str = LINE, kind: str = "decision", **overrides: object) -> StoredClaim:
    fields: dict[str, object] = {
        "fqn": claim_fqn_for(PID, entry, line, "1"), "entry_fqn": entry, "line_fqn": line,
        "kind": kind, "check": CodeCheck(commit="c1", fingerprints={"python_function/m.g": "g1"}),
        "entry_hash": "h-old" if entry == OTHER else "h1", "outdated": False, "measured_at": "",
        "diverges_since": "", "divergence": "", "code_committed_at": "", "written_at": WRITTEN,
        "archived_at": "", "archive_reason": "", "provenance": Provenance(review_run="r0", model="m"),
        "state_hash": f"s-{entry.rsplit('/', 1)[-1]}", "updated_at": WRITTEN,
    }
    fields.update(overrides)
    return StoredClaim(**fields)  # type: ignore[arg-type]


_BOTH_READABLE = {
    ENTRY: EntryNow("h1", WRITTEN, reviewable=True),
    OTHER: EntryNow("h-old", WRITTEN, reviewable=True),
}


def _pair_plan(verdict: ReviewedVerdict, positions: Mapping[str, StoredClaim] | None = None,
               entries: Mapping[str, EntryNow] | None = None) -> Plan:
    return plan_pair_verdict(
        verdict, project_id=PID, incarnation="1", entries=entries or _BOTH_READABLE,
        positions=positions or {},
    )


def _content(plan: Plan) -> ClaimContent:
    [op] = plan.ops
    assert op.content is not None
    return op.content


class TestACodeVerdict:
    def test_an_entry_that_holds_is_recorded_as_checked_on_this_code_and_carries_no_mark(self) -> None:
        plan = _code()
        [op] = plan.ops
        assert plan.state == APPLICATION_APPLIED and invalid_reason(op) == ""
        assert (op.op, op.claim_hash_read, op.entry_hash_read) == ("add", "", "h1")
        assert op.content is not None
        assert (op.content.kind, op.content.check) == ("code_description", CHECK)
        assert (op.content.diverges_since, op.content.divergence) == ("", "")
        assert not is_outdated(op.content)
        assert op.request_fqn == "p::claim-review/1"
        assert op.evidence == ({"source": "diff", "ref": "", "quote": "lines = [l for l in lines if l]"},)

    def test_the_position_keeps_what_the_verdict_read(self) -> None:
        """KR-10: the symbols the reviewer named as checked — as identities of the check — and its
        verbatim grounds. A name the check does not hold is not an identity of it."""
        content = _content(_code(_verdict(answer=_code_answer(
            checked_symbols=["f", "unrelated_helper"],
            grounds=[{"source": "diff", "ref": "", "quote": "lines = [l for l in lines if l]"},
                     {"source": "code", "ref": "m.py:3", "quote": "def f(lines):"}],
        ))))
        assert content.checked_symbols == ("python_function/m.f",)
        assert content.grounds == (
            Ground("diff", "", "lines = [l for l in lines if l]"), Ground("code", "m.py:3", "def f(lines):"),
        )

    def test_a_position_the_reviewer_was_handed_is_changed_over_its_hash(self) -> None:
        [op] = _code(_verdict(position_hash="s1")).ops
        assert (op.op, op.claim_hash_read) == ("change", "s1")

    def test_a_description_that_no_longer_holds_is_marked_outdated_with_what_the_code_does(self) -> None:
        """R-KR-13: marked, never rewritten — the entry's words stay the author's."""
        content = _content(_code(_verdict(answer=_code_answer(
            still_holds="no", divergence="direct_contradiction", what="`f` keeps blank lines",
        ))))
        assert (content.diverges_since, content.divergence) == ("c9", "`f` keeps blank lines")
        assert (content.code_committed_at, content.written_at) == (NEWER_CODE, WRITTEN)
        assert is_outdated(content)

    def test_a_description_found_off_on_code_older_than_it_is_not_outdated(self) -> None:
        """Code older than the entry may lack work not committed then: it is said to diverge, and
        the order is kept for the reader — not marked outdated."""
        content = _content(_code(_verdict(
            answer=_code_answer(still_holds="no", divergence="promised_not_done", what="w"),
            checked_committed_at=OLDER_CODE,
        )))
        assert content.diverges_since == "c9" and not is_outdated(content)

    def test_a_decision_the_code_departs_from_keeps_its_position_and_is_never_outdated(self) -> None:
        """R-KR-14: the code diverges from the decision; the decision stands."""
        content = _content(_code(_verdict(answer=_code_answer(
            kind="decision", still_holds="no", divergence="direct_contradiction",
            what="format_rule cuts the body at 2 000 characters",
        ))))
        assert (content.kind, content.diverges_since, content.divergence) == (
            "decision", "c9", "format_rule cuts the body at 2 000 characters",
        )
        assert not is_outdated(content)

    def test_a_mark_without_words_still_says_what_kind_it_is(self) -> None:
        content = _content(_code(_verdict(answer=_code_answer(
            still_holds="no", divergence="promised_not_done", what="",
        ))))
        assert content.divergence == "promised_not_done"

    def test_a_measurement_keeps_its_date_and_is_never_marked_by_code(self) -> None:
        """R-KR-15 — even when the stored answer says it no longer holds."""
        plan = _code(_verdict(answer=_code_answer(
            kind="measurement", still_holds="no", divergence="direct_contradiction", what="now 1 s",
        )))
        [op] = plan.ops
        assert invalid_reason(op) == ""
        assert op.content is not None
        assert (op.content.measured_at, op.content.diverges_since, op.content.divergence) == (WRITTEN, "", "")


class TestAPairVerdict:
    def test_replaces_draws_the_newer_entry_s_position_onto_the_other_s(self) -> None:
        """Neither has a position on the line: the other entry gets one that checks no code, and the
        newer one's carries the relation to it (R-KR-25)."""
        plan = _pair_plan(_pair("replaces"))
        target, source = plan.ops
        assert plan.state == APPLICATION_APPLIED
        assert all(invalid_reason(op) == "" for op in plan.ops)
        assert (target.op, target.entry_fqn, target.entry_hash_read) == ("add", OTHER, "h-old")
        assert target.content is not None and target.content.kind == ""
        assert (source.op, source.entry_fqn, source.entry_hash_read) == ("add", ENTRY, "h1")
        assert [(s.claim_fqn, s.since_commit) for s in source.supersedes] == [
            (claim_fqn_for(PID, OTHER, LINE, "1"), "c9"),
        ]
        assert source.disputes == ()

    def test_replaced_by_is_drawn_from_the_other_entry(self) -> None:
        plan = _pair_plan(_pair("replaced_by"))
        target, source = plan.ops
        assert (target.entry_fqn, source.entry_fqn) == (ENTRY, OTHER)
        assert [s.claim_fqn for s in source.supersedes] == [claim_fqn_for(PID, ENTRY, LINE, "1")]

    @pytest.mark.parametrize("relation", ["replaces", "replaced_by"])
    def test_a_supersession_carries_the_reviewer_s_words(self, relation: str) -> None:
        """KR-41: what the reviewer said is superseded — `what`, which a supersession must carry
        (`_pair_problem`) — rides on the relation, as a dispute's words do. The verdict is the one
        the real `read_answer` accepts, not a dict written for this test."""
        what = "KR-37 replaces the KR-14 detail on checks_pending. The rest of KR-14 stands"
        item = KnowledgeReviewItem(
            request_fqn="p::claim-review/1", task=KNOWLEDGE_REVIEW_TASK_PAIR, entry_fqn=ENTRY,
            entry_title="new", entry_type="note", entry_written_at=WRITTEN, reasons=["similar_entry"],
            other_entry_fqn=OTHER, other_entry_title="old", other_entry_type="decision",
            other_written_at=WRITTEN,
        )
        reading = read_answer({ANSWER_KEY: [{
            "task": "1", "outcome": REVIEWED, "reason": "", "kind": "", "still_holds": "",
            "divergence": "", "relation": relation, "what": what, "checked_symbols": [],
            "grounds": [{"source": "other_entry", "ref": "", "quote": "checks_pending"}],
        }]}, [item])
        assert reading.problems == ()
        verdict = _verdict(
            task=KNOWLEDGE_REVIEW_TASK_PAIR, other_entry_fqn=OTHER, other_reviewed_hash="h-old",
            answer=dict(reading.verdicts["p::claim-review/1"]),
        )
        _, source = _pair_plan(verdict).ops
        target = OTHER if relation == "replaces" else ENTRY
        assert [(s.claim_fqn, s.wording) for s in source.supersedes] == [
            (claim_fqn_for(PID, target, LINE, "1"), what),
        ]

    def test_disputes_carries_the_reviewer_s_words_and_replaces_nothing(self) -> None:
        _, source = _pair_plan(_pair("disputes", "one says a day, the other an hour")).ops
        assert source.supersedes == ()
        assert [(d.claim_fqn, d.wording) for d in source.disputes] == [
            (claim_fqn_for(PID, OTHER, LINE, "1"), "one says a day, the other an hour"),
        ]

    def test_alongside_marks_nothing(self) -> None:
        plan = _pair_plan(_pair("alongside", ""))
        assert (plan.ops, plan.state, plan.cause) == ((), APPLICATION_APPLIED, CAUSE_NOTHING_TO_MARK)

    def test_a_target_the_line_reads_is_named_as_it_stands_and_not_written_again(self) -> None:
        held = _position(OTHER, line=BASE)
        [source] = _pair_plan(_pair("replaces"), {OTHER: held}).ops
        assert source.entry_fqn == ENTRY
        assert [s.claim_fqn for s in source.supersedes] == [held.fqn]

    def test_the_replacing_entry_s_own_position_is_changed_with_what_it_already_says(self) -> None:
        own = _position(ENTRY, diverges_since="c3", divergence="it truncates")
        [_, source] = _pair_plan(_pair("replaces"), {ENTRY: own}).ops
        assert (source.op, source.claim_hash_read) == ("change", own.state_hash)
        assert source.content is not None
        assert (source.content.kind, source.content.check, source.content.divergence) == (
            "decision", own.check, "it truncates",
        ), "a relation is added to the position; what review found before stays"

    def test_a_borrowed_position_is_copied_onto_this_line_never_changed_on_its_own(self) -> None:
        borrowed = _position(ENTRY, line=BASE)
        [_, source] = _pair_plan(_pair("replaces"), {ENTRY: borrowed}).ops
        assert (source.op, source.claim_hash_read) == ("add", "")
        assert source.content is not None and source.content.check == borrowed.check

    @pytest.mark.parametrize("line", [LINE, BASE], ids=["own", "borrowed"])
    def test_a_relation_keeps_what_the_code_verdict_under_it_read(self, line: str) -> None:
        """KR-10: a pair verdict reads no code. Writing the position again with its relation must not
        drop what the code verdict that set its check read — the pair's own grounds are about two
        entries, not about that code."""
        held = _position(
            ENTRY, line=line, checked_symbols=("python_function/m.g",),
            grounds=(Ground("code", "m.py", "def g"),), grounds_cut=True,
        )
        [_, source] = _pair_plan(_pair("replaces"), {ENTRY: held}).ops
        assert source.content is not None
        assert (source.content.checked_symbols, source.content.grounds, source.content.grounds_cut) == (
            ("python_function/m.g",), (Ground("code", "m.py", "def g"),), True,
        )

    @pytest.mark.parametrize("edited", [ENTRY, OTHER])
    def test_either_entry_edited_since_it_was_read_makes_the_verdict_stale(self, edited: str) -> None:
        entries = {**_BOTH_READABLE, edited: EntryNow("h-moved", WRITTEN, reviewable=True)}
        plan = _pair_plan(_pair("replaces"), entries=entries)
        assert (plan.ops, plan.state) == ((), APPLICATION_STALE)
        assert "R-KR-23" in plan.cause

    def test_an_other_entry_gone_from_delivery_is_refused(self) -> None:
        plan = _pair_plan(_pair("disputes"), entries={ENTRY: _BOTH_READABLE[ENTRY]})
        assert (plan.ops, plan.state) == ((), APPLICATION_REFUSED)


class TestWhatIsNotApplied:
    def test_an_entry_edited_since_the_reviewer_read_it_is_stale(self) -> None:
        plan = _code(entry=EntryNow("h2", WRITTEN, reviewable=True))
        assert (plan.ops, plan.state) == ((), APPLICATION_STALE)
        assert "R-KR-23" in plan.cause

    @pytest.mark.parametrize("entry", [None, EntryNow("h1", WRITTEN, reviewable=False)])
    def test_an_entry_gone_from_delivery_is_refused(self, entry: EntryNow | None) -> None:
        plan = plan_code_verdict(_verdict(), entry=entry, check=CHECK)
        assert (plan.ops, plan.state) == ((), APPLICATION_REFUSED)
        assert plan.cause
