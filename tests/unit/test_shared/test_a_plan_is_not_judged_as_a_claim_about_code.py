"""A program's entry reaches the knowledge reviewer with its status, and a plan is not marked outdated
(ADR-236, decision 13; RM-2.3).

A program's entry carries its status in exactly one `status-*` tag (ADR-236, decision 1), not in its
title — so the reviewer, which is shown a title and a body, must be given the tag. An entry whose status
says the work is not done (open, in progress, deferred, withdrawn) is a plan: what it names is not a
claim that the code does it now, and an answer that the code does not do it ("no") is refused before it
can mark the entry. A done entry is judged as before: whether what its closing note names still holds.

Before this, the only thing that told the reviewer "this is a plan" was a word in the title (RM-0.2), and
the reviewer marked plans outdated (defect f768a50c, KR-68).
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared import knowledge_review as kr
from ai_council_shared import program_status as ps
from ai_council_shared.agent_job_contract import (
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    KnowledgeReviewInput,
    KnowledgeReviewItem,
)

ENTRY = "p::knowledge/note/item"
OTHER = "p::knowledge/note/other"
CODE_REQUEST = "p::claim-review-request/code"
PAIR_REQUEST = "p::claim-review-request/pair"


def _code_item(status: str = "") -> KnowledgeReviewItem:
    return KnowledgeReviewItem(
        request_fqn=CODE_REQUEST, task=KNOWLEDGE_REVIEW_TASK_CODE, entry_fqn=ENTRY,
        entry_title="RM-9.9 · Make f add two", entry_type="note", reasons=["code_changed"], from_commit="c1",
        entry_program_status=status,
    )


def _pair_item(status: str = "", other_status: str = "") -> KnowledgeReviewItem:
    return KnowledgeReviewItem(
        request_fqn=PAIR_REQUEST, task=KNOWLEDGE_REVIEW_TASK_PAIR, entry_fqn=ENTRY,
        entry_title="RM-9.9 · Make f add two", entry_type="note", reasons=["similar_entry"],
        other_entry_fqn=OTHER, other_entry_title="f adds one", other_entry_type="note",
        entry_program_status=status, other_entry_program_status=other_status,
    )


def _prompt(*items: KnowledgeReviewItem) -> str:
    job = KnowledgeReviewInput(branch="main", commit="c9", items=list(items))
    material = {item.request_fqn: kr.TaskMaterial(body="`f` adds two", other_body="`f` adds one", diff="-a\n+b")
                for item in items}
    return kr.knowledge_review_prompt(job, material)


def _entry_lines(prompt: str) -> list[str]:
    """The lines that name a task's entries — where an entry's status is said, apart from the instruction."""
    return [line for line in prompt.splitlines() if line.startswith(("Entry: «", "Newer entry: «", "Other entry: «"))]


def _outdated(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    verdict: dict[str, Any] = {
        "task": "1", "outcome": kr.REVIEWED, "reason": "", "kind": "decision",
        "still_holds": kr.OUTDATED, "divergence": "promised_not_done", "relation": "",
        "what": "`f` still adds one", "checked_symbols": [],
        "grounds": [{"source": "diff", "ref": "", "quote": "+b"}],
    }
    verdict.update(overrides)
    return verdict


class TestTheStatusOfAProgramEntry:
    @pytest.mark.parametrize("kind", ["index", "stage", "item", "decision", "plan"])
    def test_a_program_entry_s_status_is_its_one_status_tag(self, kind: str) -> None:
        assert ps.program_status(["rm-program", f"rm-{kind}", "status-in-progress", "adr-236"]) == "in-progress"

    def test_a_defect_s_own_status_is_not_the_program_s(self) -> None:
        """An item can be a defect too (ADR-234): its two vocabularies are counted apart (RM-0.1)."""
        tags = ["df-program", "df-item", "defect", "defect-status-fixed", "status-open"]

        assert ps.program_status(tags) == "open"

    @pytest.mark.parametrize("tags", [
        ["rm-item", "status-open"],
        ["design-decision", "status-open"],
        ["rm-program", "status-open"],
        ["rm-program", "kr-item", "status-open"],
    ], ids=["no-program-tag", "kind-word-of-no-program", "no-kind", "kind-of-another-program"])
    def test_an_entry_that_is_not_a_program_s_has_no_program_status(self, tags: list[str]) -> None:
        assert ps.program_status(tags) == ""

    @pytest.mark.parametrize("tags", [
        ["rm-program", "rm-item"],
        ["rm-program", "rm-item", "status-open", "status-done"],
    ], ids=["none", "two"])
    def test_a_status_that_is_not_exactly_one_is_not_read(self, tags: list[str]) -> None:
        """Not one status is a defect of the entry RM-6 sets right — the reviewer is told nothing then,
        rather than one of two contradicting words."""
        assert ps.program_status(tags) == ""

    def test_the_plan_statuses_are_the_ones_adr_236_names(self) -> None:
        assert frozenset({"open", "in-progress", "deferred", "withdrawn"}) == ps.PLAN_STATUSES


class TestTheReviewerIsToldTheStatus:
    def test_an_open_item_reaches_the_reviewer_as_a_plan(self) -> None:
        [line] = _entry_lines(_prompt(_code_item("open")))

        assert "program status open — a plan" in line

    def test_a_done_item_reaches_the_reviewer_as_done(self) -> None:
        [line] = _entry_lines(_prompt(_code_item("done")))

        assert "program status done" in line
        assert "a plan" not in line

    def test_both_entries_of_a_pair_carry_their_status(self) -> None:
        newer, other = _entry_lines(_prompt(_pair_item("withdrawn", "done")))

        assert "program status withdrawn — a plan" in newer
        assert "program status done" in other

    def test_an_entry_of_no_program_reads_as_it_did(self) -> None:
        """No status, no words: what every other entry is told — and the prompt's fingerprint — stay."""
        lines = _entry_lines(_prompt(_code_item(), _pair_item()))

        assert len(lines) == 3
        assert not any("program status" in line for line in lines)


class TestAPlanIsNotMarkedOutdated:
    @pytest.mark.parametrize("status", ["open", "in-progress", "deferred", "withdrawn"])
    def test_no_on_a_plan_is_refused(self, status: str) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_outdated()]}, [_code_item(status)])

        assert reading.verdicts == {}
        assert reading.missing == (CODE_REQUEST,)
        assert any("is a plan" in problem and "not_checkable" in problem for problem in reading.problems)

    @pytest.mark.parametrize("kind", ["code_description", "decision"])
    def test_no_on_a_done_item_is_accepted(self, kind: str) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_outdated(kind=kind)]}, [_code_item("done")])

        assert set(reading.verdicts) == {CODE_REQUEST}

    def test_no_on_an_entry_of_no_program_is_accepted(self) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_outdated()]}, [_code_item()])

        assert set(reading.verdicts) == {CODE_REQUEST}

    @pytest.mark.parametrize("holds", [kr.HOLDS, kr.NOT_CHECKABLE])
    def test_a_plan_may_still_hold_or_be_not_checkable(self, holds: str) -> None:
        verdict = _outdated(still_holds=holds, divergence="", what="")

        reading = kr.read_answer({kr.ANSWER_KEY: [verdict]}, [_code_item("open")])

        assert set(reading.verdicts) == {CODE_REQUEST}

    def test_a_pair_about_a_plan_is_read_as_any_pair(self) -> None:
        """A pair says what one entry is to another; a plan may replace or be replaced like any entry."""
        verdict = {
            "task": "1", "outcome": kr.REVIEWED, "reason": "", "kind": "", "still_holds": "", "divergence": "",
            "relation": kr.REPLACES, "what": "the item restates the other", "checked_symbols": [],
            "grounds": [{"source": "other_entry", "ref": "", "quote": "`f` adds one"}],
        }

        reading = kr.read_answer({kr.ANSWER_KEY: [verdict]}, [_pair_item("open", "open")])

        assert set(reading.verdicts) == {PAIR_REQUEST}
