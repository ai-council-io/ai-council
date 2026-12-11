"""`ContextAssembler` ranks across sources by fusion, not raw score (AM-4.4.b).

`ContextAssembler` had no tests of its own — which is exactly why replacing its ranking
broke nothing, and also why the replacement needed these. The defect being fixed is
reproduced here with the real numbers the code assigns:

* every graph chunk gets a CONSTANT `relevance` — 0.85, or 0.9 for a smell detail
* every vector chunk gets its raw cosine, which on this corpus runs about 0.71–0.75

Sorting the combined list by `relevance` therefore put the entire graph list ahead of the
entire vector list on EVERY query, and `_trim_to_token_limit` cuts from the tail, so the
vector side was always the first thing dropped when a query ran tight on tokens.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from rag_service.assembler import ContextAssembler
from rag_service.router import QueryPath, RoutingDecision


def _routing(path: QueryPath) -> RoutingDecision:
    return RoutingDecision(
        path=path, confidence=1.0, reasoning="test",
        graph_queries=[], vector_queries=[],
    )


HYBRID = _routing(QueryPath.HYBRID)


def _graph(fqn: str) -> dict[str, Any]:
    return {"node": {"fqn": fqn, "type": "Class"}}


def _vector(fqn: str, score: float) -> dict[str, Any]:
    return {"id": fqn, "score": score, "payload": {"fqn": fqn, "text": f"body of {fqn}"}}


def _sources(chunks: list[Any]) -> list[str]:
    return [c.source for c in chunks]


def _fqns(chunks: list[Any]) -> list[str]:
    return [c.metadata.get("fqn") for c in chunks]


@pytest.mark.asyncio
class TestTheGraphSideNoLongerSweepsThePage:
    async def test_sources_interleave_instead_of_stacking(self) -> None:
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q",
            routing=HYBRID,
            graph_results=[_graph("g1"), _graph("g2"), _graph("g3")],
            vector_results=[_vector("v1", 0.75), _vector("v2", 0.73), _vector("v3", 0.71)],
        )
        sources = _sources(context.chunks)
        assert set(sources) == {"graph", "vector"}
        assert sources != ["graph", "graph", "graph", "vector", "vector", "vector"], (
            "the whole graph list still precedes the whole vector list"
        )

    async def test_the_top_vector_hit_beats_the_third_graph_result(self) -> None:
        """Under the old sort this was impossible for any query."""
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q",
            routing=HYBRID,
            graph_results=[_graph("g1"), _graph("g2"), _graph("g3")],
            vector_results=[_vector("v1", 0.75)],
        )
        order = _fqns(context.chunks)
        assert order.index("v1") < order.index("g3"), order

    async def test_a_smell_detail_no_longer_wins_by_carrying_0_9(self) -> None:
        """0.9 was the highest constant in the file, so smells always led the page."""
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q",
            routing=HYBRID,
            graph_results=[
                {"smell_detail": "god class", "node": {"fqn": "smelly"}},
                _graph("g2"),
            ],
            vector_results=[_vector("v1", 0.75), _vector("v2", 0.73)],
        )
        order = _fqns(context.chunks)
        assert order.index("v1") < order.index("g2"), order


@pytest.mark.asyncio
class TestRelevanceReportsWhatDecidedTheOrder:
    async def test_the_published_relevance_is_the_fused_score(self) -> None:
        """A caller reading `relevance` must see the number that ranked the chunk.

        Leaving the constant 0.85 in place would keep publishing a figure that no longer
        explains the position it appears in.
        """
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q",
            routing=HYBRID,
            graph_results=[_graph("g1")],
            vector_results=[_vector("v1", 0.75)],
        )
        for chunk in context.chunks:
            assert chunk.relevance not in (0.85, 0.9), (
                "a raw source constant survived into the published relevance"
            )
            assert 0 < chunk.relevance < 1

    async def test_scores_descend(self) -> None:
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q",
            routing=HYBRID,
            graph_results=[_graph(f"g{i}") for i in range(4)],
            vector_results=[_vector(f"v{i}", 0.7) for i in range(4)],
        )
        scores = [c.relevance for c in context.chunks]
        assert scores == sorted(scores, reverse=True)


@pytest.mark.asyncio
class TestRoutingAndEmptySources:
    async def test_a_graph_only_route_ignores_vector_results(self) -> None:
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q",
            routing=_routing(QueryPath.GRAPH),
            graph_results=[_graph("g1")],
            vector_results=[_vector("v1", 0.99)],
        )
        assert _sources(context.chunks) == ["graph"]

    async def test_a_silent_source_does_not_depress_the_survivor(self) -> None:
        """Renormalisation, observed through the assembler.

        The top chunk of a vector-only answer must score the same as it would if graph
        were never a configured source — otherwise `relevance` reports "less relevant"
        merely because the other side had nothing to say.
        """
        vector_only = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q", routing=HYBRID,
            graph_results=[], vector_results=[_vector("v1", 0.75), _vector("v2", 0.7)],
        )
        graph_only = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q", routing=HYBRID,
            graph_results=[_graph("g1"), _graph("g2")], vector_results=[],
        )
        assert vector_only.chunks[0].relevance == graph_only.chunks[0].relevance

    async def test_no_results_at_all_assembles_an_empty_context(self) -> None:
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q", routing=HYBRID, graph_results=[], vector_results=[],
        )
        assert context.chunks == []
        assert context.total_tokens_estimate == 0

    async def test_chunks_without_an_fqn_are_not_collapsed_together(self) -> None:
        """Graph rows carry no FQN for cycles and paths; they are still distinct rows."""
        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q",
            routing=HYBRID,
            graph_results=[{"cycle": "a -> b -> a"}, {"cycle": "c -> d -> c"}],
            vector_results=[],
        )
        assert len(context.chunks) == 2


#: Inputs that between them exercise every builder the assembler has, INCLUDING the shapes
#: whose identities overlap. The overlap is the point: `g_and_v` is one FQN found by both
#: sources, and `dup_in_graph` is one FQN arriving twice within a single source.
_MIXED_INPUTS: list[tuple[str, list[dict[str, Any]], list[dict[str, Any]]]] = [
    (
        "one fqn from both sources",
        [_graph("g_and_v")],
        [_vector("g_and_v", 0.74)],
    ),
    (
        "one fqn twice within one source",
        [_graph("dup_in_graph"), {"node": {"fqn": "dup_in_graph", "type": "Class"},
                                  "smell_detail": "Smell: long method (loc=99)"}],
        [],
    ),
    (
        "overlap, disjoint rows and rows with no fqn together",
        [_graph("g_and_v"), _graph("g_only"), {"cycle": "a -> b -> a"}],
        [_vector("g_and_v", 0.74), _vector("v_only", 0.71)],
    ),
]


def _bodies_that_went_in(
    graph_results: list[dict[str, Any]], vector_results: list[dict[str, Any]],
) -> set[str]:
    """Every non-empty body the assembler's OWN builders produce from this input.

    The expectation is computed by the producing side, not listed by whoever wrote the
    test. That is deliberate: the author who reintroduces a `break` in `_fuse` is exactly
    the author who would not think to add the case that catches it, and an author adding a
    fourth chunk builder gets it covered here without touching this file.
    """
    assembler = ContextAssembler(max_context_tokens=1_000_000)
    chunks = (
        [assembler._graph_result_to_chunk(item) for item in graph_results]
        + [assembler._vector_result_to_chunk(item) for item in vector_results]
    )
    return {chunk.content.strip() for chunk in chunks if chunk.content.strip()}


@pytest.mark.asyncio
class TestFusionNeverDeletesEvidence:
    """Fusion may reorder and merge. It may not throw a body away (AF-21).

    It used to. `_fuse` keyed chunks by FQN, kept the first source that had the key and
    `break`ed, so an FQN found by both retrievers lost one of its two bodies — always the
    vector one, decided by nothing but `dict` insertion order. The graph body for a plain
    node is a single line (`"Class: pkg.mod.Thing"`), so the trade was the retrieved source
    text against a type declaration, and `generator._format_context` reads one `content`
    per chunk, so the loss was total rather than merely a demotion.
    """

    @pytest.mark.parametrize(("label", "graph_results", "vector_results"), _MIXED_INPUTS)
    async def test_every_body_that_went_in_comes_out(
        self, label: str, graph_results: list[dict[str, Any]],
        vector_results: list[dict[str, Any]],
    ) -> None:
        context = await ContextAssembler(max_context_tokens=1_000_000).assemble(
            query="q", routing=HYBRID,
            graph_results=graph_results, vector_results=vector_results,
        )
        page = "\n".join(chunk.content for chunk in context.chunks)
        missing = [body for body in _bodies_that_went_in(graph_results, vector_results)
                   if body not in page]
        assert not missing, f"{label}: fusion deleted evidence — {missing}"

    async def test_the_vector_body_survives_an_fqn_collision(self) -> None:
        """The named case of AF-21, spelled out so the failure reads as itself."""
        context = await ContextAssembler(max_context_tokens=1_000_000).assemble(
            query="q", routing=HYBRID,
            graph_results=[_graph("shared")], vector_results=[_vector("shared", 0.74)],
        )
        assert len(context.chunks) == 1, "one identity must still be one row"
        assert "body of shared" in context.chunks[0].content, (
            "the text the vector search was performed for never reached the page"
        )
        assert "Class: shared" in context.chunks[0].content, (
            "the structural body was lost instead — the same defect, mirrored"
        )

    async def test_a_merged_row_names_every_contributor(self) -> None:
        context = await ContextAssembler(max_context_tokens=1_000_000).assemble(
            query="q", routing=HYBRID,
            graph_results=[_graph("shared")], vector_results=[_vector("shared", 0.74)],
        )
        chunk = context.chunks[0]
        assert set(chunk.sources) == {"graph", "vector"}
        assert chunk.source == chunk.sources[0], "`source` drifted from `sources`"

    async def test_a_single_source_row_names_only_itself(self) -> None:
        """Control: without this, `sources` could be hardcoded to both and still pass."""
        context = await ContextAssembler(max_context_tokens=1_000_000).assemble(
            query="q", routing=HYBRID,
            graph_results=[], vector_results=[_vector("v_only", 0.74)],
        )
        assert context.chunks[0].sources == ("vector",)

    async def test_metadata_from_both_sources_is_kept(self) -> None:
        """The vector row is the one that knows `file_path`; the graph row wins the fqn."""
        context = await ContextAssembler(max_context_tokens=1_000_000).assemble(
            query="q", routing=HYBRID,
            graph_results=[_graph("shared")],
            vector_results=[{
                "id": "shared", "score": 0.74,
                "payload": {"fqn": "shared", "text": "body", "file_path": "a/b.py"},
            }],
        )
        assert context.chunks[0].metadata.get("file_path") == "a/b.py"


class TestTheAssemblerHasNoModelInIt:
    """AM-4.6's reranker is gone, and this is the seam it would come back through.

    The reranker asked a model to score the head of the page. Its judge ran on the API-key
    substrate, which defaulted to `provider: none` — so the flag could be on and the reranker
    still never ran, which is the defect the audit recorded (AF-35). With the substrate removed
    (ADR-072) the ordering rule had no producer of judgements left, and both went.

    The structural half below is the part worth keeping: it is derived from the constructor
    rather than from a list of things that must not happen, so re-introducing an injected model
    client fails HERE, next to the reason, instead of somewhere downstream.
    """

    def test_the_assembler_takes_no_model_client(self) -> None:
        params = list(inspect.signature(ContextAssembler.__init__).parameters)

        assert params == ["self", "max_context_tokens"], (
            "the assembler grew a parameter — if it is a model client, note that this service "
            "holds no LLM key (ADR-072) and model work runs on the host agent substrate"
        )

    @pytest.mark.asyncio
    async def test_the_fused_order_is_what_the_caller_receives(self) -> None:
        """No stage reorders the page after fusion, so the fused score explains the order."""
        graph = [_graph(f"g{i}") for i in range(3)]
        vector = [_vector(f"v{i}", 0.75 - i / 100) for i in range(3)]

        context = await ContextAssembler(max_context_tokens=100_000).assemble(
            query="q", routing=HYBRID, graph_results=graph, vector_results=vector,
        )

        scores = [chunk.relevance for chunk in context.chunks]
        assert scores == sorted(scores, reverse=True)
