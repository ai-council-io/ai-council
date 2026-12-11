from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from enum import Enum
from functools import lru_cache

logger = logging.getLogger(__name__)


class QueryPath(Enum):
    """Query routing path."""

    GRAPH = "graph"        # Structural queries: dependencies, relations, cycles
    VECTOR = "vector"      # Semantic search over code and documentation
    HYBRID = "hybrid"      # Combined: graph + vector


@dataclass
class RoutingDecision:
    """Query routing decision."""

    path: QueryPath
    confidence: float
    reasoning: str
    graph_queries: list[str]    # types of graph queries
    vector_queries: list[str]   # types of vector queries


# Keywords for determining query type
GRAPH_KEYWORDS: set[str] = {
    "depends", "dependency", "dependencies",
    "import", "imports",
    "calls", "called",
    "cycle", "cycles",
    "inherits", "inheritance",
    "structure",
    "module",
    "coupling",
}

VECTOR_KEYWORDS: set[str] = {
    "how", "what", "why",
    "similar", "like",
    "best practice",
}

# These keywords trigger HYBRID — they need semantic understanding AND graph data
HYBRID_KEYWORDS: set[str] = {
    "explain", "describe",
    "pattern",
    "smell",
    "quality",
    "analyze", "analysis",
    "metric", "metrics",
    "score",
    "violation",
}


@lru_cache(maxsize=512)
def _word_pattern(keyword: str) -> re.Pattern[str]:
    """A word-boundary matcher for one keyword, tolerating a plural.

    The plural is allowed because the keyword lists are written in one number and callers
    write in the other — "which modules import this" must still read as structural. It is
    an explicit suffix rather than a stemmer: `\\b<kw>s?\\b` still refuses `infrastructure`
    for `structure`, which is the whole point, and a stemmer here would be a second place
    where the meaning of a search quietly changes (the reason AM-4.2 kept its lexical table
    out of the router).
    """
    return re.compile(rf"\b{re.escape(keyword)}(?:e?s)?\b", re.IGNORECASE)


def _matches_word(keyword: str, text: str) -> bool:
    return _word_pattern(keyword).search(text) is not None


def _matches_any(keywords: tuple[str, ...], text: str) -> bool:
    return any(_matches_word(keyword, text) for keyword in keywords)


class QueryRouter:
    """Query router for graph, vector, or hybrid paths.

    Analyzes query text and determines the optimal path
    for retrieving context to answer the question.
    """

    def route(self, query: str) -> RoutingDecision:
        """Determine the route for a query.

        Args:
            query: user query text

        Returns:
            RoutingDecision with path, confidence, and reasoning
        """
        query_lower = query.lower()

        graph_score = self._score_keywords(query_lower, GRAPH_KEYWORDS)
        vector_score = self._score_keywords(query_lower, VECTOR_KEYWORDS)
        hybrid_score = self._score_keywords(query_lower, HYBRID_KEYWORDS)

        logger.debug(
            "Scoring: graph=%.2f, vector=%.2f, hybrid=%.2f, query='%s'",
            graph_score,
            vector_score,
            hybrid_score,
            query[:80],
        )

        graph_queries: list[str] = []
        vector_queries: list[str] = []

        # Hybrid keywords always force hybrid path — they need both
        # structural data and semantic context
        if hybrid_score > 0:
            path = QueryPath.HYBRID
            total = graph_score + vector_score + hybrid_score
            confidence = min(0.9, total / (total + 0.5))
            graph_queries = self._detect_graph_query_types(query_lower)
            if not graph_queries:
                graph_queries = ["entity_context"]
            vector_queries = ["semantic_search"]
            reasoning = "Analysis query requiring both graph structure and semantic context"
        elif graph_score > 0 and vector_score > 0:
            path = QueryPath.HYBRID
            confidence = min(graph_score, vector_score) / max(graph_score, vector_score)
            graph_queries = self._detect_graph_query_types(query_lower)
            vector_queries = ["semantic_search"]
            reasoning = "Query contains both structural and semantic elements"
        elif graph_score > vector_score:
            path = QueryPath.GRAPH
            confidence = graph_score / (graph_score + vector_score + 0.1)
            graph_queries = self._detect_graph_query_types(query_lower)
            reasoning = "Structural query: dependencies, relations, modules"
        elif vector_score > graph_score:
            path = QueryPath.VECTOR
            confidence = vector_score / (graph_score + vector_score + 0.1)
            vector_queries = ["semantic_search"]
            reasoning = "Semantic query: explanation, recommendations, search"
        else:
            # Default — hybrid path
            path = QueryPath.HYBRID
            confidence = 0.5
            graph_queries = ["entity_context"]
            vector_queries = ["semantic_search"]
            reasoning = "Could not determine query type, using hybrid path"

        return RoutingDecision(
            path=path,
            confidence=confidence,
            reasoning=reasoning,
            graph_queries=graph_queries,
            vector_queries=vector_queries,
        )

    def _score_keywords(self, text: str, keywords: set[str]) -> float:
        """Count keyword matches in the text, matching WORDS rather than substrings.

        A substring match here was not a rough edge, it was a wrong answer: `structure` is
        a GRAPH keyword and it sits inside `infrastructure`, so "how is the infrastructure
        layer organised?" scored as a structural query. On a question with no vector
        keyword to balance it that means `QueryPath.GRAPH`, and the vector half is then
        skipped entirely — the retrieval most likely to answer the question is turned off
        by a word the caller never wrote.
        """
        return float(sum(1 for keyword in keywords if _matches_word(keyword, text)))

    def _detect_graph_query_types(self, text: str) -> list[str]:
        """Detect which graph queries the question needs.

        The vocabulary is deliberately as narrow as the graph half's real repertoire. It
        used to distinguish dependencies from calls from inheritance, which read as three
        capabilities; in fact all three reached one RPC that ignored the edge types it was
        handed, so the distinction was decoration. Naming only what the graph can actually
        do differently keeps the handler registry honest, and the gate in
        `tests/unit/test_rag/test_graph_query_registry.py` holds the router and the registry
        to each other from the router's side.
        """
        types: list[str] = []
        if _matches_any(("cycle", "cyclic", "circular"), text):
            types.append("find_cycles")
        if _matches_any(("smell", "violation", "quality", "problem"), text):
            types.append("fetch_smells")
        # Everything structural the graph can answer about a named thing — its
        # dependencies, its callers, what it inherits, where it sits — comes from one
        # place, so intent words for those do not each need a query type.
        if not types or _matches_any(
            ("depend", "dependency", "dependencies", "import", "imports",
             "call", "calls", "inherit", "inherits", "structure", "module", "coupling"),
            text,
        ):
            types.append("entity_context")
        return types
