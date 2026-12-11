"""The knowledge reviewer's task and the reading of its answer (ADR-195, KC-2.19).

The reviewer is never asked whether everything an entry says is true (KC-D7). It is given a TASK —
a reason and the evidence for it — and answers that task's one question (R-KR-50): a code task asks
whether the entry still holds at the line's code, with the diff of what changed as its evidence
(R-KR-08); a pair task asks what a newer entry is to an older one, with both texts as evidence
(R-KR-43). "The code does more than the entry says" is not outdated (R-KR-10). The answer is read
task by task: what each form must fill is judged here, and a task left without an accepted verdict
is named by its number, so a correction can ask for exactly it.

The marks a verdict sets are the ONLY thing the applier and the second opinion read off it
(`marks_of`, R-KR-48): an entry is marked, never rewritten.

Whether the reviewer answers WELL is measured on KC-2.6's known-answer set — these tests pin what it
is told and how its answer is read, not how good it is.
"""

from __future__ import annotations

import hashlib
import json
from types import MappingProxyType
from typing import Any, get_args
from unittest.mock import patch

import pytest
from ai_council_shared import knowledge_review as kr
from ai_council_shared.agent_job_contract import (
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    TIER_AGENT,
    TIER_SHORT,
    KnowledgeReviewInput,
    KnowledgeReviewItem,
    KnowledgeReviewSymbol,
)
from ai_council_shared.revision_conflict_review import REASON_REVISION_CONFLICT
from graph_service.domain import claims

pytestmark = pytest.mark.requirement("R-KR-08", "R-KR-09", "R-KR-10", "R-KR-43", "R-KR-48", "R-KR-50")

ENTRY = "p::knowledge/note/x"
OTHER = "p::knowledge/note/y"
CODE_REQUEST = "p::claim-review-request/code"
PAIR_REQUEST = "p::claim-review-request/pair"
DIFF = "--- a/m.py\n+++ b/m.py\n@@ -3 +3 @@\n-    return x + 1\n+    return x + 2"


def _code_item(**overrides: Any) -> KnowledgeReviewItem:  # noqa: ANN401
    item = KnowledgeReviewItem(
        request_fqn=CODE_REQUEST, task=KNOWLEDGE_REVIEW_TASK_CODE, entry_fqn=ENTRY,
        entry_title="x title", entry_type="note", entry_written_at="2026-10-01T10:00:00+00:00",
        reasons=["code_changed"], affected_patterns=["m.py"], from_commit="c1",
        symbols=[
            KnowledgeReviewSymbol(
                identity="python_function/m.f", name="f", kind="Function", file_path="m.py",
                start_line=3, end_line=9, fingerprint_now="b", fingerprint_checked="a",
            ),
            KnowledgeReviewSymbol(
                identity="python_function/m.g", name="g", kind="Function", file_path="m.py",
                start_line=11, end_line=12, fingerprint_now="c", fingerprint_checked="c",
            ),
        ],
        symbols_total=4,
    )
    for key, value in overrides.items():
        setattr(item, key, value)
    return item


def _pair_item(**overrides: Any) -> KnowledgeReviewItem:  # noqa: ANN401
    item = KnowledgeReviewItem(
        request_fqn=PAIR_REQUEST, task=KNOWLEDGE_REVIEW_TASK_PAIR, entry_fqn=OTHER,
        entry_title="y title", entry_type="decision", entry_written_at="2026-10-05T10:00:00+00:00",
        reasons=["similar_entry"], other_entry_fqn=ENTRY, other_entry_title="x title",
        other_entry_type="note", other_written_at="2026-10-01T10:00:00+00:00",
    )
    for key, value in overrides.items():
        setattr(item, key, value)
    return item


def _job(*items: KnowledgeReviewItem) -> KnowledgeReviewInput:
    return KnowledgeReviewInput(
        branch="feat", commit="c9", items=list(items or (_code_item(), _pair_item())), language="Russian",
    )


def _material() -> dict[str, kr.TaskMaterial]:
    return {
        CODE_REQUEST: kr.TaskMaterial(body="`f` adds one", diff=DIFF),
        PAIR_REQUEST: kr.TaskMaterial(body="`f` adds two now", other_body="`f` adds one"),
    }


def _code(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    verdict: dict[str, Any] = {
        "task": "1", "outcome": kr.REVIEWED, "reason": "", "kind": "code_description",
        "still_holds": kr.OUTDATED, "divergence": "direct_contradiction",
        "relation": "", "what": "`f` adds two", "checked_symbols": ["python_function/m.f"],
        "grounds": [{"source": "diff", "ref": "", "quote": "+    return x + 2"}],
    }
    verdict.update(overrides)
    return verdict


def _pair(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    verdict: dict[str, Any] = {
        "task": "2", "outcome": kr.REVIEWED, "reason": "", "kind": "", "still_holds": "",
        "divergence": "", "relation": kr.REPLACES, "what": "y says two, x says one",
        "checked_symbols": [],
        "grounds": [{"source": "other_entry", "ref": "", "quote": "`f` adds one"}],
    }
    verdict.update(overrides)
    return verdict


class TestTheQuestion:
    def test_it_asks_the_task_s_one_question_not_whether_the_entry_is_true(self) -> None:
        text = kr.KNOWLEDGE_REVIEW_INSTRUCTION

        assert "Each task below asks ONE question about one entry" in text
        assert "Answer that question — not whether everything the entry says is true." in text
        assert "does what the entry says still hold at the code of this checkout?" in text
        assert "what is the newer entry to the other one?" in text

    def test_more_code_than_the_entry_mentions_is_not_outdated(self) -> None:
        assert 'MORE code than the entry mentions is NOT "no"' in kr.KNOWLEDGE_REVIEW_INSTRUCTION

    def test_a_decision_stands_where_the_code_departs_from_it(self) -> None:
        assert (
            'For a decision, "no" records that the code departs from the decision; the decision '
            "itself stands." in kr.KNOWLEDGE_REVIEW_INSTRUCTION
        )

    def test_it_is_told_its_answer_marks_and_never_rewrites(self) -> None:
        assert "What you answer marks the entry for its readers and never changes its text." in (
            kr.KNOWLEDGE_REVIEW_INSTRUCTION
        )


class TestThePrompt:
    def test_a_code_task_carries_the_diff_and_what_changed_in_it(self) -> None:
        prompt = kr.knowledge_review_prompt(_job(), _material())

        for told in (
            "## Task 1 — code task",
            "Entry: «x title» — address p::knowledge/note/x (type note, written 2026-10-01)",
            "Asked because: the code it was checked on changed on this line.",
            "Last checked at commit c1; this checkout is the line now.",
            "  - Function `f` — m.py:3-9 (its code changed)",
            "Also bound to, unchanged: `g` … and 2 more — find them with the tools",
            "Anchors written by its author (patterns matched against entity names, not paths — a "
            "repository name may be their first segment): m.py",
            f"<diff>\n{DIFF}\n</diff>",
            "<entry>\n`f` adds one\n</entry>",
            "branch `feat` at commit c9",
            "in Russian",
        ):
            assert told in prompt, told

    def test_a_pair_task_carries_both_entries_whole(self) -> None:
        prompt = kr.knowledge_review_prompt(_job(), _material())

        for told in (
            "## Task 2 — pair task",
            "Newer entry: «y title» — address p::knowledge/note/y (type decision, written 2026-10-05)",
            "Other entry: «x title» — address p::knowledge/note/x (type note, written 2026-10-01)",
            "Asked because: a newer entry resembles another entry of this line.",
            "<entry>\n`f` adds two now\n</entry>",
            "<other_entry>\n`f` adds one\n</other_entry>",
        ):
            assert told in prompt, told
        pair_block = prompt.split("## Task 2 — pair task", 1)[1]
        assert "<diff>" not in pair_block

    def test_a_task_without_its_texts_is_not_asked_and_the_rest_keep_their_numbers(self) -> None:
        prompt = kr.knowledge_review_prompt(_job(), {PAIR_REQUEST: _material()[PAIR_REQUEST]})

        assert "## Task 1 — pair task" in prompt
        assert "— code task" not in prompt and CODE_REQUEST not in prompt
        assert "# 1 task. Answer every one, by its number." in prompt

    def test_a_code_task_without_a_diff_says_so_and_why(self) -> None:
        item = _code_item(evidence_note="the commit it was checked on is not in this clone")
        prompt = kr.knowledge_review_prompt(_job(item), {CODE_REQUEST: kr.TaskMaterial(body="b")})

        assert "About the diff: the commit it was checked on is not in this clone" in prompt
        assert "<diff>\n(no diff — see above)\n</diff>" in prompt


PROJECT = "a1000000-0000-4000-8000-000000000001"


class TestWhatTheReviewerIsToldAboutItsOwnSituation:
    """Where it stands and what it has, said before it learns it by refusal.

    Measured on the Agent impediments journal of the live install, 2026-10-16 — the newest 100
    rows of that page: 22 were ``list_knowledge``/``grep_code`` answering "No project specified"
    with every project the owner can see (the reviewer's token IS the owner's identity, and the
    prompt named no project), 43 were refusals of tools this job never grants — 32 for a ticket
    tool, 5 for a shell, and a handful of others — and 16 were a reviewer opening an anchor as if
    it were a path in the checkout. None of them is the model's mistake: it was told "the
    ai-council tools" and nothing else about the world it runs in. Every refusal costs a full
    re-ask of the model, which is the whole reason this block exists.
    """

    def _project_job(self) -> KnowledgeReviewInput:
        return KnowledgeReviewInput(
            project_id=PROJECT, branch="feat", commit="c9", items=[_code_item()],
            language="Russian",
        )

    def test_it_is_told_which_project_it_reviews_and_to_name_it_every_time(self) -> None:
        prompt = kr.knowledge_review_prompt(
            self._project_job(), {CODE_REQUEST: _material()[CODE_REQUEST]},
        )

        assert f"`{PROJECT}`" in prompt
        assert "pass it as `project`" in prompt

    def test_the_tools_it_is_told_about_are_the_ones_its_job_grants(self) -> None:
        prompt = kr.knowledge_review_prompt(_job(), _material())

        for builtin in kr.KNOWLEDGE_REVIEW_BUILTIN_TOOLS:
            assert f"`{builtin}`" in prompt, builtin
        granted = kr.KNOWLEDGE_REVIEW_ALLOWED_TOOLS.split(",")
        for tool in (t for t in granted if t.startswith("mcp__")):
            assert f"`{tool}`" in prompt, tool

    def test_a_council_tool_is_named_as_it_is_called_and_said_to_be_loadable(self) -> None:
        """The CLI keeps a long MCP tool list out of the model's upfront tools: the model sees the
        names only after it asks ``ToolSearch``. Told the BARE names (`search_code`), a reviewer
        called them bare and was answered "No such tool available" — 10 calls in 4 transcripts of
        1 339 in the week to 2026-10-23; one tried `search_code` four times, then ToolSearch, then
        `mcp__ai-council__grep_code`. The name a model can call is the one it must read."""
        prompt = kr.knowledge_review_prompt(_job(), _material())

        for tool in kr.KNOWLEDGE_REVIEW_MCP_TOOLS:
            assert f"`{tool}`" not in prompt, f"the bare `{tool}` is not a tool the CLI has"
        assert "ToolSearch" in prompt
        assert "select:mcp__ai-council__" in prompt

    def test_it_is_told_what_it_does_not_have(self) -> None:
        prompt = kr.knowledge_review_prompt(_job(), _material())

        assert "Nothing else is granted" in prompt
        assert "no shell" in prompt

    def test_the_shell_sentence_follows_the_allowlist_not_the_author(self) -> None:
        """The negative half is derived too.

        It read "no ticket tool" until 2026-10-18, when the tracker WAS granted: a sentence naming
        a missing tool goes stale the moment that tool arrives, and nothing fails. So the shell
        clause is emitted only while Bash is genuinely absent — proved here by granting it.
        """
        granted = f"{kr.KNOWLEDGE_REVIEW_ALLOWED_TOOLS},Bash"
        with patch.object(kr, "KNOWLEDGE_REVIEW_ALLOWED_TOOLS", granted):
            prompt = kr.knowledge_review_prompt(_job(), _material())

        assert "no shell" not in prompt

    def test_the_reviewer_can_open_the_ticket_an_entry_speaks_of(self) -> None:
        """The evidence is still the code; the ticket is CONTEXT a person asked us to hand over."""
        for tool in ("get_ticket", "find_tickets_for"):
            assert tool in kr.KNOWLEDGE_REVIEW_MCP_TOOLS, tool
            assert tool in kr.KNOWLEDGE_REVIEW_ALLOWED_TOOLS

    def test_a_job_with_no_project_says_nothing_about_one(self) -> None:
        """The prompt's fingerprint is rendered from such a job: it must not invent a project."""
        assert "pass it as `project`" not in kr.knowledge_review_prompt(_job(), _material())

    def test_an_anchor_is_named_as_a_pattern_a_repository_name_may_open(self) -> None:
        """``keycloak/services/...`` is a pattern over entity names, and the reviewer opened it
        as a path 16 times — the checkout root is the repository itself."""
        anchored = _code_item(affected_patterns=["keycloak/services/src/main/java/A.java"])
        prompt = kr.knowledge_review_prompt(
            _job(anchored), {CODE_REQUEST: _material()[CODE_REQUEST]},
        )

        assert "patterns matched against entity names, not paths" in prompt
        assert "keycloak/services/src/main/java/A.java" in prompt


@pytest.mark.requirement("R-KR-07")
class TestTheOldBase:
    """KC-3.1: an entry no review has checked is asked about against the code as it is — a code task
    with no diff, which says so instead of pretending a change happened. The note itself is the
    orchestrator's, by reason (`EVIDENCE_*`, KR-15); here it is a stand-in the prompt must print."""

    #: What the run says for a first check — the orchestrator owns the phrase (`evidence_note`).
    NOTE = "This is the first check of the entry against the code: there is no earlier verdict to diff from."

    def _old_base_item(self) -> KnowledgeReviewItem:
        item = _code_item(reasons=[kr.REASON_OLD_BASE], evidence_note=self.NOTE)
        for symbol in item.symbols:
            symbol.fingerprint_now = symbol.fingerprint_checked
        return item

    def test_an_old_base_task_says_nobody_checked_it_and_carries_no_diff(self) -> None:
        prompt = kr.knowledge_review_prompt(
            _job(self._old_base_item()), {CODE_REQUEST: kr.TaskMaterial(body="`f` adds one")},
        )

        for told in (
            "## Task 1 — code task",
            "Asked because: nobody has checked this entry against the code yet, and agents are handed it"
            " — say whether it holds at the code of this checkout.",
            "Nobody has checked it against code before; this checkout is the line now.",
            "Bound to: `f`, `g` … and 2 more — find them with the tools",
            f"About the diff: {self.NOTE}",
            "<diff>\n(no diff — see above)\n</diff>",
            "<entry>\n`f` adds one\n</entry>",
        ):
            assert told in prompt, told
        for not_told in ("Last checked at commit", "What changed:", "Also bound to, unchanged"):
            assert not_told not in prompt, not_told

    def test_the_instruction_tells_both_kinds_of_code_task(self) -> None:
        instruction = kr.KNOWLEDGE_REVIEW_INSTRUCTION.replace("\n", " ")
        assert "nobody has checked the entry against code yet, and there is no diff" in instruction
        assert "you are given the diff of what changed" in instruction
        assert "The question is the same: does what the entry says still hold" in instruction

    def test_only_a_task_raised_by_the_old_base_alone_is_one(self) -> None:
        """A request the old base and a change both found is about the change: it has a diff."""
        assert kr.is_old_base([kr.REASON_OLD_BASE])
        assert not kr.is_old_base([kr.REASON_OLD_BASE, "code_changed"])
        assert not kr.is_old_base([])

    def test_an_entry_that_withdraws_its_beginning_far_below_reaches_the_reviewer_whole(self) -> None:
        """KC-3.1's done-criterion: an entry that cancels its own opening below any cut is read
        whole, so the verdict can follow the amendment, not the opening it withdrew."""
        opening = "`f` adds one, and every caller relies on it.\n"
        withdrawal = "\n## AMENDMENT 2026-10-01: the opening is withdrawn — `f` adds two since c7.\n"
        body = opening + "context. " * 4_000 + withdrawal
        prompt = kr.knowledge_review_prompt(
            _job(self._old_base_item()), {CODE_REQUEST: kr.TaskMaterial(body=body)},
        )

        assert f"<entry>\n{body}\n</entry>" in prompt


class TestTheSchema:
    def test_every_object_is_closed_and_every_field_required(self) -> None:
        def walk(node: Any) -> None:  # noqa: ANN401
            if isinstance(node, dict):
                if node.get("type") == "object":
                    assert node["additionalProperties"] is False
                    assert set(node["required"]) == set(node["properties"])
                for child in node.values():
                    walk(child)
            elif isinstance(node, list):
                for child in node:
                    walk(child)

        walk(kr.knowledge_review_output_schema())

    def test_the_closed_sets_are_the_module_s_own(self) -> None:
        verdict = kr.knowledge_review_output_schema()["properties"][kr.ANSWER_KEY]["items"]
        props = verdict["properties"]

        assert props["outcome"]["enum"] == list(kr.TASK_OUTCOMES)
        assert props["kind"]["enum"] == ["", *kr.CLAIM_KINDS]
        assert props["still_holds"]["enum"] == ["", *kr.STILL_HOLDS]
        assert props["divergence"]["enum"] == ["", *kr.DIVERGENCES]
        assert props["relation"]["enum"] == ["", *kr.PAIR_RELATIONS]
        assert props["what"]["maxLength"] == kr.MARK_WORDS_LIMIT
        assert props["grounds"]["items"]["properties"]["source"]["enum"] == list(kr.GROUND_SOURCES)

    def test_the_kinds_and_the_limit_are_the_ones_a_mark_is_stored_with(self) -> None:
        """Two services that do not import each other: the store's vocabulary is read, not copied."""
        assert get_args(claims.ClaimKind) == kr.CLAIM_KINDS
        assert kr.MARK_WORDS_LIMIT == claims.MARK_WORDS_LIMIT


class TestReadingTheAnswer:
    def test_a_complete_answer_is_read_by_request(self) -> None:
        reading = kr.read_answer(
            {kr.ANSWER_KEY: [_code(), _pair()], kr.SEARCH_FAILURES_KEY: []},
            [_code_item(), _pair_item()],
        )

        assert (set(reading.verdicts), reading.problem) == ({CODE_REQUEST, PAIR_REQUEST}, None)

    def test_a_task_left_unanswered_is_named_by_its_number(self) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_code()]}, [_code_item(), _pair_item()])

        assert reading.missing == (PAIR_REQUEST,)
        assert reading.problem is not None and "no accepted verdict for: task 2" in reading.problem

    @pytest.mark.parametrize(("change", "why"), [
        ({"relation": kr.REPLACES}, "a code task has no `relation`"),
        ({"kind": ""}, "names the entry's kind"),
        ({"still_holds": ""}, "answers `still_holds` with one of"),
        ({"kind": "measurement"}, "a measurement is not checked against code"),
        ({"divergence": ""}, "promised_not_done or direct_contradiction"),
        ({"still_holds": kr.HOLDS}, "a divergence belongs only to an entry that no longer holds"),
        ({"what": "  "}, "says in `what` what the code does now"),
        ({"what": "x" * 401}, "longer than 400"),
        ({"grounds": [{"source": "diff", "ref": "", "quote": "  "}]}, "at least one verbatim quote"),
        ({"grounds": [{"source": "other_entry", "ref": "", "quote": "q"}]},
         "a code task's grounds come from"),
        ({"outcome": "skipped"}, "outcome must be one of"),
    ], ids=[
        "relation", "no-kind", "no-answer", "measurement-outdated", "no-divergence",
        "divergence-on-holds", "no-what", "long-what", "no-quote", "pair-source", "unknown-outcome",
    ])
    def test_a_code_verdict_missing_what_its_form_must_carry_is_refused(
        self, change: dict[str, Any], why: str,
    ) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_code(**change)]}, [_code_item()])

        assert reading.verdicts == {}
        assert reading.missing == (CODE_REQUEST,)
        assert any(why in problem for problem in reading.problems), reading.problems

    @pytest.mark.parametrize(("change", "why"), [
        ({"kind": "decision"}, "a pair task answers only `relation` and `what`"),
        ({"still_holds": kr.HOLDS}, "a pair task answers only `relation` and `what`"),
        ({"relation": ""}, "answers `relation` with one of"),
        ({"what": ""}, "says in `what` what differs between the two"),
        ({"grounds": [{"source": "diff", "ref": "", "quote": "q"}]}, "a pair task's grounds come from"),
    ], ids=["kind", "still-holds", "no-relation", "no-what", "diff-source"])
    def test_a_pair_verdict_missing_what_its_form_must_carry_is_refused(
        self, change: dict[str, Any], why: str,
    ) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_pair(task="1", **change)]}, [_pair_item()])

        assert reading.verdicts == {}
        assert any(why in problem for problem in reading.problems), reading.problems

    def test_alongside_needs_no_words_and_holds_needs_no_divergence(self) -> None:
        reading = kr.read_answer(
            {kr.ANSWER_KEY: [
                _code(still_holds=kr.HOLDS, divergence="", what=""),
                _pair(relation=kr.ALONGSIDE, what=""),
            ]},
            [_code_item(), _pair_item()],
        )

        assert reading.problem is None

    def test_could_not_review_needs_its_reason_and_nothing_else(self) -> None:
        empty = {"kind": "", "still_holds": "", "divergence": "", "what": "", "grounds": []}
        silent = kr.read_answer(
            {kr.ANSWER_KEY: [_code(outcome=kr.COULD_NOT_REVIEW, reason="", **empty)]}, [_code_item()],
        )
        said = kr.read_answer(
            {kr.ANSWER_KEY: [_code(outcome=kr.COULD_NOT_REVIEW, reason="not in tree", **empty)]},
            [_code_item()],
        )

        assert silent.verdicts == {} and said.problem is None

    def test_a_task_nobody_set_and_a_second_answer_are_refused(self) -> None:
        reading = kr.read_answer(
            {kr.ANSWER_KEY: [_code(), _code(), _code(task="7")]}, [_code_item()],
        )

        assert list(reading.verdicts) == [CODE_REQUEST]
        assert any("task 1 was answered twice" in p for p in reading.problems)
        assert any("task 7 is not a task you were given" in p for p in reading.problems)

    @pytest.mark.parametrize("written", ["1", "Task 1", "task 1", "Task #1", " task1 "])
    def test_a_task_is_read_by_its_number_whatever_word_the_reviewer_put_before_it(self, written: str) -> None:
        """Measured 2026-10-12: 15 requests lost their whole batch because the reviewer echoed the
        prompt's own heading «## Task 1» into `task`. The number decides; the word is the heading."""
        reading = kr.read_answer({kr.ANSWER_KEY: [_code(task=written)]}, [_code_item()])

        assert (list(reading.verdicts), reading.problem) == ([CODE_REQUEST], None)

    @pytest.mark.parametrize("written", [
        "Task 1 — pair: forge/ticketing/docsource adapters map vs ui map",
        "Task 1 — forge/ticketing/docsource map note vs resolver.py refactor",
        "1: the nginx entry",
        "task #1 – the decision on ports",
    ])
    def test_a_task_s_number_with_the_reviewer_s_own_label_after_it_is_its_number(
        self, written: str,
    ) -> None:
        """The host worker's log, 2026-10-22/23: three short calls wrote «Task 1 — pair: X vs Y»
        into `task`, every task of the batch was refused and asked again — a model call each, for a
        label. The number still decides: a label after a dash or a colon names the task, it does not
        change which one it is. The first two are written exactly as the log shows them."""
        reading = kr.read_answer({kr.ANSWER_KEY: [_code(task=written)]}, [_code_item()])

        assert (list(reading.verdicts), reading.problem) == ([CODE_REQUEST], None)

    @pytest.mark.parametrize("written", ["Task 7", "one", "1a", "Task 1 and 2", "1 - 2", "Task 1 — 2"])
    def test_anything_but_a_task_s_number_is_still_refused(self, written: str) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_code(task=written)]}, [_code_item()])

        assert reading.verdicts == {}
        assert any("is not a task you were given" in p for p in reading.problems)

    def test_the_correction_says_the_number_goes_alone(self) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_code(task="Task 7")]}, [_code_item()])

        assert reading.problem is not None and '"1", not "Task 1"' in reading.problem

    @pytest.mark.requirement("R-KR-12")
    def test_the_searches_that_failed_the_reviewer_are_read(self) -> None:
        reading = kr.read_answer({
            kr.ANSWER_KEY: [_code()],
            kr.SEARCH_FAILURES_KEY: [
                {"tool": "search_code", "query": "parse_x", "why": "empty, found by grep"},
                {"tool": "", "query": "q", "why": "nameless — not a report"},
            ],
        }, [_code_item()])

        assert reading.search_failures == (
            {"tool": "search_code", "query": "parse_x", "why": "empty, found by grep"},
        )

    def test_anything_but_an_object_answers_nothing(self) -> None:
        reading = kr.read_answer(None, [_code_item()])

        assert (reading.verdicts, reading.missing) == ({}, (CODE_REQUEST,))

    def test_an_ungrounded_verdict_is_taken_back_and_named_by_its_task(self) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_code(), _pair()]}, [_code_item(), _pair_item()])
        unfound = kr.UnfoundGround(source="diff", ref="", quote="return y", why="not there")

        taken = kr.without_ungrounded(reading, {CODE_REQUEST: [unfound]})

        assert set(taken.verdicts) == {PAIR_REQUEST}
        assert taken.missing == (CODE_REQUEST,)
        assert taken.problem is not None and "task 1: its grounds are not in their sources" in taken.problem


class TestAnAlongsidePairNeedsNoQuote:
    """KR-58: a pair answered `alongside` marks nothing (`CAUSE_NOTHING_TO_MARK`), so a quote under it
    proves nothing and nobody reads it — while its absence cost a whole re-ask: 807 of the 857 pair
    tasks sent back in 2026-11-05…11-19 were `alongside` with `grounds: []`, and all 807 came back
    `alongside` with a quote added. Every other verdict still rests on at least one quote, and a
    ground an `alongside` does give is judged as any other."""

    @pytest.mark.parametrize("tier", [TIER_SHORT, TIER_AGENT])
    @pytest.mark.parametrize("grounds", [
        [], [{"source": "entry", "ref": "", "quote": "  "}],
    ], ids=["no-grounds", "an-empty-quote"])
    def test_an_alongside_pair_without_a_quote_is_accepted_on_either_tier(
        self, tier: str, grounds: list[dict[str, str]],
    ) -> None:
        verdict = _pair(task="1", relation=kr.ALONGSIDE, what="", grounds=grounds)

        reading = kr.read_answer({kr.ANSWER_KEY: [verdict]}, [_pair_item()], tier)

        assert (reading.verdicts, reading.problem) == ({PAIR_REQUEST: verdict}, None)

    @pytest.mark.parametrize("relation", [kr.REPLACES, kr.REPLACED_BY, kr.DISPUTES])
    def test_a_pair_verdict_that_marks_something_still_rests_on_a_quote(self, relation: str) -> None:
        reading = kr.read_answer(
            {kr.ANSWER_KEY: [_pair(task="1", relation=relation, grounds=[])]}, [_pair_item()], TIER_SHORT,
        )

        assert reading.verdicts == {}
        assert reading.problems == ("task 1: an answer rests on at least one verbatim quote in `grounds`",)

    @pytest.mark.parametrize("change", [
        {"still_holds": kr.HOLDS, "divergence": "", "what": ""},
        {"still_holds": kr.NOT_CHECKABLE, "divergence": "", "what": ""},
        {},
    ], ids=["holds", "not-checkable", "outdated"])
    def test_a_code_verdict_still_rests_on_a_quote_even_when_it_marks_nothing(
        self, change: dict[str, Any],
    ) -> None:
        reading = kr.read_answer({kr.ANSWER_KEY: [_code(grounds=[], **change)]}, [_code_item()], TIER_SHORT)

        assert reading.verdicts == {}
        assert reading.problems == ("task 1: an answer rests on at least one verbatim quote in `grounds`",)

    @pytest.mark.parametrize(("tier", "source"), [
        (TIER_AGENT, "diff"), (TIER_SHORT, "diff"), (TIER_SHORT, "related_entry"),
    ])
    def test_a_ground_an_alongside_gives_from_a_source_its_task_lacks_is_refused(
        self, tier: str, source: str,
    ) -> None:
        ground = {"source": source, "ref": "", "quote": "q"}
        verdict = _pair(task="1", relation=kr.ALONGSIDE, what="", grounds=[ground])

        reading = kr.read_answer({kr.ANSWER_KEY: [verdict]}, [_pair_item()], tier)

        assert reading.verdicts == {}
        assert any("a pair task's grounds come from" in p for p in reading.problems), reading.problems

    async def test_a_quote_an_alongside_gives_is_looked_up_like_any_other(self) -> None:
        quote = "`f` adds three"
        ground = {"source": "other_entry", "ref": "", "quote": quote}
        verdict = _pair(relation=kr.ALONGSIDE, what="", grounds=[ground])

        async def read(source: str, ref: str) -> kr.GroundSource:  # noqa: ARG001
            return kr.GroundSource(text="`f` adds one")

        unfound = await kr.unfound_grounds(verdict, read)

        assert [(g.source, g.quote) for g in unfound] == [("other_entry", quote)]


def _stored(verdict: dict[str, Any], item: KnowledgeReviewItem) -> str:
    return kr.verdict_json(verdict, item)


class TestTheMarksAVerdictSets:
    def test_a_stored_verdict_names_its_form_and_its_entries(self) -> None:
        code = json.loads(_stored(_code(), _code_item()))
        pair = json.loads(_stored(_pair(), _pair_item()))

        assert (code["form"], code["entry_fqn"], code["other_entry_fqn"]) == ("code", ENTRY, "")
        assert (pair["form"], pair["entry_fqn"], pair["other_entry_fqn"]) == ("pair", OTHER, ENTRY)

    @pytest.mark.parametrize(("change", "marks"), [
        ({}, {kr.MARK_OUTDATED}),
        ({"kind": "decision"}, {kr.MARK_CODE_DIVERGES}),
        ({"kind": "measurement", "still_holds": kr.NOT_CHECKABLE, "divergence": ""}, set()),
        ({"still_holds": kr.HOLDS, "divergence": ""}, set()),
        ({"outcome": kr.COULD_NOT_REVIEW}, set()),
    ], ids=["description-outdated", "decision-diverges", "measurement", "holds", "could-not"])
    def test_a_code_verdict_marks_only_an_entry_that_no_longer_holds(
        self, change: dict[str, Any], marks: set[str],
    ) -> None:
        assert kr.marks_of(_stored(_code(**change), _code_item())) == marks

    @pytest.mark.parametrize(("relation", "marks"), [
        (kr.REPLACES, {"supersedes knowledge/note/x"}),
        (kr.REPLACED_BY, {"superseded_by knowledge/note/x"}),
        (kr.DISPUTES, {"disputes knowledge/note/x"}),
        (kr.ALONGSIDE, set()),
    ])
    def test_a_pair_verdict_marks_by_the_other_entry_s_address(
        self, relation: str, marks: set[str],
    ) -> None:
        """"Replaces A" and "replaces B" are different marks — a second opinion naming the other
        entry disagrees."""
        assert kr.marks_of(_stored(_pair(relation=relation), _pair_item())) == marks

    def test_a_verdict_of_the_withdrawn_open_review_marks_nothing(self) -> None:
        old = json.dumps({
            "entry_fqn": ENTRY, "outcome": kr.REVIEWED,
            "position": {"text": "t", "kind": "code_description"},
            "code_check": {"verdict": "diverges", "divergence": "direct_contradiction", "what": "w"},
            "relations": [{"target_fqn": OTHER, "relation": "supersedes", "grounds": "g"}],
        })

        assert not kr.is_task_verdict(kr.stored_verdict(old))
        assert kr.marks_of(old) == frozenset()

    def test_what_a_verdict_calls_replaced_is_its_replacement_marks(self) -> None:
        assert kr.replacement_actions(_stored(_pair(), _pair_item())) == {
            kr.replacement_action(kr.MARK_SUPERSEDES, ENTRY),
        }
        assert kr.replacement_actions(_stored(_pair(relation=kr.DISPUTES), _pair_item())) == frozenset()
        assert kr.replacement_actions(_stored(_code(), _code_item())) == frozenset()


#: The short call's prompt for a run of pairs alone, as `HEAD` rendered it before KR-65 moved the code
#: tasks to the agent: sha256 of `knowledge_review_short_prompt(_job(_pair_item()), _pair_material())`,
#: taken 2026-11-24T05:49:44Z. The route changed WHO is asked about a code task, never what a pair is told.
PAIRS_ONLY_SHORT_PROMPT_SHA256 = "0725cfa8b3a14d6123a90b08d8503d479a5f3bcdc0ed942ab6f46ebc8907a22b"


def _pair_material() -> dict[str, kr.TaskMaterial]:
    return {PAIR_REQUEST: _material()[PAIR_REQUEST]}


@pytest.mark.requirement("R-KR-50")
class TestTheRoute:
    """Which tier answers a task is decided by its KIND, in one place (KR-65): a pair is the short call's,
    a code task the agent's. KR-60 measured the two tiers against the agent alone on the same 40 runs —
    R = D / L = 0.678 [0.630; 0.728] — and the short call did not pay for itself even where it settled
    everything (`knowledge/note/ccce98955cc34b3384e3dddf2731af66`)."""

    def test_a_pair_is_the_short_call_s_and_a_code_task_the_agent_s(self) -> None:
        assert kr.tier_of(KNOWLEDGE_REVIEW_TASK_PAIR) == TIER_SHORT
        assert kr.tier_of(KNOWLEDGE_REVIEW_TASK_CODE) == TIER_AGENT
        assert dict(kr.TIER_OF_TASK) == {
            KNOWLEDGE_REVIEW_TASK_PAIR: TIER_SHORT, KNOWLEDGE_REVIEW_TASK_CODE: TIER_AGENT,
        }

    def test_a_task_of_no_known_kind_is_a_code_task_as_its_form_is_read(self) -> None:
        assert kr.tier_of("") == TIER_AGENT

    def test_the_short_call_s_prompt_has_no_code_task_to_render(self) -> None:
        """The code block of the short prompt is gone with the route: a code task handed to it is a
        caller's error, said so, never a prompt rendered without the bodies it once carried."""
        with pytest.raises(ValueError, match="short call answers pair tasks only"):
            kr.knowledge_review_short_prompt(_job(), _material())

    def test_a_run_of_pairs_alone_is_told_exactly_what_it_was_told_before_the_route_moved(self) -> None:
        prompt = kr.knowledge_review_short_prompt(_job(_pair_item()), _pair_material())

        assert hashlib.sha256(prompt.encode()).hexdigest() == PAIRS_ONLY_SHORT_PROMPT_SHA256

    def test_the_fingerprint_moves_with_the_route(self) -> None:
        """A measurement describes whoever answers a task: send the pairs to the agent too, and the
        reviewer a measurement was made of is another one."""
        kr.knowledge_review_prompt_identity.cache_clear()
        was = kr.knowledge_review_prompt_identity()
        everything_to_the_agent = MappingProxyType({
            KNOWLEDGE_REVIEW_TASK_PAIR: TIER_AGENT, KNOWLEDGE_REVIEW_TASK_CODE: TIER_AGENT,
        })

        kr.knowledge_review_prompt_identity.cache_clear()
        with patch.object(kr, "TIER_OF_TASK", everything_to_the_agent):
            moved = kr.knowledge_review_prompt_identity()
        kr.knowledge_review_prompt_identity.cache_clear()

        assert moved != was
        assert kr.knowledge_review_prompt_identity() == was

    def test_a_route_that_hands_code_back_to_the_short_call_has_no_fingerprint(self) -> None:
        """Returning the code tasks to tier 1 is not a switch: its prompt block is gone, so the
        fingerprint of such a route cannot be computed and says so instead of naming a prompt nobody
        could send."""
        back_to_tier_one = MappingProxyType({
            KNOWLEDGE_REVIEW_TASK_PAIR: TIER_SHORT, KNOWLEDGE_REVIEW_TASK_CODE: TIER_SHORT,
        })

        kr.knowledge_review_prompt_identity.cache_clear()
        with patch.object(kr, "TIER_OF_TASK", back_to_tier_one), pytest.raises(ValueError):
            kr.knowledge_review_prompt_identity()
        kr.knowledge_review_prompt_identity.cache_clear()


@pytest.mark.requirement("R-KR-16", "R-KR-50")
class TestTheShortCall:
    """Tier 1 (KR-8): one model, no tools, no checkout — everything it may read is in the prompt. Since
    KR-65 it is asked about pairs only: two texts are all there is to read for a pair, and for a code
    task the agent is cheaper (`TestTheRoute`).
    """

    def test_only_the_short_tier_may_answer_escalate(self) -> None:
        short = kr.knowledge_review_output_schema(TIER_SHORT)
        agent = kr.knowledge_review_output_schema(TIER_AGENT)

        assert short["properties"][kr.ANSWER_KEY]["items"]["properties"]["outcome"]["enum"] == [
            *kr.TASK_OUTCOMES, kr.OUTCOME_ESCALATE,
        ]
        assert agent["properties"][kr.ANSWER_KEY]["items"]["properties"]["outcome"]["enum"] == list(
            kr.TASK_OUTCOMES,
        )

    def test_an_escalated_task_is_read_only_on_the_short_tier_and_needs_its_reason(self) -> None:
        escalated = _code(outcome=kr.OUTCOME_ESCALATE, reason="the entry speaks of code I was not shown")

        short = kr.read_answer({kr.ANSWER_KEY: [escalated]}, [_code_item()], TIER_SHORT)
        silent = kr.read_answer(
            {kr.ANSWER_KEY: [_code(outcome=kr.OUTCOME_ESCALATE, reason="")]}, [_code_item()], TIER_SHORT,
        )
        agent = kr.read_answer({kr.ANSWER_KEY: [escalated]}, [_code_item()], TIER_AGENT)

        assert short.verdicts[CODE_REQUEST]["outcome"] == kr.OUTCOME_ESCALATE
        assert short.problem is None
        assert CODE_REQUEST not in silent.verdicts
        assert CODE_REQUEST not in agent.verdicts

    def test_a_short_call_cannot_rest_a_ground_on_a_related_entry_it_cannot_read(self) -> None:
        """It has no tools, so `related_entry` is not a source it could have looked anything up in."""
        borrowed = _code(grounds=[{"source": "related_entry", "ref": OTHER, "quote": "`f` adds one"}])

        short = kr.read_answer({kr.ANSWER_KEY: [borrowed]}, [_code_item()], TIER_SHORT)
        agent = kr.read_answer({kr.ANSWER_KEY: [borrowed]}, [_code_item()], TIER_AGENT)
        schema = kr.knowledge_review_output_schema(TIER_SHORT)["properties"][kr.ANSWER_KEY]["items"]

        assert CODE_REQUEST not in short.verdicts
        assert CODE_REQUEST in agent.verdicts
        assert "related_entry" not in schema["properties"]["grounds"]["items"]["properties"]["source"]["enum"]

    def test_the_short_call_is_told_it_has_no_tools_and_no_checkout(self) -> None:
        prompt = kr.knowledge_review_short_prompt(_job(_pair_item()), _pair_material())

        assert "You have no tools and no checkout" in prompt
        assert "Nothing else is granted" not in prompt
        assert "pass it as `project`" not in prompt
        for builtin in kr.KNOWLEDGE_REVIEW_BUILTIN_TOOLS:
            assert f"`{builtin}`" not in prompt, builtin

    def test_the_short_call_is_told_a_pair_is_never_escalated(self) -> None:
        text = kr.KNOWLEDGE_REVIEW_SHORT_INSTRUCTION

        assert kr.OUTCOME_ESCALATE in text
        assert "A pair task is never escalated" in text

    def test_the_fingerprint_moves_with_every_one_of_its_six_parts(self) -> None:
        """Six summands, six mutations: a measurement of the two-tier reviewer counts only for the
        whole of what both tiers are told (R-KR-20)."""
        parts = {
            "the short instruction": ("KNOWLEDGE_REVIEW_SHORT_INSTRUCTION", "moved"),
            "the short call's tool surface": ("SHORT_CALL_TOOLS", "Read"),
            "the short schema's escalate": ("OUTCOME_ESCALATE", "give_up"),
            "the agent instruction": ("KNOWLEDGE_REVIEW_INSTRUCTION", "moved"),
            "the agent's tools": ("KNOWLEDGE_REVIEW_ALLOWED_TOOLS", "Read"),
            "the agent schema's limit": ("MARK_WORDS_LIMIT", 399),
        }
        kr.knowledge_review_prompt_identity.cache_clear()
        was = kr.knowledge_review_prompt_identity()

        for named, (attribute, value) in parts.items():
            kr.knowledge_review_prompt_identity.cache_clear()
            with patch.object(kr, attribute, value):
                moved = kr.knowledge_review_prompt_identity()
            assert moved != was, named
        kr.knowledge_review_prompt_identity.cache_clear()

        assert kr.knowledge_review_prompt_identity() == was


@pytest.mark.requirement("R-KR-20", "KR-18")
class TestTheFingerprintByPart:
    """The measured reviewer is the whole of both tiers, so the common fingerprint stays ONE — but a
    change to one part of what it is told has to be tellable from the fingerprint of that part alone
    (KR-18): a new set then asks again only the probes whose part moved."""

    #: The common fingerprint before KR-65, under which every measurement of the two-tier route was
    #: made. The route moved it once, on purpose: the code tasks are answered by another reviewer now.
    BEFORE_THE_ROUTE = "kr-55358f386f041d58"
    #: What the route made it (KR-65). A change to what the reviewer is told moves it again, and the
    #: change says so by changing this line.
    AFTER_THE_ROUTE = "kr-cf003f297e696388"
    #: The pair part before KR-65: a pair is told what it was told, so a pair probe's answer carries.
    PAIR_PART_BEFORE_THE_ROUTE = "kr-8be2d90ba244abc1"

    def test_the_route_moved_the_common_fingerprint_once(self) -> None:
        kr.knowledge_review_prompt_identity.cache_clear()

        assert kr.knowledge_review_prompt_identity() != self.BEFORE_THE_ROUTE
        assert kr.knowledge_review_prompt_identity() == self.AFTER_THE_ROUTE

    def test_each_part_is_the_prompt_its_tier_is_sent(self) -> None:
        """A part per task kind, rendered for the tier the route sends it to: the short call's pair
        prompt and the agent's code prompt. No prompt renders a code task for the short call any more,
        so no part is named for one — an answer recorded under that old part is never carried."""
        parts = kr.knowledge_review_prompt_parts()

        assert set(parts) == {kr.PROMPT_PART_SHORT_PAIR, kr.PROMPT_PART_AGENT}
        assert set(kr.KNOWLEDGE_REVIEW_PROMPT_PARTS) == set(parts)
        assert len(set(parts.values())) == 2

    def test_the_pair_part_is_the_one_before_the_route(self) -> None:
        assert kr.knowledge_review_prompt_parts()[kr.PROMPT_PART_SHORT_PAIR] == self.PAIR_PART_BEFORE_THE_ROUTE

    def test_an_answer_under_the_route_is_recorded_under_parts_a_set_fingerprints(self) -> None:
        """graph-service writes `answering_parts` on every answer (`answered_by_part`); a part no set
        fingerprints can never be found unchanged, so an answer recorded under one is never carried."""
        parts = kr.knowledge_review_prompt_parts()

        for task in (KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR):
            answered = kr.answering_parts(task, kr.tier_of(task))
            assert answered, task
            assert set(answered) <= set(parts), (task, answered)

    def test_an_agent_s_answer_names_the_agent_alone(self) -> None:
        """Since KR-65 a code task reaches the agent without passing the short call."""
        assert kr.answering_parts(KNOWLEDGE_REVIEW_TASK_CODE, TIER_AGENT) == (kr.PROMPT_PART_AGENT,)

    def test_a_short_call_s_code_answer_is_a_worker_before_the_route_and_is_never_carried(self) -> None:
        assert kr.answering_parts(KNOWLEDGE_REVIEW_TASK_CODE, TIER_SHORT) == (kr.PROMPT_PART_SHORT_CODE,)
        assert kr.PROMPT_PART_SHORT_CODE not in kr.knowledge_review_prompt_parts()
        assert kr.answering_parts(KNOWLEDGE_REVIEW_TASK_CODE, "") == ()

    def test_a_pair_prompt_change_moves_the_pair_part_and_the_common_not_the_agent_part(self) -> None:
        was = kr.knowledge_review_prompt_parts()
        kr.knowledge_review_prompt_identity.cache_clear()
        common_was = kr.knowledge_review_prompt_identity()

        with patch.object(kr, "_pair_block", return_value=["a changed pair task"]):
            now = kr.knowledge_review_prompt_parts()
            kr.knowledge_review_prompt_identity.cache_clear()
            common_now = kr.knowledge_review_prompt_identity()

        assert now["short_pair"] != was["short_pair"]
        assert now["agent"] == was["agent"], "the agent is not told about pairs any more"
        assert common_now != common_was
        kr.knowledge_review_prompt_identity.cache_clear()


class TestTwoTextsOfOneEntry:
    """A pair task about two texts of ONE entry that two branches wrote (ADR-233 BR-D5; BR-4.6b-2b-1).

    The instruction speaks of a newer entry and another entry; this task is one entry's two texts — the one the line
    reads and the rival a conflict names by its own address. Told as a pair of entries, the reviewer is asked which of
    two entries replaces the other while both addresses lead to one; so the block says what the two are, in both
    prompts that render a pair.
    """

    @staticmethod
    def _conflict() -> KnowledgeReviewItem:
        return _pair_item(
            entry_fqn=ENTRY, entry_title="x as main reads it", reasons=[REASON_REVISION_CONFLICT],
            other_entry_fqn=f"{ENTRY}@head", other_entry_title="x as its own line wrote it",
        )

    @pytest.mark.parametrize("render", [kr.knowledge_review_prompt, kr.knowledge_review_short_prompt])
    def test_the_block_says_both_texts_are_one_entry_s(self, render: Any) -> None:  # noqa: ANN401
        prompt = render(_job(self._conflict()), _pair_material())

        for told in (
            "## Task 1 — pair task: two texts of ONE entry",
            "Text this line reads: «x as main reads it» — address p::knowledge/note/x",
            "Other text of the same entry: «x as its own line wrote it» — address p::knowledge/note/x@head",
            "Asked because: two branches edited this one entry from the same text",
            '"replaces" — the text this line reads supersedes the other',
            "<entry>\n`f` adds two now\n</entry>",
            "<other_entry>\n`f` adds one\n</other_entry>",
        ):
            assert told in prompt, told
        assert "Newer entry:" not in prompt and "resembles another entry" not in prompt.split("## Task 1", 1)[1]

    def test_a_pair_of_two_entries_is_told_as_before_and_the_fingerprint_does_not_move(self) -> None:
        """The control: the conflict's words are its own block's; the pair the fingerprint renders is unchanged."""
        prompt = kr.knowledge_review_short_prompt(_job(_pair_item()), _pair_material())
        assert "## Task 1 — pair task\nNewer entry:" in prompt and "ONE entry" not in prompt.split("## Task 1", 1)[1]
        kr.knowledge_review_prompt_identity.cache_clear()
        assert kr.knowledge_review_prompt_identity() == TestTheFingerprintByPart.AFTER_THE_ROUTE
        kr.knowledge_review_prompt_identity.cache_clear()

    def test_the_request_s_journal_names_the_reason_in_words(self) -> None:
        assert REASON_REVISION_CONFLICT in kr._REASON_WORDS  # noqa: SLF001 — the reason table the journal reads
