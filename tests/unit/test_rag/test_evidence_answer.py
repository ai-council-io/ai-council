"""The answer to a free-text question is the retrieved evidence, and it says so (ADR-072).

Replaces `test_generator.py` / `test_generator_no_llm.py`. Between them those two drove three
provider branches — Anthropic, OpenAI, and "none" — and only the third could ever run: the
API-key substrate defaulted to `provider: none` on every installation, so the two model branches
were tested and never executed. They are gone with the substrate.

What survives is what the path actually does, and the properties below are the ones that were
already paid for once:

* scores are the FUSED scores, sorted, and the key is `score` — the servicer reads that name,
  and emitting `relevance` instead once made every source read 0.0 (M7);
* the answer carries the retrieved BODIES, not a prompt echo — the M7 audit found an answer
  truncated mid-UUID at ~100 characters;
* every retriever that contributed a row is named, not just the first (AF-21);
* an empty result says it is empty AND what was searched, because this project's own convention
  tells agents that an empty result is a fact they must not fill in from memory.
"""
from __future__ import annotations

from rag_service.assembler import AssembledContext, ContextChunk
from rag_service.evidence_answer import MAX_SOURCES, TOP_EXCERPTS, build_evidence_answer
from rag_service.router import QueryPath, RoutingDecision


def _routing(path: QueryPath = QueryPath.HYBRID) -> RoutingDecision:
    return RoutingDecision(
        path=path, confidence=0.9, reasoning="named entities and a semantic question",
        graph_queries=[], vector_queries=[],
    )


def _context(*chunks: ContextChunk, path: QueryPath = QueryPath.HYBRID) -> AssembledContext:
    return AssembledContext(
        chunks=list(chunks),
        total_tokens_estimate=100,
        query="q",
        routing=_routing(path),
    )


def _two_rows() -> AssembledContext:
    return _context(
        ContextChunk(
            content="state-service owns PostgreSQL app state (ADR-002/ADR-010).",
            source="graph",
            metadata={
                "fqn": "p::python_package/state_service",
                "file_path": "services/state-service",
            },
            relevance=0.85,
        ),
        ContextChunk(
            content="database-per-service convention: each service owns its store.",
            source="vector",
            metadata={"fqn": "p::knowledge/decision/db-per-service"},
            relevance=0.92,
        ),
    )


class TestWhatTheAnswerSays:
    def test_the_retrieved_bodies_are_in_the_answer(self) -> None:
        result = build_evidence_answer("Which services write to PostgreSQL?", _two_rows())

        assert "state-service owns PostgreSQL" in result.answer
        assert "database-per-service convention" in result.answer

    def test_it_states_that_nothing_was_synthesised(self) -> None:
        """The reader must not mistake a ranked dump for an answer somebody wrote."""
        result = build_evidence_answer("q", _two_rows())

        assert "No answer is synthesised" in result.answer

    def test_it_does_not_advertise_a_provider_to_configure(self) -> None:
        """The old fallback told the reader to configure an LLM. There is nothing to configure."""
        result = build_evidence_answer("q", _two_rows())

        assert "provider" not in result.answer.lower()
        assert "AI_COUNCIL_LLM" not in result.answer

    def test_it_says_how_many_rows_it_is_showing_of_how_many(self) -> None:
        """Five excerpts with no denominator read as "five is everything"."""
        rows = [
            ContextChunk(
                content=f"body {i}", source="vector", metadata={"fqn": f"p::e{i}"},
                relevance=1.0 - i / 100,
            )
            for i in range(TOP_EXCERPTS + 3)
        ]
        result = build_evidence_answer("q", _context(*rows))

        assert f"Showing {TOP_EXCERPTS} of {TOP_EXCERPTS + 3}" in result.answer

    def test_it_names_the_next_tool_to_call(self) -> None:
        """The FQNs are the actionable part; the answer says what takes them."""
        result = build_evidence_answer("q", _two_rows())

        assert "explore_entity" in result.answer or "brief_me_on" in result.answer

    def test_every_contributing_retriever_is_named(self) -> None:
        """A row both retrievers agreed on must not print as one of them (AF-21)."""
        both = ContextChunk(
            content="agreed row", source="graph", metadata={"fqn": "p::x"}, relevance=0.9,
            sources=("graph", "vector"),
        )

        result = build_evidence_answer("q", _context(both))

        assert "[graph+vector | p::x]" in result.answer


class TestTheEmptyAnswerIsAFact:
    def test_it_says_nothing_matched_rather_than_returning_nothing(self) -> None:
        result = build_evidence_answer("token expiry", _context())

        assert "Nothing in the knowledge base matched" in result.answer
        assert "token expiry" in result.answer

    def test_it_names_the_path_the_question_was_routed_down(self) -> None:
        """"Nothing matched" and "the retrieval never ran" must not look the same."""
        result = build_evidence_answer("q", _context(path=QueryPath.VECTOR))

        assert QueryPath.VECTOR.value in result.answer
        assert "named entities and a semantic question" in result.answer

    def test_it_tells_the_reader_to_widen_instead_of_inventing(self) -> None:
        """Whatever the page's closing sentence is, it refuses general knowledge and says
        what to try instead.

        Asserted on the two facts rather than on one phrasing: the sentence now has two forms
        (AF-260 — the page stops claiming an empty result is a FACT about the index when the
        index cannot match across writing systems), and a test pinned to one wording would
        have to be edited by whoever changes the other, which is how a test stops guarding and
        starts describing.
        """
        result = build_evidence_answer("q", _context())

        assert "general knowledge" in result.answer
        assert "grep_code" in result.answer

    def test_there_are_no_sources_to_show(self) -> None:
        assert build_evidence_answer("q", _context()).sources == []


class TestTheSources:
    def test_scores_are_the_fused_scores_sorted_under_the_key_the_servicer_reads(self) -> None:
        result = build_evidence_answer("q", _two_rows())

        assert [s["score"] for s in result.sources] == [0.92, 0.85]
        assert result.sources[0]["source"] == "vector"
        assert result.sources[1]["source"] == "graph"

    def test_file_path_travels_when_the_row_has_one(self) -> None:
        result = build_evidence_answer("q", _two_rows())

        by_fqn = {s["fqn"]: s for s in result.sources}
        assert by_fqn["p::python_package/state_service"]["file_path"] == "services/state-service"

    def test_one_fqn_appears_once_keeping_its_best_score(self) -> None:
        result = build_evidence_answer("q", _context(
            ContextChunk(content="a", source="graph", metadata={"fqn": "x"}, relevance=0.5),
            ContextChunk(content="b", source="vector", metadata={"fqn": "x"}, relevance=0.9),
        ))

        assert len(result.sources) == 1
        assert result.sources[0]["score"] == 0.9

    def test_a_row_without_an_fqn_is_not_offered_as_a_source(self) -> None:
        """An FQN is what makes a source followable; a row without one is only an excerpt."""
        result = build_evidence_answer("q", _context(
            ContextChunk(content="anonymous", source="graph", metadata={}, relevance=0.9),
        ))

        assert result.sources == []
        assert "anonymous" in result.answer

    def test_the_list_is_bounded(self) -> None:
        rows = [
            ContextChunk(
                content="b", source="vector", metadata={"fqn": f"p::e{i}"},
                relevance=1.0 - i / 100,
            )
            for i in range(MAX_SOURCES + 7)
        ]
        result = build_evidence_answer("q", _context(*rows))

        assert len(result.sources) == MAX_SOURCES
