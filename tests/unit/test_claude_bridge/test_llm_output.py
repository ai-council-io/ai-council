"""One contract for the JSON a model's turn carries, and one for "it refused".

Acceptance (AM-7.1): an invalid output does not travel further down the pipeline.

## What was actually wrong, and where it still was

Three hand-rolled parsers matched the same broken shape — ``{[^{}]*…}`` — one in `rerank_judge`,
one in the contradiction judge, one in `agent_runner.find_summary`. That pattern breaks on any
brace between the opening brace and what it looks for: a nested field, or a brace inside a
string. Two of the three were replaced when this module was written; the third was found in
August 2026, still live on the substrate the product actually uses, where losing the summary
loses a WHOLE batch rather than one row. Its regression cases live in
`tests/unit/test_agent_job_worker/test_agent_runner.py`.

## The prose contract is gone, with its only caller

`validate_prose` checked a free-form answer: non-empty, longer than a shrug, not a refusal. Its
one site was the stack-guidance model fallback, which ran through the API-key `LLMClient` — a
path this product decided against and never enabled (ADR-072). The refusal half stayed, because
branch naming needs it and its valid answers are far too short for any length rule.
"""

from __future__ import annotations

import pytest
from claude_bridge.llm_output import (
    NO_TEXT_REASON,
    REFUSED_REASON,
    extract_json_object,
    extract_json_objects,
    looks_like_refusal,
    unusable_reason,
)

from tests.unit.model_output_corpus import (
    INVENTED_CLASSICS,
    MEASURED_BUT_UNCOVERED,
    MEASURED_REFUSALS,
    REAL_ANSWERS,
)


class TestTheSharedJsonExtractor:
    def test_a_bare_object_parses(self) -> None:
        assert extract_json_object('{"a": 1}') == {"a": 1}

    def test_prose_around_the_object_is_tolerated(self) -> None:
        """Models preface answers; that is not a reason to discard a usable payload."""
        assert extract_json_object('Sure!\n{"a": 1}\nHope that helps.') == {"a": 1}

    def test_a_fenced_block_parses(self) -> None:
        """```json fences are the single most common wrapper and were not handled before."""
        assert extract_json_object('```json\n{"a": 1}\n```') == {"a": 1}

    def test_a_non_object_json_value_is_refused(self) -> None:
        """A list or a number is not the shape any caller here expects."""
        assert extract_json_object("[1, 2, 3]") is None
        assert extract_json_object("42") is None

    def test_unparseable_text_is_refused(self) -> None:
        assert extract_json_object("I cannot do that.") is None

    def test_empty_input_is_refused(self) -> None:
        assert extract_json_object("") is None
        assert extract_json_object("   ") is None

    def test_a_truncated_object_is_refused_not_half_read(self) -> None:
        """A cut-off response must not yield the fields that happened to arrive."""
        assert extract_json_object('{"a": 1, "b": ') is None

    def test_nested_objects_survive(self) -> None:
        """The first version matched only `{[^{}]*}` and silently failed on any nesting."""
        assert extract_json_object('{"a": {"b": 2}}') == {"a": {"b": 2}}


class TestEveryObjectInTheReply:
    """`extract_json_objects` exists because some readers need the LAST payload.

    A transcript from a self-correcting run holds the answer that was REFUSED and the one that
    replaced it. `agent_runner.find_summary` is that reader, and taking the first object would
    act on the rejected answer.
    """

    def test_objects_come_back_in_document_order(self) -> None:
        assert extract_json_objects('{"n": 1} then {"n": 2}') == [{"n": 1}, {"n": 2}]

    def test_a_brace_in_prose_does_not_swallow_the_payload_after_it(self) -> None:
        """An unparseable span advances the scan by one char, not past the whole span.

        Skipping the span would consume everything up to its closing brace — which, for a
        stray `{` in a sentence, is the closing brace of the real payload.
        """
        assert extract_json_objects('I saw {this} and then {"n": 2}') == [{"n": 2}]

    def test_a_brace_inside_a_string_is_not_a_nesting_level(self) -> None:
        assert extract_json_objects('{"note": "judged {3} pairs", "n": 1}') == [
            {"note": "judged {3} pairs", "n": 1},
        ]

    def test_an_escaped_quote_does_not_end_the_string(self) -> None:
        assert extract_json_objects('{"q": "say \\"hi\\" {now}"}') == [{"q": 'say "hi" {now}'}]

    def test_non_mapping_values_are_dropped(self) -> None:
        """Same reason as the singular extractor: a list is not the shape callers expect."""
        assert extract_json_objects("[1, 2] and 42") == []

    def test_a_truncated_object_yields_nothing(self) -> None:
        assert extract_json_objects('{"a": 1, "b": ') == []

    def test_empty_input_yields_nothing(self) -> None:
        assert extract_json_objects("") == []
        assert extract_json_objects("   ") == []


class TestTheRefusalCheck:
    """Separate from any length rule, because its callers' valid answers are SHORT.

    `feat/self-correct-substrate` is 27 characters — a legitimate branch name well under any
    "long enough to be an answer" floor. Bundling the two checks would have made this caller
    write a second copy of the pattern, which is how the parsers this module replaced drifted.
    """

    @pytest.mark.parametrize("text", MEASURED_REFUSALS)
    def test_a_refusal_this_product_has_seen_is_recognised(self, text: str) -> None:
        """The corpus is measured, not imagined — see `tests/unit/model_output_corpus.py`.

        This is the assertion that failed before AF-142: five of six live refusals went
        unrecognised, in both languages, because the patterns were written for a shape the
        substrate had stopped producing.
        """
        assert looks_like_refusal(text), f"{text[:60]!r} was not recognised as a refusal"

    @pytest.mark.parametrize("text", INVENTED_CLASSICS)
    def test_the_textbook_forms_are_still_recognised(self, text: str) -> None:
        assert looks_like_refusal(text)

    @pytest.mark.parametrize("text", MEASURED_BUT_UNCOVERED)
    def test_the_known_miss_is_still_missed(self, text: str) -> None:
        """Pins a DECISION, not a bug: covering this one costs the mentor's real answers.

        If a later change makes it match, this test fails — which is the point. Read the
        reasoning on `_REFUSAL_OPENERS` before deleting the row, and make sure "У меня нет
        замечаний" still survives.
        """
        assert not looks_like_refusal(text)

    @pytest.mark.parametrize("text", REAL_ANSWERS)
    def test_a_real_answer_is_never_a_refusal(self, text: str) -> None:
        """Short answers, verdict keywords, and prose that TALKS about being unable.

        The last two matter most: this project writes about error messages that must not
        apologise, and a measured live reply opens by naming what it could not do and then
        answers anyway. Matching anywhere in the text would destroy both.
        """
        assert not looks_like_refusal(text)

    def test_empty_input_is_not_a_refusal(self) -> None:
        """Emptiness is a different fact, and `unusable_reason` names it separately."""
        assert not looks_like_refusal("")
        assert not looks_like_refusal("   ")


class TestTheUnusableReason:
    """One call, one named cause — what a site puts in the record the person reads."""

    def test_a_usable_answer_returns_no_reason(self) -> None:
        for text in REAL_ANSWERS:
            assert unusable_reason(text) == ""

    def test_a_refusal_is_named_as_one(self) -> None:
        for text in MEASURED_REFUSALS:
            assert unusable_reason(text) == REFUSED_REASON

    def test_emptiness_is_reported_as_emptiness_not_as_a_refusal(self) -> None:
        """Reporting "refused" for an empty reply would send the reader looking for a refusal
        that never happened — and the two call for different responses."""
        assert unusable_reason("") == NO_TEXT_REASON
        assert unusable_reason("   \n\t ") == NO_TEXT_REASON
