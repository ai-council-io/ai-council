"""A reviewer's ground is found word for word in its source, or the verdict is not applied (R-KR-16).

The rule is one function shared by every reader of a ground: the quote, with each run of whitespace
taken as one space, occurs in the source text taken the same way. What the source's format adds — an
entry's markdown, a code comment's markers — is not a word and is forgiven per source (measured
2026-10-12). Nothing else is — not a changed quote mark, not an ellipsis standing for an elided middle
— because a ground that only resembles its source is the ground the check exists to refuse.

A diff is the one source read two ways (KC-2.19): a reviewer quoting a changed line may keep or drop
the `+`, `-` or space it opens with, and either is the line — but the words themselves are not
forgiven any more than in another source.

`unfound_grounds` judges a verdict's grounds through an injected reader, one per task, so the rule
is held here without a checkout or a gateway; the worker supplies the reader that reads them. A
verdict whose ground is not found is not accepted (`without_ungrounded`) — the treatment of a
verdict that rests on no ground at all — so it carries no answer that anything could apply.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KnowledgeReviewItem
from ai_council_shared.knowledge_review import (
    GroundSource,
    UnfoundGround,
    code_ref_path,
    diff_content,
    ground_found,
    quote_found,
    read_answer,
    unfound_grounds,
    ungrounded_problem,
    without_ungrounded,
)

pytestmark = pytest.mark.requirement("R-KR-16")


class TestAQuoteIsFoundWordForWord:
    def test_the_same_words_are_found(self) -> None:
        assert quote_found("return x + 1", "def f(x):\n    return x + 1\n")

    def test_line_breaks_and_indentation_do_not_count(self) -> None:
        assert quote_found("def f(x): return x + 1", "def f(x):\n    return x + 1\n")
        assert quote_found("def f(x):\n        return  x + 1", "def f(x):\n    return x + 1\n")

    def test_a_changed_word_is_not_found(self) -> None:
        assert not quote_found("return x * 2", "def f(x):\n    return x + 1\n")

    def test_an_ellipsis_is_a_literal_not_an_elision(self) -> None:
        assert not quote_found("def f(x): ... x + 1", "def f(x):\n    return x + 1\n")

    def test_an_empty_quote_grounds_nothing(self) -> None:
        assert not quote_found("   ", "anything at all")


DIFF = "@@ -1,3 +1,3 @@\n def f(x):\n-    return x + 1\n+    return x + 2\n"


class TestADiffIsQuotedWithOrWithoutItsMarkers:
    def test_a_changed_line_is_found_with_its_marker_and_without(self) -> None:
        assert ground_found("diff", "+    return x + 2", DIFF)
        assert ground_found("diff", "return x + 2", DIFF)
        assert ground_found("diff", "def f(x): return x + 1", DIFF), "context and removed lines read on"

    def test_a_changed_word_is_still_not_found(self) -> None:
        assert not ground_found("diff", "return x + 3", DIFF)

    def test_only_a_diff_is_read_without_markers(self) -> None:
        """The markers belong to the diff format: in an entry or in code a leading "+" is a word."""
        assert not ground_found("entry", "def f(x): return x + 1", DIFF)
        assert diff_content("+a\n-b\n c\n") == "a\nb\nc\n"


class TestWhatTheSourceFormatAddsIsNotAWord:
    """Measured 2026-10-12 on every refused quote then in the graph (22 requests, 30 quotes judged,
    none of them found word for word — the positive control): 11 had the source's words with its
    markdown dropped, 6 a wrapped code comment with its markers dropped, 13 were not there. The
    markup and the markers are the source's format, not its words; elisions, paraphrases and changed
    punctuation are still refused."""

    def test_an_entry_quoted_without_its_markdown_is_found(self) -> None:
        entry = "Verify: `skills/resume-session/SKILL.md` exists, and **no** `__init__` stub remains."
        assert ground_found("entry", "Verify: skills/resume-session/SKILL.md exists, and no __init__ stub", entry)
        assert ground_found("other_entry", "and no init stub remains", entry)
        assert ground_found("related_entry", "**no** `__init__` stub", entry), "as written is found too"

    def test_markdown_dropped_from_an_entry_does_not_forgive_other_words(self) -> None:
        entry = "Verify: `skills/resume-session/SKILL.md` exists."
        assert not ground_found("entry", "Verify: skills/resume/SKILL.md exists", entry)

    def test_code_forgives_a_backtick_and_nothing_else_of_markdown(self) -> None:
        """In code `**kwargs` and `__init__` are the code itself; a backtick is a docstring's markup."""
        code = 'def f(**kwargs):\n    """Return ``kwargs`` as given."""\n    return __init__(kwargs)\n'
        assert ground_found("code", "Return kwargs as given.", code)
        assert not ground_found("code", "def f(kwargs):", code)
        assert not ground_found("code", "return init(kwargs)", code)

    @pytest.mark.parametrize("marker", ["#", "//", "*", "--"])
    def test_a_wrapped_comment_quoted_without_its_markers_is_found(self, marker: str) -> None:
        code = (f"x = 1\n    {marker} Historical: ``must_convention_violation`` /\n"
                f"    {marker} ``must_convention_acknowledged`` were written by the gate.\n")
        assert ground_found("code", "Historical: must_convention_violation / must_convention_acknowledged were", code)
        assert ground_found("diff", "must_convention_violation / must_convention_acknowledged", "@@\n+" + code)

    def test_a_comment_marker_is_not_dropped_from_an_entry(self) -> None:
        """An entry's `#` starts a heading or is a word; the comment rule is the code's."""
        assert not ground_found("entry", "Title body", "# Title\n# body\n")

    def test_an_elision_is_still_refused_with_the_format_forgiven(self) -> None:
        code = "# first line of the comment\n# second line\n# third line\n"
        assert not ground_found("code", "first line ... third line", code)
        assert not ground_found("entry", "`a` ... `c`", "`a` `b` `c`")


class TestACodeRefNamesAFile:
    @pytest.mark.parametrize(("ref", "path"), [
        ("m.py", "m.py"),
        ("pkg/m.py:12", "pkg/m.py"),
        ("pkg/m.py:12-30", "pkg/m.py"),
        ("pkg/m.py#L12", "pkg/m.py"),
        ("pkg/m.py#L12-L30", "pkg/m.py"),
        ("./pkg/m.py", "pkg/m.py"),
        ("/pkg/m.py", "pkg/m.py"),
        ("  pkg/m.py  ", "pkg/m.py"),
    ])
    def test_the_line_suffix_and_the_leading_root_go(self, ref: str, path: str) -> None:
        assert code_ref_path(ref) == path

    def test_a_parent_step_is_kept_for_the_reader_to_refuse(self) -> None:
        assert code_ref_path("../secret.py") == "../secret.py"


def _verdict(*grounds: dict[str, str]) -> dict[str, Any]:
    return {"task": "1", "outcome": "reviewed", "grounds": list(grounds)}


class _Reader:
    """One task's sources by (source, ref); records every read so a test can say what was asked."""

    def __init__(self, texts: dict[tuple[str, str], str | None]) -> None:
        self._texts = texts
        self.asked: list[tuple[str, str]] = []

    async def __call__(self, source: str, ref: str) -> GroundSource:
        self.asked.append((source, ref))
        text = self._texts.get((source, ref))
        return GroundSource(text=text, why="" if text is not None else f"no {source} {ref}")


class TestAVerdictsGroundsAreJudgedThroughItsReader:
    async def test_grounds_found_in_their_sources_leave_nothing(self) -> None:
        read = _Reader({("code", "m.py:2"): "return x + 1", ("entry", ""): "f adds one"})
        verdict = _verdict(
            {"source": "code", "ref": "m.py:2", "quote": "return x + 1"},
            {"source": "entry", "ref": "", "quote": "f adds one"},
        )
        assert await unfound_grounds(verdict, read) == []
        assert read.asked == [("code", "m.py:2"), ("entry", "")]

    async def test_a_quote_missing_from_its_source_is_named_with_why(self) -> None:
        read = _Reader({("code", "m.py"): "return x + 1"})
        verdict = _verdict({"source": "code", "ref": "m.py", "quote": "return x * 2"})
        assert await unfound_grounds(verdict, read) == [UnfoundGround(
            source="code", ref="m.py", quote="return x * 2",
            why="the quote is not in the code at 'm.py' word for word",
        )]

    async def test_a_source_that_cannot_be_read_says_why(self) -> None:
        read = _Reader({})
        verdict = _verdict({"source": "related_entry", "ref": "knowledge/note/z", "quote": "q"})
        [missing] = await unfound_grounds(verdict, read)
        assert (missing.source, missing.ref, missing.why) == (
            "related_entry", "knowledge/note/z", "no related_entry knowledge/note/z",
        )

    async def test_an_empty_quote_is_not_a_ground_and_is_not_read(self) -> None:
        read = _Reader({("code", "m.py"): "return x + 1"})
        verdict = _verdict(
            {"source": "code", "ref": "m.py", "quote": "  "},
            {"source": "code", "ref": "m.py", "quote": "return x + 1"},
        )
        assert await unfound_grounds(verdict, read) == []
        assert read.asked == [("code", "m.py")]

    async def test_a_diff_ground_is_judged_without_its_markers_too(self) -> None:
        read = _Reader({("diff", ""): DIFF})
        verdict = _verdict(
            {"source": "diff", "ref": "", "quote": "return x + 2"},
            {"source": "diff", "ref": "", "quote": "return x + 3"},
        )
        [missing] = await unfound_grounds(verdict, read)
        assert (missing.quote, missing.why) == (
            "return x + 3", "the quote is not in the diff of the task word for word",
        )


_UNFOUND = UnfoundGround(source="code", ref="m.py", quote="return x * 2", why="not in it")


def _reviewed(task: str) -> dict[str, Any]:
    return {
        "task": task, "outcome": "reviewed", "reason": "", "kind": "code_description",
        "still_holds": "yes", "divergence": "", "relation": "", "what": "", "checked_symbols": [],
        "grounds": [{"source": "code", "ref": "m.py", "quote": "return x * 2"}],
    }


def _items(*requests: str) -> list[KnowledgeReviewItem]:
    return [
        KnowledgeReviewItem(request_fqn=request, task=KNOWLEDGE_REVIEW_TASK_CODE, entry_fqn=f"e-{request}")
        for request in requests
    ]


class TestAnUngroundedVerdictIsNotAccepted:
    def test_the_problem_names_every_unfound_quote_and_why(self) -> None:
        problem = ungrounded_problem([_UNFOUND])
        assert "word for word" in problem
        assert "'return x * 2'" in problem
        assert "not in it" in problem

    def test_the_problem_names_each_source_in_words_and_says_how_to_quote(self) -> None:
        """The same sentence reaches the reviewer and the person reading the queue: «entry ''» told
        neither of them which text was meant (KC-2.14)."""
        problem = ungrounded_problem([
            UnfoundGround(source="entry", ref="", quote="q1", why="w1"),
            UnfoundGround(source="code", ref="m.py:2", quote="q2", why="w2"),
        ])
        assert "entry ''" not in problem
        assert "the entry the task is about: 'q1'" in problem
        assert "the code at 'm.py:2': 'q2'" in problem
        assert "one continuous piece" in problem and "..." in problem

    def test_it_leaves_the_accepted_verdicts_and_is_named_among_the_missing(self) -> None:
        reading = read_answer({"verdicts": [_reviewed("1"), _reviewed("2")]}, _items("x", "y"))
        assert set(reading.verdicts) == {"x", "y"}, "both have the form of a verdict"

        judged = without_ungrounded(reading, {"x": [_UNFOUND]})

        assert set(judged.verdicts) == {"y"}
        assert judged.missing == ("x",)
        assert judged.problem is not None
        assert "task 1: its grounds are not in their sources word for word" in judged.problem

    def test_a_reading_with_every_ground_found_is_left_as_it_is(self) -> None:
        reading = read_answer({"verdicts": [_reviewed("1")]}, _items("x"))
        assert without_ungrounded(reading, {}) is reading
