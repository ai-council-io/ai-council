from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from ai_council_shared.ranking import fuse_ranked_sources
from ai_council_shared.vector_collections import collection_kind

from rag_service.config import settings
from rag_service.evidence_merge import ContextChunk, merge_evidence
from rag_service.relevance import AnchorCoverage, LexicalCoverage, RelevanceReport
from rag_service.router import QueryPath, RoutingDecision

logger = logging.getLogger(__name__)

#: Re-exported: every caller and test imports it from here, and the merge semantics it
#: carries are defined next to the function that performs them.
__all__ = ["AssembledContext", "ContextAssembler", "ContextChunk"]


@dataclass
class AssembledContext:
    """The rows retrieved for one question, fused into a single ranking.

    "Context" is what it was called when an LLM prompt was its destination. Its destination is
    now the reader — an agent or a person (ADR-072) — and the name stayed because it is what
    every caller and test imports.
    """

    chunks: list[ContextChunk]
    total_tokens_estimate: int
    query: str
    routing: RoutingDecision
    #: Sections of the retrieval that could NOT be read, one marker each. Load-bearing since
    #: the relevance bar went in: an empty `chunks` used to be impossible, so nothing had to
    #: distinguish "nothing cleared the bar" from "the retriever never answered". It is now
    #: possible, and the two readings lead an agent to opposite actions.
    degraded: list[dict[str, str]] = field(default_factory=list)
    #: What the relevance floor refused on the way here. An empty `chunks` says nothing on its
    #: own; this says whether the bar was the reason, and by how much it was missed.
    relevance: RelevanceReport = field(default_factory=RelevanceReport)
    #: Which of the question's words name nothing indexed here. Filled only when the answer is
    #: empty — the one signal that can refuse a well-formed nonsense question, and the one the
    #: relevance floor provably cannot supply (AF-198).
    coverage: LexicalCoverage = field(default_factory=LexicalCoverage)
    #: Which of the question's identifiers the graph half never looked up. A cap that cut them
    #: is not a degradation and must not travel as one, or every four-identifier question would
    #: report a half that could not be read (AF-104).
    anchors: AnchorCoverage = field(default_factory=AnchorCoverage)


def _rank_of(keys: list[str], key: str) -> int:
    """Position of ``key`` in one source's ranking, or last if that source lacks it."""
    try:
        return keys.index(key)
    except ValueError:
        return len(keys)


class ContextAssembler:
    """Context assembler from multiple sources.

    Receives data from graph-service and vector-service, ranks
    fragments, and builds the final context within token limits.
    """

    # Rough estimate: 1 token ~ 4 chars
    CHARS_PER_TOKEN: int = 4

    def __init__(self, max_context_tokens: int | None = None) -> None:
        self._max_tokens = max_context_tokens or settings.max_context_tokens

    async def assemble(
        self,
        query: str,
        routing: RoutingDecision,
        graph_results: list[dict[str, Any]] | None = None,
        vector_results: list[dict[str, Any]] | None = None,
        degraded: list[dict[str, str]] | None = None,
        relevance: RelevanceReport | None = None,
        anchors: AnchorCoverage | None = None,
    ) -> AssembledContext:
        """Assemble context from graph and vector results.

        Args:
            query: original user query
            routing: routing decision
            graph_results: results from graph-service
            vector_results: results from vector-service
            degraded: markers for the halves that could not be read; carried through
                untouched, because the only thing this layer could add is a guess
            relevance: what the relevance floor refused upstream, carried for the same reason

        Returns:
            AssembledContext with ranked fragments
        """
        per_source: dict[str, list[ContextChunk]] = {}

        # Process graph results
        if graph_results and routing.path in (QueryPath.GRAPH, QueryPath.HYBRID):
            per_source["graph"] = [
                self._graph_result_to_chunk(item) for item in graph_results
            ]

        # Process vector results
        if vector_results and routing.path in (QueryPath.VECTOR, QueryPath.HYBRID):
            per_source["vector"] = [
                self._vector_result_to_chunk(item) for item in vector_results
            ]

        chunks = self._fuse(per_source)

        # Trim to token limit
        trimmed_chunks = self._trim_to_token_limit(chunks)

        total_tokens = self._estimate_tokens(trimmed_chunks)

        logger.info(
            "Context assembled: %d chunks, ~%d tokens (from %d source chunks)",
            len(trimmed_chunks),
            total_tokens,
            len(chunks),
        )

        return AssembledContext(
            chunks=trimmed_chunks,
            total_tokens_estimate=total_tokens,
            query=query,
            routing=routing,
            degraded=list(degraded or []),
            relevance=relevance or RelevanceReport(),
            anchors=anchors or AnchorCoverage(),
        )

    def _fuse(self, per_source: dict[str, list[ContextChunk]]) -> list[ContextChunk]:
        """Rank chunks across sources by rank fusion, not by their raw scores (AM-4.4.b).

        Sorting the combined list by `relevance` never compared relevance: graph chunks
        carry a CONSTANT 0.85 (0.9 for smell details) while vector chunks carry a raw
        cosine that runs about 0.71–0.75 on this corpus. Every graph chunk therefore
        outranked every vector chunk on every query, and since `_trim_to_token_limit` cuts
        from the tail, the vector side was always the first thing dropped.

        Each chunk's `relevance` is overwritten with its fused score, so what a caller
        reads as relevance is the number that actually decided the order. Leaving the old
        constant in place would keep publishing a figure that no longer explains anything.

        Fusion REORDERS and MERGES; it never deletes (AF-21). Every body that comes in
        leaves again, in some row of the result, and
        `test_assembler_fusion.py::TestFusionNeverDeletesEvidence` derives that from the
        input set rather than from a list of cases — the author who reintroduces a `break`
        here will not also remember to add the case that catches it.
        """
        # Index by identity within a source. Several rows of ONE source can share an
        # identity too (the same entity arriving as a smell detail and as a node), and they
        # are evidence about the same thing just as much as two sources are, so they are
        # collected rather than dropped.
        indexed: dict[str, dict[str, list[ContextChunk]]] = {}
        ranked: dict[str, list[str]] = {}
        for source, chunks in per_source.items():
            keys: list[str] = []
            by_key: dict[str, list[ContextChunk]] = {}
            for position, chunk in enumerate(chunks):
                key = str(chunk.metadata.get("fqn") or "") or f"{source}#{position}"
                if key not in by_key:
                    by_key[key] = []
                    keys.append(key)
                by_key[key].append(chunk)
            indexed[source] = by_key
            ranked[source] = keys

        fused: list[ContextChunk] = []
        for key, score in fuse_ranked_sources(ranked):
            # Best-ranked contributor first: `fuse_ranked_sources` returns keys in fused
            # order, and within a key the source that placed it earlier in its own list is
            # the one whose evidence earned the row. That is the order `merge_evidence`
            # documents as its contract.
            contributors = [
                chunk
                for source in sorted(ranked, key=lambda s: _rank_of(ranked[s], key))
                for chunk in indexed[source].get(key, [])
            ]
            if not contributors:
                continue
            merged = merge_evidence(contributors)
            merged.relevance = score
            fused.append(merged)
        return fused

    def _graph_result_to_chunk(self, item: dict[str, Any]) -> ContextChunk:
        """Transform a graph result into a context chunk."""
        content_parts: list[str] = []
        fqn = ""

        # Pre-formatted smell detail from fetch_smells query
        if "smell_detail" in item:
            fqn = item.get("node", {}).get("fqn", "")
            return ContextChunk(
                source="graph",
                content=item["smell_detail"],
                metadata={"fqn": fqn, **item},
                relevance=0.9,  # Smell details are highly relevant
            )

        if "cycle" in item or "path" in item:
            # Cycle or path data — format as dependency chain
            cycle_data = item.get("cycle") or item.get("path", "")
            content_parts.append(f"Dependency chain: {cycle_data}")

        if "node" in item:
            node = item["node"]
            fqn = node.get("fqn", "unknown")
            node_type = node.get("type", "unknown")
            content_parts.append(f"{node_type}: {fqn}")

        if "properties" in item:
            props = item["properties"]
            # Format properties selectively — skip internal/empty ones
            useful_props = {
                k: v for k, v in props.items()
                if v and k not in ("project_id", "embedding_id")
            }
            if useful_props:
                props_str = ", ".join(f"{k}={v}" for k, v in useful_props.items())
                content_parts.append(f"  Properties: {props_str}")

        if "edges" in item:
            for edge in item["edges"]:
                content_parts.append(
                    f"  -> {edge.get('type', 'RELATES_TO')} -> {edge.get('target', '?')}"
                )

        content = "\n".join(content_parts) if content_parts else str(item)

        return ContextChunk(
            source="graph",
            content=content,
            metadata={"fqn": fqn, **item},
            relevance=0.85,  # Graph results — high structural accuracy
        )

    def _vector_result_to_chunk(self, item: dict[str, Any]) -> ContextChunk:
        """Transform a vector result into a context chunk.

        Everything the index stored travels with the row (AF-101). Three keys used to
        survive — `id`, `fqn`, `file_path` — and the rest of the payload was dropped on the
        floor, which cost more than tidiness: `title`, `type` and `chunk_type` are exactly
        what tells a reader that `knowledge/decision/<32 hex>` is a written architectural
        decision called something. Without them the answer could only print the hash.

        The structural half brings its own fields through `**item`, so the halves were
        asymmetric in what they carried, and `merge_evidence` then took the graph side's
        word for every key it happened to have.

        `_reserved` keys are the ones this function itself owns; a payload that carries one
        must not overwrite the value derived here.
        """
        payload = item.get("payload", {})
        content = payload.get("text", payload.get("content", str(payload)))
        score = item.get("score", 0.0)

        metadata: dict[str, Any] = {
            key: value
            for key, value in payload.items()
            if key not in ("text", "content", "fqn", "file_path")
        }
        metadata.update({
            "id": item.get("id"),
            "fqn": payload.get("fqn"),
            "file_path": payload.get("file_path"),
            # The COSINE, kept where fusion cannot reach it. `_fuse` overwrites
            # `chunk.relevance` with `1/(60 + rank)` — correct, because that is what decided
            # the order — but it also destroyed the only number on the page that says how
            # WELL a row matched. Losing it is why the answer had to tell readers its score
            # could not be used to judge relevance, which left them judging nothing (AF-143).
            "similarity": float(score),
        })
        # The model that scored the row (ADR-199) — what its `similarity` is read on.
        if item.get("model"):
            metadata["model"] = item["model"]
        collection = item.get("collection")
        if collection:
            # What KIND of thing this row is, in one word, decided by where it was stored
            # rather than guessed from its FQN. The reader needs it to tell a written
            # decision from a parsed class before opening either.
            metadata["collection"] = collection
            metadata["kind"] = collection_kind(str(collection))

        return ContextChunk(
            source="vector",
            content=content,
            metadata=metadata,
            relevance=score,
        )

    def _trim_to_token_limit(self, chunks: list[ContextChunk]) -> list[ContextChunk]:
        """Trim chunks to the token limit."""
        result: list[ContextChunk] = []
        current_tokens = 0

        for chunk in chunks:
            chunk_tokens = len(chunk.content) // self.CHARS_PER_TOKEN
            if current_tokens + chunk_tokens > self._max_tokens:
                # Trim the last chunk if possible
                remaining = self._max_tokens - current_tokens
                if remaining > 100:  # minimum 100 tokens for a chunk
                    trimmed_content = chunk.content[: remaining * self.CHARS_PER_TOKEN]
                    result.append(
                        ContextChunk(
                            source=chunk.source,
                            content=trimmed_content,
                            metadata=chunk.metadata,
                            relevance=chunk.relevance,
                            sources=chunk.sources,
                        )
                    )
                break
            result.append(chunk)
            current_tokens += chunk_tokens

        return result

    def _estimate_tokens(self, chunks: list[ContextChunk]) -> int:
        """Estimate total token count."""
        total_chars = sum(len(c.content) for c in chunks)
        return total_chars // self.CHARS_PER_TOKEN
