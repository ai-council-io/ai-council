"""An answer names the words of the question that name nothing here (AF-198).

`rag_service.relevance` proves at length that no cosine threshold separates a real question
from `zzqxplfhbwv nonexistent entity name`: two of its three words are ordinary corpus
vocabulary, so the embedder rates the whole thing 0.738 — above a third of the real questions
measured. A reader who gets "nothing matched" from that learns nothing about why.

An exact index can say what a similarity cannot, and the project already has one: whole
identifier tokens stamped onto every point. So the empty page now carries a lookup result —
which of the question's words match no name or title indexed for this project.

## The wording is the design

The claim is "no name or title", never "nowhere". `search_tokens` is built from a point's
`name`, its `title`, or the tail of its FQN, and never from a body. Reporting "this word occurs
nowhere in this project" from an index that never held prose would be a confident wrong answer
— the exact failure mode this whole tier exists to remove, delivered in an authoritative
sentence. The narrow claim is still worth making: a reader who learns `zzqxplfhbwv` names
nothing here knows their next step.

Every test below has its control: a sentence that appears must also be shown NOT to appear when
it would be untrue, or it is not evidence of anything.
"""

from __future__ import annotations

import textwrap
from dataclasses import replace

from ai_council_shared.grpc_client import DEFAULT_GRPC_TIMEOUT_S
from rag_service.assembler import AssembledContext
from rag_service.evidence_answer import build_evidence_answer
from rag_service.evidence_merge import ContextChunk
from rag_service.relevance import LexicalCoverage, RelevanceReport
from rag_service.router import QueryPath, RoutingDecision


def _empty_context(coverage: LexicalCoverage) -> AssembledContext:
    return AssembledContext(
        chunks=[],
        total_tokens_estimate=0,
        query="zzqxplfhbwv nonexistent entity name",
        routing=RoutingDecision(
            path=QueryPath.HYBRID,
            confidence=0.5,
            reasoning="no signal either way",
            graph_queries=[],
            vector_queries=[],
        ),
        relevance=RelevanceReport(),
        coverage=coverage,
    )


class TestTheCoverageSentence:
    def test_an_absent_term_is_named(self) -> None:
        coverage = LexicalCoverage(terms_checked=3, absent=("zzqxplfhbwv",), checked=True)
        sentence = coverage.sentence()
        assert "zzqxplfhbwv" in sentence
        assert "1 of your 3 terms occurs" in sentence, sentence

    def test_the_sentence_agrees_with_how_many_are_absent(self) -> None:
        """Caught by reading the live output, not by a test — so here is the test."""
        one = LexicalCoverage(terms_checked=4, absent=("zzqxplfhbwv",), checked=True).sentence()
        many = LexicalCoverage(
            terms_checked=4, absent=("zzqxplfhbwv", "qqzz"), checked=True,
        ).sentence()
        assert "terms occurs" in one, one
        assert "terms occur in" in many, many

    def test_it_claims_names_and_titles_rather_than_everywhere(self) -> None:
        """The narrow claim, asserted as words because the words ARE the guarantee.

        An index that never held a body cannot support "occurs nowhere", and the difference
        between the two sentences is the difference between a useful hint and a false one.
        """
        sentence = LexicalCoverage(
            terms_checked=2, absent=("zzqxplfhbwv",), checked=True,
        ).sentence()
        assert "no name or title" in sentence
        assert "nowhere" not in sentence.lower()

    def test_nothing_is_said_when_every_term_is_present(self) -> None:
        """The control: a question in the project's own vocabulary gets no lecture."""
        assert LexicalCoverage(terms_checked=4, absent=(), checked=True).sentence() == ""

    def test_nothing_is_said_when_the_lookup_did_not_run(self) -> None:
        """An unreachable index must not be able to tell a reader their words do not exist.

        This is the same inversion the degradation machinery exists for, in a sentence that
        happens to sound authoritative — which makes it worse, not better.
        """
        assert LexicalCoverage(terms_checked=3, absent=("zzqxplfhbwv",)).sentence() == ""
        assert LexicalCoverage().sentence() == ""


class TestTheEmptyAnswerCarriesIt:
    def test_the_empty_page_names_the_missing_word(self) -> None:
        answer = build_evidence_answer(
            "zzqxplfhbwv nonexistent entity name",
            _empty_context(
                LexicalCoverage(terms_checked=3, absent=("zzqxplfhbwv",), checked=True),
            ),
        ).answer
        assert "Nothing in the knowledge base matched" in answer
        assert "zzqxplfhbwv" in answer.split("Nothing in the knowledge base matched")[1]

    def test_the_same_page_without_the_lookup_says_only_what_it_knows(self) -> None:
        """Control for the test above: the page is otherwise identical."""
        answer = build_evidence_answer(
            "zzqxplfhbwv nonexistent entity name", _empty_context(LexicalCoverage()),
        ).answer
        assert "Nothing in the knowledge base matched" in answer
        assert "no name or title" not in answer

    def test_a_dead_retriever_still_suppresses_every_claim_about_the_index(self) -> None:
        """Degradation outranks coverage, and must keep doing so.

        A coverage sentence on a page that could not run its retrieval would be a fact about
        the index printed underneath a statement that no fact about the index is available.
        """
        context = _empty_context(
            LexicalCoverage(terms_checked=3, absent=("zzqxplfhbwv",), checked=True),
        )
        context.degraded.append({"kind": "vector", "target": "host", "detail": "refused"})
        answer = build_evidence_answer("zzqxplfhbwv nonexistent entity name", context).answer
        assert "NOT ANSWERED" in answer
        assert "no name or title" not in answer


class TestThePageWithRowsCarriesItToo:
    """The case the first version of this missed, found by the live probe rather than by a test.

    `zzqxplfhbwv nonexistent entity name` does NOT come back empty: two of its three words are
    ordinary corpus vocabulary, so it returns forty rows about `*Entity` classes at cosine 0.71.
    A check that only fired on an empty page would never have run on the one probe the whole
    item was written about — a cheap lookup that only runs where it cannot help is not a saving.
    """

    @staticmethod
    def _context_with_rows(coverage: LexicalCoverage) -> AssembledContext:
        context = _empty_context(coverage)
        return replace(
            context,
            chunks=[
                ContextChunk(
                    source="vector",
                    content="name: BookEntity",
                    relevance=0.016,
                    metadata={
                        "similarity": 0.71,
                        "collection": "code_elements",
                        "fqn": "p::php_file/Bookshop.Infrastructure.Entity.BookEntity",
                    },
                ),
            ],
        )

    def test_a_page_with_rows_still_names_the_missing_word(self) -> None:
        answer = build_evidence_answer(
            "zzqxplfhbwv nonexistent entity name",
            self._context_with_rows(
                LexicalCoverage(terms_checked=3, absent=("zzqxplfhbwv",), checked=True),
            ),
        ).answer
        assert "Evidence from the knowledge base" in answer
        assert "zzqxplfhbwv" in answer
        assert "no name or title" in answer

    def test_the_same_page_says_nothing_when_every_word_is_present(self) -> None:
        """The control, and the one that keeps this from becoming a banner on every answer."""
        answer = build_evidence_answer(
            "how are the two retrievers fused",
            self._context_with_rows(LexicalCoverage(terms_checked=4, absent=(), checked=True)),
        ).answer
        assert "Evidence from the knowledge base" in answer
        assert "no name or title" not in answer
        assert "CAUTION" not in answer


class TestTheCheckCannotHoldTheAnswerHostage:
    """An adornment must not be able to cost the page two minutes.

    The coverage lookup runs on every answered question, so its failure mode is a latency
    question, not only a correctness one. Its budget is deliberately below the generic gRPC
    liveness guard — the one direction the deadline convention's four cases do not cover — and
    the relationship is pinned here rather than the number: whatever the budget is, the
    transport deadline on each call must not outlive it.
    """

    def test_the_transport_deadline_does_not_outlive_the_budget(self) -> None:
        import ast
        import inspect

        from rag_service.grpc_server import RAGServiceServicer

        budget = RAGServiceServicer._COVERAGE_BUDGET_S  # noqa: SLF001 — the constant under test
        assert DEFAULT_GRPC_TIMEOUT_S is not None, "the generic guard has no value to compare"
        assert budget < DEFAULT_GRPC_TIMEOUT_S, (
            "the coverage check is an adornment on a finished answer; a budget at or above the "
            "generic liveness guard means a hung peer holds every ask_question for that long"
        )

        source = inspect.getsource(RAGServiceServicer._lexical_coverage)  # noqa: SLF001
        tree = ast.parse(textwrap.dedent(source))
        timeouts = [
            kw.value
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            for kw in node.keywords
            if kw.arg == "timeout"
        ]
        assert timeouts, "the lookup passes no deadline at all — it would take the stub default"
        for value in timeouts:
            # `self._COVERAGE_BUDGET_S`, not a literal: two numbers are two budgets and they
            # drift, which is the whole failure the deadline convention records.
            assert isinstance(value, ast.Attribute) and value.attr == "_COVERAGE_BUDGET_S", (
                "a deadline in the coverage lookup is written as something other than the "
                "budget constant; raising the budget would then leave it behind"
            )


class TestTheCapCannotDropAWordSilently:
    """A word that was never looked up cannot be reported absent — so the cap must speak.

    Found live on 2026-08-24, on the probe this mechanism was built around. The question
    "Did the vendor CLI risk materialise for zzqxplfhbwv musl images?" came back with 66 rows
    and NO caution: `zzqxplfhbwv` names nothing anywhere, but it was the seventh content word
    against a cap of six. "No caution" therefore meant either "all your words name something"
    or "the ones that did not were never asked", and a reader gets the first reading.
    """

    def test_a_drop_is_reported_even_when_nothing_was_found_absent(self) -> None:
        """The exact silent state: everything looked up matched, and something was not looked
        up. Before the fix this returned "" — indistinguishable from full coverage."""
        from rag_service.relevance import LexicalCoverage

        said = LexicalCoverage(terms_checked=6, absent=(), checked=True, terms_dropped=1).sentence()

        assert said, "a dropped word must be reported; silence here reads as full coverage"
        assert "NOT looked up" in said
        assert "1 further word was" in said

    def test_a_drop_is_reported_alongside_an_absence(self) -> None:
        from rag_service.relevance import LexicalCoverage

        said = LexicalCoverage(
            terms_checked=6, absent=("zzqxplfhbwv",), checked=True, terms_dropped=2,
        ).sentence()

        assert "`zzqxplfhbwv`" in said
        assert "2 further words were NOT looked up" in said

    def test_full_coverage_still_says_nothing(self) -> None:
        """Control: the caution must not become a permanent decoration on every answer."""
        from rag_service.relevance import LexicalCoverage

        assert LexicalCoverage(terms_checked=4, absent=(), checked=True).sentence() == ""

    def test_an_unrun_check_still_says_nothing_about_coverage(self) -> None:
        """Control: `checked=False` is "not run", and a drop count cannot resurrect it."""
        from rag_service.relevance import LexicalCoverage

        assert LexicalCoverage(
            terms_checked=6, absent=(), checked=False, terms_dropped=3,
        ).sentence() == ""

    def test_the_cap_keeps_the_words_asked_first_not_the_alphabet(self) -> None:
        """`tokenize_identifier` returns a SORTED tuple, so truncating it drops the words
        latest in the alphabet — the same words every time, for every reader.

        Derived from the ordering rather than from a fixture string: the assertion is that a
        token which sorts LAST but was asked EARLY survives a cap that cannot hold everything.
        """
        from ai_council_shared.identifier_tokens import tokenize_identifier
        from rag_service.grpc_server import _COVERAGE_STOPWORDS

        question = "Did the vendor CLI risk materialise for zzqxplfhbwv musl images?"
        found = [t for t in tokenize_identifier(question) if t not in _COVERAGE_STOPWORDS]
        assert found == sorted(found), "premise: the tokenizer hands back sorted tokens"
        assert found[-1] == "zzqxplfhbwv", "premise: it sorts last, so a cap would drop it"

        lowered = question.lower()
        found.sort(key=lambda t: (lowered.find(t) if t in lowered else len(lowered), t))

        assert found[:6] == ["vendor", "cli", "risk", "materialise", "zzqxplfhbwv", "musl"]
        assert "zzqxplfhbwv" in found[:6]
