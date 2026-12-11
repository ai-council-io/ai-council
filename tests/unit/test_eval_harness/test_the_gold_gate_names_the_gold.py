"""Dead gold must be reported BY NAME, and today that is true by accident.

`knowledge/note/dc34ed45` measured the defect: a corpus's gold is a TITLE, i.e. a reference to a
referent whose liveness nobody re-checks, and the base is mutable. Two of three corpora on this
stand carried gold that no longer resolves — one of them for four months before the corpus was
even written.

The sweep reports that correctly: every one of its four gold assertions prints the missing
TITLES, never their count. The difference is the whole value of the check —

    "3 golds are absent"                     stops the run and does not say what to fix
    "q-author-lookup-empty is absent"        a line somebody fixes in a minute

— and it is worth exactly one gate, because **that behaviour arrived as a CONSEQUENCE, not as a
decision**. It fell out of a different repair (the check began taking the POOL that will be
scored instead of the stand's stored points), so nobody knows it is a contract. The next person
to touch `_gold_not_in` for an unrelated reason is not obliged to guess that printing names is
load-bearing, and a property held only by luck is one edit from gone. Named by `ai-council-47`,
who asked whether the gate names the gold or counts it; the answer was "names", and their reply
was that correct-by-consequence is the fragile kind.

Three halves, and the third exists because the second is blind where the first cannot see:

    1  EXECUTES `_gold_not_in` on an input where a counting version answers differently
    2  DERIVES every gold assertion from the sweep's AST and requires it to join the set
    3  crosses (2)'s blind spot: (2) finds sites by the word "gold" in the message, so a
       reworded message drops out silently — every `_gold_not_in` call site must therefore
       sit in a function that carries such an assertion
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from tests.integration.test_knowledge_retrieval_sweep import (  # noqa: PLC2701
    KNOWLEDGE_COLLECTION,
    Point,
    _gold_not_in,
)

_SWEEP = Path(__file__).resolve().parents[3] / "tests/integration/test_knowledge_retrieval_sweep.py"

#: What "names the gold" MEANS: the message renders a sequence of titles in a stable order.
#:
#: This was `".join(" in msg` until 2026-10-14, which is an IDIOM and not the property. Three
#: assertions added that month print their titles as `f"...: {sorted(absent)}"` — every bit as
#: actionable, and the gate called them violations while the thing it guards was intact. A check
#: that pins the spelling of a correct answer fails on the next correct answer spelled otherwise.
#:
#: Declared blind spot: it cannot tell that the sorted collection holds THE GOLD rather than
#: something else sorted nearby. Part 3 is what keeps a call site from reporting the absence
#: some other way; this half only insists that a sequence of names is what the reader gets.
_RENDERS_TITLES = re.compile(r"\b(?:sorted\(|[\w'\"\]\)]\.join\()")

#: The population measured on this file: 4 on 2026-08-27, 9 on 2026-10-14. A floor, not the
#: check: it separates "the walk found nothing" from "the walk found sites and judged them", and
#: is deliberately blind to "nine of eleven" — that blindness is what part 3 covers.
_MEASURED_GOLD_ASSERTIONS = 9


class _Corpus:
    """The one field `_gold_not_in` reads, and nothing else."""

    def __init__(self, *gold_per_question: tuple[str, ...]) -> None:
        self.questions = [
            type("Q", (), {"id": f"q{i}", "gold": list(gold)})()
            for i, gold in enumerate(gold_per_question)
        ]


def _point(title: str, collection: str = KNOWLEDGE_COLLECTION) -> Point:
    return Point(fqn=f"fqn/{title}", collection=collection, title=title, vector=(0.0,))


class TestTheHelperReturnsNamesAndNotACount:
    """Part 1 — executed, on an input where a counting implementation answers differently."""

    def test_it_names_the_gold_the_pool_cannot_return(self) -> None:
        missing = _gold_not_in(
            _Corpus(("live title", "retired title")), [_point("live title")],
        )
        # The set itself, not its size: a version returning `1` passes any assertion written
        # as `assert missing` and fails this one.
        assert missing == {"retired title"}

    def test_control_a_pool_holding_every_gold_reports_nothing(self) -> None:
        """Without this, `return {"anything"}` satisfies the test above."""
        assert not _gold_not_in(
            _Corpus(("live title",)), [_point("live title")],
        )

    def test_a_point_in_another_collection_does_not_answer_for_the_gold(self) -> None:
        """THE DISCRIMINATING INPUT for the population, not for the naming.

        The pool is a concatenation of collections; a check that forgot to narrow to knowledge
        would call this gold present and go green on both tests above.
        """
        assert _gold_not_in(
            _Corpus(("live title",)), [_point("live title", collection="code_elements")],
        ) == {"live title"}


def _gold_assertions() -> list[tuple[int, str]]:
    """Every assertion in the sweep whose message is about gold, derived from its AST.

    Derived rather than listed: a fifth arm added next month is judged without anybody adding
    it here. The blind spot is stated at the top of the file and covered by part 3.
    """
    tree = ast.parse(_SWEEP.read_text())
    return [
        (node.lineno, ast.unparse(node.msg))
        for node in ast.walk(tree)
        if isinstance(node, ast.Assert)
        and node.msg is not None
        and "gold" in ast.unparse(node.msg).lower()
    ]


class TestEveryGoldAssertionPrintsTheTitles:
    """Part 2 — derived from the sweep's own source."""

    def test_the_predicate_accepts_a_rendered_set_and_refuses_a_count(self) -> None:
        """Known answers both ways, including the shape that was wrongly refused.

        Both idioms the sweep uses mean the same thing to a reader, so both pass; a headline
        number does not, and neither does a sentence that names no gold at all.
        """
        for names in (
            "\"gold with no point: \" + '; '.join(sorted(missing))",
            'f"gold absent for {model.name}: {sorted(absent)}"',
            'f"{question.id}: no gold row in the pool: {sorted(question.gold)}"',
        ):
            assert _RENDERS_TITLES.search(names), names
        for counts in (
            'f"{len(missing)} golds are absent"',
            "\"no code gold among the reference project's vectorised nodes\"",
            'f"{question.id}: no gold row in the pool"',
        ):
            assert not _RENDERS_TITLES.search(counts), counts

    def test_the_walk_found_the_assertions(self) -> None:
        """A floor, so an empty walk cannot report a clean bill.

        Not the check and not sufficient: it separates zero from non-zero and says nothing
        about "four of six" — see part 3.
        """
        found = _gold_assertions()
        assert len(found) >= _MEASURED_GOLD_ASSERTIONS, (
            f"only {len(found)} gold assertions found in {_SWEEP.name}; the measured population "
            f"is {_MEASURED_GOLD_ASSERTIONS}, so the walk is looking at the wrong thing"
        )

    @pytest.mark.parametrize("lineno_and_msg", _gold_assertions(), ids=lambda p: f"line{p[0]}")
    def test_it_joins_the_titles_into_the_message(
        self, lineno_and_msg: tuple[int, str],
    ) -> None:
        lineno, msg = lineno_and_msg
        assert _RENDERS_TITLES.search(msg), (
            f"{_SWEEP.name}:{lineno} fails about gold without printing WHICH gold. "
            "A count stops the run and leaves the reader to go find out; a name is a line "
            "somebody fixes in a minute (knowledge/note/dc34ed45). Render the titles — "
            f"`sorted(...)` or `'; '.join(sorted(...))` — rather than a number: {msg}"
        )

    @pytest.mark.parametrize("lineno_and_msg", _gold_assertions(), ids=lambda p: f"line{p[0]}")
    def test_it_does_not_reduce_the_set_to_a_size(
        self, lineno_and_msg: tuple[int, str],
    ) -> None:
        """Separate from the join check on purpose: `f"{len(missing)}: " + join(...)` passes
        the first and is the shape that creeps in when somebody wants a headline number."""
        lineno, msg = lineno_and_msg
        assert "len(" not in msg, (
            f"{_SWEEP.name}:{lineno} puts a COUNT of gold in the failure message. The count is "
            "the half a reader cannot act on; print the titles alone."
        )


class TestNoGoldCheckEscapesByBeingReworded:
    """Part 3 — crosses part 2's blind spot.

    Part 2 selects on the word "gold" in the MESSAGE. Reword a message and the site stops being
    judged, silently, which is the failure mode the floor above cannot see either. So the same
    population is derived a SECOND time, off the call sites of `_gold_not_in`, and the two
    derivations must agree about which functions carry a gold check.
    """

    def test_every_call_site_sits_beside_a_naming_assertion(self) -> None:
        tree = ast.parse(_SWEEP.read_text())
        naming_lines = {lineno for lineno, _ in _gold_assertions()}

        silent: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            calls_it = any(
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Name)
                and inner.func.id == "_gold_not_in"
                for inner in ast.walk(node)
            )
            if not calls_it:
                continue
            span = range(node.lineno, (node.end_lineno or node.lineno) + 1)
            if not naming_lines & set(span):
                silent.append(f"{node.name} (line {node.lineno})")

        assert not silent, (
            "these functions call `_gold_not_in` and carry no assertion that NAMES the gold: "
            + "; ".join(sorted(silent))
            + ". Either the message was reworded out of the derived population, or a call site "
            "reports the absence some other way — both put the reader back to guessing."
        )

    def test_control_the_walk_sees_the_call_sites(self) -> None:
        """Without this, a broken AST walk reports 'no silent functions' and reads as health."""
        tree = ast.parse(_SWEEP.read_text())
        sites = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_gold_not_in"
        ]
        assert len(sites) >= 3, (
            f"only {len(sites)} `_gold_not_in` call sites found; the measured population is 3, "
            "so the walk is not reading the file it thinks it is"
        )
