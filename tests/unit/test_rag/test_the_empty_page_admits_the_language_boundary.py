"""An empty answer must not be called a fact when the index cannot cross the language boundary.

## What this is protecting

This project ships a default convention telling every agent to read an empty retrieval result
as a FACT about the index — deliberately, because the alternative is agents inventing answers.
That convention is what makes silence dangerous: measured on this base, an English question
does not reach a Russian-titled entry within the first 200 rows of 1492 and the reverse costs a
median of 158 ranks (`knowledge/note/8075a89a09e54fa6bd73ca871958e761` §5). So the
page comes back empty, the convention says "that is a fact", and the agent goes and builds a
second copy of something the project already documented.

The whole of AF-260's damage is in that sequence, and the sentence at the end of the empty page
was the last link: it said, unconditionally, *"That is a fact about this project's index."*

The fix is not a hedge on every page. It is that the claim is made only where the instrument
supports it, and where it does not, the page says which boundary it could not cross and what to
try instead. Both halves are asserted here — a version that hedged always would pass the first
test and fail the second.
"""

from __future__ import annotations

import pytest
from ai_council_shared import embedding_model
from ai_council_shared.embedding_model import EmbeddingModel, model_for
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION
from rag_service.assembler import AssembledContext
from rag_service.evidence_answer import _nothing_matched, language_limit_note
from rag_service.router import QueryPath, RoutingDecision

MULTILINGUAL = EmbeddingModel(
    name="test/multilingual", dim=384, scripts=frozenset({"latin", "cyrillic"}),
)

#: The registry as shipped, read before any test pins it.
_SHIPPED_KNOWLEDGE_MODEL = model_for(KNOWLEDGE_COLLECTION)


@pytest.fixture(autouse=True)
def _a_monoscript_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test here starts on a knowledge index registered for ONE script — the default
    `bge-small-en-v1.5`, the model AF-260 was measured on. Since KC-2.26 the shipped registry names
    `multilingual-e5-large`, which crosses the boundary (the last class). Through `monkeypatch`, so
    what a test sets is undone: a fixture that popped the knowledge key on exit used to erase the
    shipped registration for every test after it in the same process."""
    monkeypatch.delitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, raising=False)  # noqa: SLF001


@pytest.fixture
def a_multilingual_index(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, MULTILINGUAL)  # noqa: SLF001


class TestTheNoteFiresOnlyWhenTheIndexIsLimited:
    def test_a_multilingual_index_says_nothing(
        self, a_multilingual_index: None,
    ) -> None:
        """The control, and the half that keeps this from becoming noise.

        A note on every answer is a note readers learn to skip, which would cost it the one
        place it matters. An index that can be asked in either script has no limit to declare.
        """
        assert language_limit_note("почему шов ломается молча") == ""
        assert language_limit_note("why does the seam break silently") == ""

    def test_a_monoscript_index_declares_itself(self) -> None:
        note = language_limit_note("why does the seam break silently")
        assert note, (
            "an index that represents one script over a bilingual base said nothing about it — "
            "which is the silence AF-260 is made of"
        )
        assert model_for(KNOWLEDGE_COLLECTION).name in note, (
            "the note does not name the model, so a reader cannot tell whether the limit is "
            "theirs to fix or the deployment's"
        )

    def test_a_question_in_the_uncovered_script_is_told_which_boundary(self) -> None:
        """The strongest case: the question itself is in a script the model does not represent.

        A reader here needs the actionable half — ask in the other script, or use the literal
        title match that does not go through the model at all.
        """
        note = language_limit_note("почему у события телеметрии две оси времени")
        assert "cyrillic" in note.lower()
        assert "list_knowledge" in note, (
            "the note names a boundary but no way around it, which is advice a reader cannot act on"
        )


class TestTheNoteDescribesTheIndexThatAnswered:
    """ADR-199: the registry names bge-small for knowledge while the generation serving it is
    e5-large. The empty page describes the index that ANSWERED — e5 reads both
    scripts, so the page may call its emptiness a fact; the registry's model would have it deny one."""

    def test_an_answer_from_a_multilingual_generation_carries_no_language_limit(self) -> None:
        from ai_council_shared.embedding_model import MULTILINGUAL_E5_LARGE
        from rag_service.relevance import RelevanceReport

        context = _context("почему у события телеметрии две оси времени")
        context.relevance = RelevanceReport(models={KNOWLEDGE_COLLECTION: MULTILINGUAL_E5_LARGE.name})
        answer = _nothing_matched(context.query, context)

        assert "LANGUAGE:" not in answer, "the note described the registry's model, not the answering one"
        assert "fact about this project's index" in answer

    def test_the_control_without_an_answer_reads_the_registry(self) -> None:
        answer = _nothing_matched("почему у события телеметрии две оси времени", _context("x"))
        assert "LANGUAGE:" in answer


class TestTheEmptyPageStopsClaimingAFact:
    def _empty_answer(self, query: str) -> str:
        return _nothing_matched(query, _context(query))

    def test_the_page_claims_a_fact_when_the_index_can_support_it(
        self, a_multilingual_index: None,
    ) -> None:
        """The control. Without it, a version that never claims a fact would pass below."""
        assert "fact about this project's index" in self._empty_answer("anything at all")

    def test_the_page_stops_claiming_a_fact_when_it_cannot(self) -> None:
        answer = self._empty_answer("почему у события телеметрии две оси времени")
        assert "fact about this project's index" not in answer, (
            "an empty page called itself a fact about the index while the index cannot match "
            "across writing systems — the agent reading it will treat a reachability limit as "
            "the project's ignorance and build a duplicate"
        )
        assert "NOT the statement that the project knows nothing" in answer

    def test_the_page_still_refuses_general_knowledge_either_way(self) -> None:
        """The one thing that must never change with the wording.

        "The index cannot reach it" is not permission to answer from the model's own memory —
        that is the failure mode ADR-072 removed the LLM substrate to make impossible, and a
        softened sentence must not quietly reopen it.
        """
        for query in ("plain english question", "русский вопрос про телеметрию"):
            assert "general knowledge" in self._empty_answer(query)


def _context(query: str = "") -> AssembledContext:
    """A minimal assembled context: nothing found, nothing degraded, no near miss.

    Built from the real dataclasses rather than a stub, so a field added to the context reaches
    this file as a TypeError instead of as a test that keeps passing about a shape that no
    longer exists.
    """
    return AssembledContext(
        chunks=[],
        total_tokens_estimate=0,
        query=query,
        routing=RoutingDecision(
            path=QueryPath.HYBRID,
            confidence=1.0,
            reasoning="test",
            graph_queries=[],
            vector_queries=[],
        ),
    )


class TestTheShippedIndexCrossesTheBoundary:
    """KC-2.26: the knowledge collection is registered on `multilingual-e5-large`."""

    def test_an_empty_page_on_the_shipped_registry_is_a_fact_in_either_script(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setitem(
            embedding_model._MODEL_BY_COLLECTION, KNOWLEDGE_COLLECTION, _SHIPPED_KNOWLEDGE_MODEL,  # noqa: SLF001
        )

        assert not _SHIPPED_KNOWLEDGE_MODEL.represents_one_script
        assert _SHIPPED_KNOWLEDGE_MODEL.represents("cyrillic")
        for query in ("почему у события телеметрии две оси времени", "why two time axes"):
            answer = _nothing_matched(query, _context(query))
            assert "LANGUAGE:" not in answer
            assert "fact about this project's index" in answer
