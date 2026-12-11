from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from dataclasses import field as dc_field
from typing import Any, Protocol

import redis.asyncio as redis
from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    GetEntityContextRequest,
    GraphServiceStub,
    SearchEntitiesRequest,
)
from ai_council_proto.ai_council.graph.v1 import (
    QueryRequest as GraphQueryRequest,
)
from ai_council_proto.ai_council.vector.v1 import (
    SearchRequest,
    TextSearchRequest,
    VectorServiceStub,
)
from ai_council_shared.degradation import Fetched, degraded_marker, gather_sections
from ai_council_shared.embedding_model import model_that_answered
from ai_council_shared.graph_labels import governed_exclusion, node_type_expr, project_scope_match
from ai_council_shared.graph_query import query_rows
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
)
from ai_council_shared.identifier_tokens import tokenize_identifier
from ai_council_shared.knowledge_visibility import (
    ReaderLine,
    admitted,
    is_knowledge_fqn,
    point_revision,
    visible_knowledge_fqns,
)
from ai_council_shared.retrieval_floors import relevance_floor_for_model
from ai_council_shared.testness import is_test_fqn
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION, SEARCHABLE_COLLECTIONS

from rag_service.assembler import ContextAssembler
from rag_service.config import settings
from rag_service.evidence_answer import build_evidence_answer
from rag_service.query_variants import (
    QueryVariants,
    expand_question,
    merge_vector_streams,
)
from rag_service.relevance import (
    AnchorCoverage,
    LexicalCoverage,
    RelevanceReport,
)
from rag_service.router import QueryPath, QueryRouter, RoutingDecision

logger = logging.getLogger(__name__)

# Cypher templates for graph queries
# Node types are read through `node_type_expr`: every node carries the marker `:Entity`, and
# `labels(n)[0]` answers it as often as not (tests/unit/test_architecture/test_no_query_reads_a_first_label.py).
#
# A project's nodes are found through its index, never through the store. Written with an unlabelled
# `(a {project_id: $project_id})`, the cycle read planned on the stand (2026-10-24, 6.4 M nodes) as an
# AllNodesScan: keycloak's took 46.6 s and 104.6 M db hits, through `Entity(project_id)` 25.6 s. What is
# left is the walk itself — every path of up to six hops from each of the project's nodes, 98 M db hits —
# which no index removes. The `Query` RPC's plan guard reads an `:Entity` match as broad unless it names
# the governed labels it leaves alone (ADR-117).
FIND_CYCLES_CYPHER = (
    "MATCH path = (a:Entity)-[:DEPENDS_ON|IMPORTS*2..6]->(a) USING INDEX a:Entity(project_id) "
    f"WHERE a.project_id = $project_id AND {governed_exclusion('a')} "
    "WITH path, [n IN nodes(path) | n.fqn] AS fqns, "
    f"[n IN nodes(path) | {node_type_expr('n')}] AS types, "
    "[r IN relationships(path) | type(r)] AS edge_types "
    "RETURN fqns AS cycle, types AS node_types, edge_types LIMIT 10"
)

# Fetch smells with affected entities and their actual import/dependency chains
# Uses CONTAINS*0..2 to look into children of affected packages
# The smells through `Entity(project_id)`: `ArchSmell` has no project index, so `(s:ArchSmell
# {project_id})` read every smell of every project (348 137 on the stand, 2026-10-24) to find one's.
SMELLS_WITH_CONTEXT_CYPHER = (
    f"{project_scope_match('s', 'ArchSmell', project='$project_id')}AND {governed_exclusion('s')} "
    "MATCH (s)-[:DETECTED_IN]->(e) "
    "OPTIONAL MATCH (e)-[:CONTAINS*0..2]->(m)-[r:DEPENDS_ON|IMPORTS]->(t) "
    "WHERE t.project_id = $project_id AND t.fqn <> m.fqn "
    "RETURN s.fqn AS smell_fqn, s.smell_type AS smell_type, "
    "s.description AS description, s.severity AS severity, "
    "e.fqn AS entity_fqn, m.fqn AS source_fqn, "
    "type(r) AS rel_type, t.fqn AS target_fqn "
    "LIMIT 80"
)

# Fetch children of modules imported by smell-affected entities.
# Shows what already exists (e.g. interfaces in domain.ports) so the LLM
# can give precise refactoring advice instead of suggesting to create
# abstractions that already exist.
#
# The named smells by the project's own `(project_id, fqn)` index (ADR-220): one seek per name. SEEK,
# because a plain `USING INDEX` may be satisfied by a scan of the whole index.
SMELL_NEIGHBORS_CYPHER = (
    "MATCH (s:Entity) USING INDEX SEEK s:Entity(project_id, fqn) "
    "WHERE s.project_id = $project_id AND s.fqn IN $smell_fqns AND s:ArchSmell "
    f"AND {governed_exclusion('s')} "
    "MATCH (s)-[:DETECTED_IN]->(e) "
    "MATCH (e)-[:CONTAINS*0..2]->(m)-[:DEPENDS_ON|IMPORTS]->(t {project_id: $project_id}) "
    "WHERE t.fqn <> m.fqn "
    "OPTIONAL MATCH (t)-[:CONTAINS]->(child) "
    f"RETURN DISTINCT t.fqn AS target_fqn, {node_type_expr('t')} AS target_type, "
    f"collect(DISTINCT {{fqn: child.fqn, type: {node_type_expr('child')}, name: child.name}}) AS children "
    "LIMIT 50"
)

#: The module-structure block is a hint about what already exists, so the model does not
#: propose creating an interface that is already there. It is NOT an inventory of the
#: project, and left unbounded that is what it became: measured on this project it was
#: ~31 000 characters, which crowded 55 chunks off the page on its own. A sample serves the
#: purpose; the whole project defeats it by displacing everything else.
MAX_STRUCTURE_LINES = 10
MAX_CHILDREN_PER_MODULE = 8

#: Dependency-evidence lines per smell. The Cypher returns up to 80 rows and each renders
#: two full FQNs, so an uncapped list is a few hundred characters per line — the same
#: displacement as the structure block, arrived at from the other direction.
MAX_EVIDENCE_LINES = 6

#: Vector collections to search. Derived from the shared registry, never listed here: the
#: hand-written version of this line read `["code_elements", "architecture", "quality"]` and
#: omitted the collection holding the project's own written knowledge, so `ask_question` —
#: the tool whose docstring promises "the EVIDENCE the knowledge base holds" — was
#: structurally incapable of returning a knowledge entry. Measured live 2026-08-19: 1477
#: knowledge points invisible to it, and three other readers making the same omission
#: independently (AF-144).
VECTOR_COLLECTIONS = list(SEARCHABLE_COLLECTIONS)

#: Words never worth reporting as absent. They are function words: telling a reader that `the`
#: names nothing in their project is noise that buries the one word that matters.
_COVERAGE_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "does", "did", "how", "why",
    "what", "where", "when", "who", "which", "are", "was", "were", "has", "have", "had", "can",
    "not", "but", "its", "his", "her", "their", "our", "your", "you", "get", "got", "use",
    "used", "any", "all", "one", "two", "there", "here", "them", "they", "then", "than",
})

#: How many entities of the question the graph half will describe. The graph side shares
#: one token budget with the vector side, and an entity card is worth roughly ten vector
#: rows, so this is a budget decision rather than a relevance one.
MAX_ANCHORS = 3

#: How many neighbours of an anchor are printed per relation. Whatever is dropped is said
#: out loud in the chunk, because a truncated list that does not admit it reads as a
#: complete one — which is how "this class depends on nothing else" gets asserted.
MAX_NEIGHBOURS_PER_RELATION = 8



@dataclass(frozen=True)
class VectorFetch:
    """What the vector half brings back: the rows that cleared the bar, and what the bar did.

    Two values rather than one because an empty `rows` has two very different causes, and the
    answer has to tell them apart: nothing was found at all, or things were found and none of
    them was similar enough. The report is returned rather than stashed on the servicer —
    `answer_question` serves concurrent questions on one instance, so per-request state on
    `self` is a race, not a shortcut.
    """

    rows: list[dict[str, Any]] = dc_field(default_factory=list)
    relevance: RelevanceReport = dc_field(default_factory=RelevanceReport)


@dataclass(frozen=True)
class AnchorResult:
    """The FQNs the question resolved to, and what the anchor cap never asked about."""

    fqns: tuple[str, ...] = ()
    coverage: AnchorCoverage = dc_field(default_factory=AnchorCoverage)


@dataclass(frozen=True)
class GraphFetch:
    """The graph half's payload, shaped like `VectorFetch`: rows plus what was left out.

    The coverage rides here rather than in `degraded` on purpose. A cap that did its job is
    not a degradation, and conflating the two would make every question with four identifiers
    report a degraded retrieval — which is how the signal that means "a half could not be
    read" turns into background noise.
    """

    rows: list[dict[str, Any]] = dc_field(default_factory=list)
    anchors: AnchorCoverage = dc_field(default_factory=AnchorCoverage)


@dataclass(frozen=True)
class GraphQueryContext:
    """What the graph half knows about the question it is answering.

    Handlers take this instead of a bare ``project_id``, and the reason is the defect this
    replaced: every handler used to receive only the project, so every handler answered the
    same question regardless of what was asked — one of them by returning fifty arbitrary
    nodes. A handler that cannot see the question cannot answer it, and the registry gate
    checks the signature so the next handler cannot be written without one.

    ``anchors`` are the FQNs the question resolved to. Empty means the question named
    nothing this project contains, and a handler that needs a starting point must then
    return nothing rather than choose one for the reader.
    """

    project_id: str
    question: str
    variants: QueryVariants
    anchors: tuple[str, ...]


def _extract_string_value(v: object) -> str:
    """Extract string value from a gRPC Value or plain object."""
    string_value = getattr(v, "string_value", None)
    if string_value is not None:
        return str(string_value)
    return str(v) if v else ""


class RAGServiceServicer:
    """Core RAG pipeline servicer.

    Handles user questions: routes the query, fetches context from
    graph-service and vector-service, and returns the retrieved evidence.
    """

    def __init__(
        self,
        router: QueryRouter,
        assembler: ContextAssembler,
        redis_client: redis.Redis | None = None,
    ) -> None:
        self._router = router
        self._assembler = assembler
        self._redis = redis_client

    async def answer_question(
        self, project_id: str, question: str, use_cache: bool = True, *, line: ReaderLine,
    ) -> dict[str, Any]:
        """Process a user question through the RAG pipeline.

        Args:
            project_id: project identifier
            question: question text
            use_cache: whether to use Redis cache
            line: where the asker stands; the knowledge rows are the ones this line sees (BR-4.5b)

        Returns:
            Dict with answer, sources, and metadata
        """
        # Check cache
        cache_key = self._make_cache_key(project_id, question, line)
        if use_cache and self._redis:
            cached = await self._redis.get(cache_key)
            if cached:
                logger.info("Cache hit: project=%s", project_id)
                return json.loads(cached)

        # Step 1: route the query
        routing = self._router.route(question)
        logger.info(
            "Routing: path=%s, confidence=%.2f",
            routing.path.value,
            routing.confidence,
        )

        # Step 2: fetch data from graph and vector services. Both halves read the same
        # expansion, so the entities the question named anchor the graph side instead of
        # being computed and used by nobody.
        #
        # Collected through `gather_sections` rather than two awaits, so a half that
        # reaches the answer cannot skip declaring that it failed — the same construction
        # that stopped the briefing handlers swallowing outages (AF-6…AF-8). Running them
        # concurrently is a side benefit, not the reason.
        variants = expand_question(question)
        sections, markers = await gather_sections(
            graph=self._fetch_graph_data(project_id, question, variants, routing),
            vector=self._fetch_vector_data(project_id, question, variants, routing, line=line),
        )

        # Step 3: assemble context
        context = await self._assembler.assemble(
            query=question,
            routing=routing,
            graph_results=sections["graph"].entries.rows,
            vector_results=sections["vector"].entries.rows,
            degraded=markers,
            relevance=sections["vector"].entries.relevance,
            anchors=sections["graph"].entries.anchors,
        )

        # Step 3b: ask the exact index which of the question's words name nothing here.
        #
        # On EVERY page, not only an empty one, and the first version of this got that wrong.
        # The live probe that motivated AF-198 — `zzqxplfhbwv nonexistent entity name` — does
        # not come back empty: two of its three words are ordinary corpus vocabulary, so it
        # returns forty rows about `*Entity` classes at cosine 0.71. That page is exactly where
        # a reader needs to be told which of their words named nothing, and an empty-only check
        # would never fire on it. A cheap lookup that only runs when it cannot help is not a
        # saving.
        if not markers:
            context = replace(
                context, coverage=await self._lexical_coverage(project_id, question),
            )

        # Step 4: build the answer from the evidence — nothing is synthesised here
        evidence = build_evidence_answer(question, context)

        result = {
            "answer": evidence.answer,
            "sources": evidence.sources,
            "degraded": markers,
            "routing": {
                "path": routing.path.value,
                "confidence": routing.confidence,
                "reasoning": routing.reasoning,
            },
        }

        # Save to cache — but NEVER a degraded answer. Caching one would keep serving the
        # outage for `cache_ttl_seconds` after the peer came back, and the marker would age
        # into a claim about a system that is now healthy. An incomplete answer is worth
        # returning once; it is not worth remembering.
        if use_cache and self._redis and not markers:
            await self._redis.setex(
                cache_key,
                settings.cache_ttl_seconds,
                json.dumps(result),
            )

        return result

    #: Words looked up before the answer gives up. A question with a dozen content words is
    #: not made clearer by naming all of them, and each word costs one lookup per collection.
    _MAX_COVERAGE_TERMS = 6

    #: The whole coverage check's allowance, and the deadline on each of its calls.
    #:
    #: ONE constant for both, so the transport cannot outlive the budget — the relationship the
    #: deadline convention asks to be pinned rather than the numbers. It is deliberately BELOW
    #: `DEFAULT_GRPC_TIMEOUT_S`, which is the one direction that convention's four cases do not
    #: cover, so the reason is written here: this check is an ADORNMENT on an answer that is
    #: already assembled. Its failure mode is "not checked", which is a correct and honest
    #: outcome; holding a finished answer for two minutes to decorate it is not. A hung
    #: vector-service must cost this page five seconds, not the generic liveness guard.
    _COVERAGE_BUDGET_S = 5.0

    async def _lexical_coverage(self, project_id: str, question: str) -> LexicalCoverage:
        """Which of the question's words match no name or title in this project.

        Uses `TextSearch`, i.e. the same whole-token index the writer stamped, and the same
        tokenizer — asking a different question of a different index would produce a confident
        statement about something else.

        Fails CLOSED into "not checked" rather than into "everything is absent": an unreachable
        vector-service must not be able to tell a reader that their vocabulary does not exist
        here. That is the inversion this whole tier is about, and it would be a particularly
        expensive one to get wrong, because the sentence sounds authoritative.
        """
        found = [t for t in tokenize_identifier(question) if t not in _COVERAGE_STOPWORDS]
        # ASKED ORDER, not the tokenizer's. `tokenize_identifier` returns a SORTED tuple — the
        # right contract for indexing, where order carries nothing — and truncating it drops
        # the words latest in the ALPHABET rather than the words asked last. That is a
        # systematic bias, not an arbitrary one: the same words lose every time. It cost this
        # mechanism its own founding probe, `zzqxplfhbwv`, which sorts last in any question
        # that contains it and was therefore never once looked up on a question of seven
        # content words.
        lowered = question.lower()
        found.sort(key=lambda t: (lowered.find(t) if t in lowered else len(lowered), t))
        terms = found[: self._MAX_COVERAGE_TERMS]
        dropped = len(found) - len(terms)
        if not terms:
            return LexicalCoverage()

        stub, channel = create_stub(VectorServiceStub, settings.vector_service_host)
        try:

            async def occurs(term: str) -> bool:
                """True when ``term`` names something in any collection of this project."""
                for collection in VECTOR_COLLECTIONS:
                    resp = await stub.text_search(
                        TextSearchRequest(
                            collection_name=collection,
                            query=term,
                            limit=1,
                            project_id=project_id,
                        ),
                        timeout=self._COVERAGE_BUDGET_S,
                    )
                    if resp.results:
                        return True
                return False

            # Concurrently, because this now runs on every answered question rather than only
            # on an empty one: the terms are independent and the whole check is a payload-index
            # lookup, so its cost is one round trip rather than one per word.
            present = await asyncio.wait_for(
                asyncio.gather(*(occurs(term) for term in terms)),
                timeout=self._COVERAGE_BUDGET_S,
            )
            absent = [term for term, found in zip(terms, present, strict=True) if not found]
        except Exception:
            # TimeoutError included, and it lands here on purpose: a check that did not finish
            # has not established that anything is absent, so it reports "not checked" like any
            # other failure. Claiming absence on a timeout would be the loudest possible way to
            # be wrong.
            logger.warning("Lexical coverage lookup failed; not claiming coverage", exc_info=True)
            return LexicalCoverage()
        finally:
            await close_channel_safely(channel)

        return LexicalCoverage(
            terms_checked=len(terms), absent=tuple(absent), checked=True,
            terms_dropped=dropped,
        )

    async def _fetch_graph_data(
        self,
        project_id: str,
        question: str,
        variants: QueryVariants,
        routing: RoutingDecision,
    ) -> Fetched[GraphFetch]:
        """Fetch data from graph-service via gRPC, for the question that was asked.

        The graph half answers the question or answers nothing. It used to have a third
        option — dumping fifty arbitrary nodes of the project when it did not recognise the
        routing decision — and that was strictly worse than silence: the rows carry no FQN,
        so rank fusion keys them positionally and interleaves them with real results at
        weight 0.5, and the token trim then drops real vector rows to make room. Measured
        on this project before the fix: 27 126 characters of such dumps against 5 732
        characters of retrieved text, and 25 vector chunks discarded to fit them.

        "Answers nothing" and "could not be reached" are now different answers. They used to
        be the same `[]`, which was survivable only while every question returned rows
        anyway; with a relevance bar in front of the fusion, an unreachable graph-service
        would otherwise reach the caller as "the project contains nothing about this".

        A single failed query type degrades that section, not the whole half: the other
        query types still ran, and their rows are real.
        """
        if routing.path == QueryPath.VECTOR:
            # The graph half did not run, so it left nothing out — an empty report, not a
            # zero drop, which are the same value and different statements.
            return Fetched.ok(GraphFetch())

        results: list[dict[str, Any]] = []
        marker: dict[str, str] | None = None
        # Bound BEFORE the try, because the return below runs after `finally` and a failure
        # anywhere above the assignment would otherwise reach it unbound. An empty report is
        # also the truthful value there: nothing was asked, so nothing was left out.
        anchor_coverage = AnchorCoverage()
        stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
        try:
            resolved = await _resolve_anchors(stub, project_id, variants)
            marker = resolved.degraded
            anchors = resolved.entries.fqns
            anchor_coverage = resolved.entries.coverage
            context = GraphQueryContext(
                project_id=project_id,
                question=question,
                variants=variants,
                anchors=anchors,
            )
            for query_type in routing.graph_queries:
                handler = _GRAPH_QUERY_HANDLERS.get(query_type)
                if handler is None:
                    # Not defensive silence: the router and this registry are held to each
                    # other by a test derived from the router's own vocabulary, so reaching
                    # here means that gate was bypassed. Say so instead of substituting an
                    # answer to a question nobody asked.
                    logger.error(
                        "No graph handler for routed query type %r — skipping", query_type,
                    )
                    continue
                try:
                    results.extend(await handler(self, stub, context))
                except Exception as exc:
                    logger.warning(
                        "Graph query failed: type=%s, project=%s",
                        query_type, project_id, exc_info=True,
                    )
                    marker = marker or degraded_marker("graph", query_type, exc)
            logger.info(
                "Graph fetch complete: %d results from queries=%s, anchors=%d",
                len(results), routing.graph_queries, len(anchors),
            )
        except Exception as exc:
            logger.exception(
                "Failed to connect to graph-service at %s",
                settings.graph_service_host,
            )
            # The whole half is gone, so whatever a query type reported is subsumed: the
            # caller needs one true sentence, not two overlapping ones.
            marker = degraded_marker("graph", settings.graph_service_host, exc)
        finally:
            await close_channel_safely(channel)
        return Fetched(entries=GraphFetch(rows=results, anchors=anchor_coverage), degraded=marker)

    async def _fetch_vector_data(
        self,
        project_id: str,
        question: str,
        variants: QueryVariants,
        routing: RoutingDecision,
        *, line: ReaderLine,
    ) -> Fetched[VectorFetch]:
        """Fetch data from vector-service via gRPC.

        Searches across all vector collections, each probe's rows cut by the relevance floor of
        the model that scored them (ADR-199) so that what reaches the page is what CLEARED the
        bar rather than the best of whatever there was. The bar has to be applied here and not
        after fusion: fusion replaces every score with `1/(60 + rank)`, a position weight,
        and no similarity can be recovered from it afterwards.

        Failure is declared, not swallowed. One collection or probe failing degrades the
        answer; the whole peer being unreachable degrades it once, with the host named.
        """
        if routing.path == QueryPath.GRAPH:
            return Fetched.ok(VectorFetch())

        # AM-4.4.a: one prose question becomes a few probes. "How are conventions
        # delivered to the agent?" carries three question words, a preposition and an
        # article; the signal is `conventions`, `delivered`, `agent`. Derivation is
        # rule-based, so retrieval stays free of an LLM round trip and stays
        # deterministic enough to measure recall against.
        probes = variants.probes or [question]

        streams: list[list[dict[str, Any]]] = []
        failures: list[dict[str, str]] = []
        # (cosine, fqn, the floor that refused it): rows from two models are refused by two bars.
        # (score, fqn, the floor it fell under, the revision its point is — '' for the entry's own text)
        refused: list[tuple[float, str, float, str]] = []
        # Collections whose model has no measured floor. A set because the fan-out visits each
        # collection once per probe, and the reader needs the collection named once.
        unfiltered: set[str] = set()
        # The model each collection's answer named — the page says which model built the index.
        answered_models: dict[str, str] = {}
        stub, channel = create_stub(VectorServiceStub, settings.vector_service_host)
        try:

            # Every (probe, collection) pair is an independent I/O-bound call, so the
            # fan-out runs concurrently: more probes must buy recall, not latency.
            async def _one(collection: str, probe: str) -> list[dict[str, Any]]:
                try:
                    resp = await stub.search(
                        SearchRequest(
                            collection_name=collection,
                            query_text=probe,
                            limit=10,
                            filter={"project_id": project_id},
                        )
                    )
                except Exception as exc:
                    logger.exception(
                        "Vector search failed: collection=%s, project=%s",
                        collection,
                        project_id,
                    )
                    failures.append(degraded_marker("vector", collection, exc))
                    return []
                # The floor belongs to the MODEL that built these vectors, not to the
                # product: a cosine has no meaning across models. Which model is the ANSWER's to
                # say (`SearchResponse.model`, ADR-199) — during a move between models the
                # registry in code and the generation serving the collection disagree, and the
                # score is on the generation's scale. `None` means nobody measured a floor for that
                # model —
                # the rows are then carried unfiltered and the answer SAYS so, because inventing
                # the incumbent's number here is silent in both directions (too high wipes the
                # page, too low passes everything).
                model = model_that_answered(resp.model, collection)
                answered_models[collection] = model
                floor = relevance_floor_for_model(model)
                if floor is None:
                    unfiltered.add(collection)
                rows: list[dict[str, Any]] = []
                for sr in resp.results:
                    # The floor is applied HERE, to the answer, and that was so before
                    # ADR-199 took the floor off the wire: the rows just under the bar are
                    # exactly what an empty answer has to be able to describe — "eleven rows
                    # were found, the nearest scored 0.58" is a fact a reader can act on,
                    # "nothing matched" is not.
                    if floor is not None and sr.score < floor:
                        refused.append((float(sr.score), sr.fqn.value, floor, point_revision(sr.metadata)))
                        continue
                    # Test code and fixtures are noise for architecture
                    # questions (M7) — their path-style FQNs are
                    # detectable; payload-level is_test filtering is a
                    # follow-up (M13).
                    if is_test_fqn(sr.fqn.value):
                        continue
                    rows.append({
                        "id": sr.id,
                        "score": sr.score,
                        # Which collection answered. Carried because it is the only place
                        # the KIND of a row is known for certain — an FQN can be guessed
                        # at, storage cannot — and the reader needs it to tell a written
                        # decision from a parsed class before opening either.
                        "collection": collection,
                        # The scale `score` is on: the page orders and labels it by this.
                        "model": model,
                        "payload": {
                            "fqn": sr.fqn.value,
                            "text": sr.text,
                            **dict(sr.metadata),
                        },
                    })
                return rows

            streams = list(await asyncio.gather(*[
                _one(collection, probe)
                for collection in VECTOR_COLLECTIONS
                for probe in probes
            ]))
        except Exception as exc:
            logger.exception(
                "Failed to connect to vector-service at %s",
                settings.vector_service_host,
            )
            failures = [degraded_marker("vector", settings.vector_service_host, exc)]
        finally:
            await close_channel_safely(channel)

        streams, refused = await self._keep_visible_knowledge(project_id, streams, refused, failures, line=line)

        # Max, never sum: the same point found by three probes is one piece of evidence
        # seen three times, and summing would let a chunk that weakly matches every
        # derived probe outrank the exact answer to the question actually asked. Then the
        # collections share the page by position where their models differ: a cosine from
        # one model is not a cosine from another (KC-2.26).
        results = merge_vector_streams(streams)

        # The same row can be refused by several probes; the reader is owed how many
        # DISTINCT rows fell short, not how many times the bar was applied.
        by_fqn: dict[str, tuple[float, float]] = {}
        for score, fqn, bar, _revision in refused:
            key = fqn or f"__unkeyed__{len(by_fqn)}"
            by_fqn[key] = max(by_fqn.get(key, (0.0, bar)), (score, bar))
        best_fqn, best_score, best_bar = "", None, None
        if by_fqn:
            best_fqn, (best_score, best_bar) = max(by_fqn.items(), key=lambda kv: kv[1][0])
        report = RelevanceReport(
            floor=best_bar,
            best_refused=best_score,
            best_refused_fqn="" if best_fqn.startswith("__unkeyed__") else best_fqn,
            refused_count=len(by_fqn),
            unfiltered_collections=tuple(sorted(unfiltered)),
            models=answered_models,
        )

        # One marker, not one per (collection, probe) pair: with four collections and up to
        # four probes a dead peer would otherwise mint sixteen identical sentences and push
        # the answer off the reader's screen with its own apology.
        return Fetched(
            entries=VectorFetch(rows=results, relevance=report),
            degraded=failures[0] if failures else None,
        )

    @staticmethod
    async def _keep_visible_knowledge(
        project_id: str,
        streams: list[list[dict[str, Any]]],
        refused: list[tuple[float, str, float, str]],
        failures: list[dict[str, str]],
        *,
        line: ReaderLine,
    ) -> tuple[list[list[dict[str, Any]]], list[tuple[float, str, float, str]]]:
        """Drop every knowledge row, found or refused, this question may not show (ADR-126).

        The index holds a point for every entry — another user's draft, a deleted one, an
        unreviewed machine draft — and filters by `project_id` alone. Measured 2026-09-22: this
        path answered with another user's private draft, body included. A refused row counts too:
        the empty answer NAMES the nearest one ("scored 0.58"), and a draft's FQN is itself a
        disclosure. The caller is not known here, so published entries only. A point of another line's revision
        (BR-4.5) goes unless it is the text this reader gets — found or refused alike; ``line`` is where the asker
        stands, and graph-service answers on it.

        When graph-service cannot be asked, every knowledge row goes and the failure is declared
        — an unchecked row is the leak, and a silent drop would read as "the base has nothing".
        """
        wanted = {
            str(row["payload"]["fqn"]) for stream in streams for row in stream
            if is_knowledge_fqn(str(row["payload"]["fqn"]))
        } | {fqn for _score, fqn, _bar, _revision in refused if is_knowledge_fqn(fqn)}
        if not wanted:
            return streams, refused
        graph, channel = create_stub(GraphServiceStub, settings.graph_service_host)
        try:
            visible = await visible_knowledge_fqns(graph, project_id, wanted, line=line)
        except Exception as exc:
            logger.warning("Visibility check for knowledge rows failed", exc_info=True)
            visible = {}
            failures.append(degraded_marker("visibility", KNOWLEDGE_COLLECTION, exc))
        finally:
            await close_channel_safely(channel)
        return (
            [[row for row in stream if admitted(
                project_id, str(row["payload"]["fqn"]), visible, revision=point_revision(row["payload"]),
            )] for stream in streams],
            [miss for miss in refused if admitted(project_id, miss[1], visible, revision=miss[3])],
        )

    async def _fetch_smell_neighbors(
        self,
        stub: GraphServiceStub,
        project_id: str,
        smell_fqns: Sequence[str],
    ) -> str:
        """Fetch children of modules imported by the smells being shown.

        Returns a formatted string showing the existing module structure, so the LLM can
        see what interfaces/classes already exist before suggesting refactoring (e.g.
        "create an interface" when one already exists in domain.ports).

        Narrowed to ``smell_fqns`` and bounded. Unnarrowed and unbounded it described the
        whole project — the same text for every question, ~31 000 characters of it — and
        since the assembler trims from the tail, that one block decided what the reader
        would not see.
        """
        if not smell_fqns:
            return ""
        try:
            # Decoded inside the try: a reply that cannot be read is the same failed read.
            rows = query_rows(await stub.query(
                GraphQueryRequest(
                    cypher=SMELL_NEIGHBORS_CYPHER,
                    # A JSON array survives the `map<string, string>` parameters as a list:
                    # graph-service parses values beginning with `[` back to native types.
                    parameters={
                        "project_id": project_id,
                        "smell_fqns": json.dumps(list(smell_fqns)),
                    },
                    project_id=project_id,
                )
            ))
        except Exception:
            logger.warning(
                "Smell neighbors query failed: project=%s",
                project_id,
                exc_info=True,
            )
            return ""

        lines = [line for line in map(_structure_line, rows) if line]
        omitted = len(lines) - MAX_STRUCTURE_LINES
        kept = lines[:MAX_STRUCTURE_LINES]
        if omitted > 0:
            # Named rather than silently dropped: an inventory that hides its own truncation
            # is read as the whole inventory, which is how "no such interface exists" gets
            # concluded from a page budget.
            kept.append(f"  (+{omitted} more modules not shown)")
        return "\n".join(kept)

    def _make_cache_key(self, project_id: str, question: str, line: ReaderLine) -> str:
        """The cache key of one question asked on one line: its knowledge rows are that line's (BR-4.5b)."""
        content = f"{project_id}:{line.branch}:{line.repo_id}:{line.task_id}:{line.base}:{question}"
        return f"rag:cache:{hashlib.sha256(content.encode()).hexdigest()}"


def _structure_line(values: dict[str, Any]) -> str:
    """One module's line of the smell-neighbours block, or "" for a row naming no module.

    Each value arrives in its own JSON type (ADR-218): `children` is the list the query collected.
    """
    target_fqn = values.get("target_fqn") or ""
    target_type = values.get("target_type") or ""
    children = values.get("children")
    child_parts = [
        f"{child.get('type')} {child.get('name')}"
        for child in (children if isinstance(children, list) else [])
        if isinstance(child, dict) and child.get("name") and child.get("type")
        and str(child.get("name")) != "None"
    ]
    if child_parts:
        shown = child_parts[:MAX_CHILDREN_PER_MODULE]
        more = len(child_parts) - len(shown)
        return f"  {target_type} {target_fqn} contains: " + ", ".join(shown) + (f" (+{more} more)" if more else "")
    return f"  {target_type} {target_fqn} (no children)" if target_fqn else ""


# --- Graph query handlers (extracted from _fetch_graph_data) ---


class _SupportsSearchEntities(Protocol):
    """Subset of ``GraphServiceStub`` the anchor resolver depends on.

    Narrowed to one method on purpose. A helper typed against the whole stub can only be
    exercised by patching the stub CLASS, because there is nothing smaller to substitute —
    the very complaint AF-76 records about the vector-service call sites in `enforcement.py`.
    Production wires the real betterproto stub; tests pass a scripted one.
    """

    # Positional-only: the generated stub names this parameter
    # `search_entities_request`, and a protocol that fixes the NAME would refuse the very
    # object production passes in.
    async def search_entities(
        self, request: SearchEntitiesRequest, /
    ) -> DomainJsonResponse: ...



#: The weakest match an anchor may have when it came from the keyword fallback rather than
#: from an identifier the caller typed. Tiers are graph-service's (`lexical_rank_expression`):
#: 0 the name IS the query, 1 it starts with it, 2 it contains the whole phrase, 3 anything
#: else — one expanded term, or a hit in the path. Three is the tier that let a nonsense
#: question anchor on a directory, so the bar sits just above it.
_STRONG_MATCH_TIER = 2


def _is_strong_match(row: dict[str, Any]) -> bool:
    """Did this row match strongly enough to anchor a question that named no identifier?

    A row with no tier is one graph-service returned from a label browse rather than a search,
    which has no relevance to report. Treated as NOT strong: the alternative is to invent a
    strength the producer declined to claim, and this whole bar exists because an invented
    strength is what the reader then acts on.
    """
    tier = row.get("match_tier")
    return isinstance(tier, int) and tier <= _STRONG_MATCH_TIER


async def _resolve_anchors(
    stub: _SupportsSearchEntities,
    project_id: str,
    variants: QueryVariants,
) -> Fetched[AnchorResult]:
    """Resolve the question to the FQNs it is about.

    The entry point is `SearchEntities` — the lexical entity search that the AM-8 scorecard
    measures at recall@10 = 1.000 on the reference corpus, i.e. the strongest retriever this
    system has. The graph half previously started from a synthesised `f"{project_id}::"`,
    an FQN no node ever carries, so every structural traversal returned zero rows for every
    question ever asked.

    Identifiers the caller typed are tried first and one at a time, because "how does X
    relate to Y" wants both X and Y resolved, not a single search for the pair. Only when
    the question named no identifier does the keyword probe stand in for them.

    ## The bar, and why it applies to only one of those two cases (AF-143)

    A term the caller TYPED as an identifier is accepted at whatever tier it matched: they
    named a thing, and the best match for a name they wrote is the thing they meant.

    The keyword fallback is a different act. It exists because the question named nothing, so
    the probe is a bag of ordinary words, and a tier-3 match means "some word of yours occurs
    somewhere in this node's path". That is not evidence that the question is about the node.
    Measured live before this bar: "zzqxplfhbwv nonexistent entity name" anchored on the
    directory `.../php_clean_arch/src/Infrastructure/Entity` — matched on the word "entity" —
    and the answer then described it with the confidence of a hit.

    So a fallback anchor must clear `_STRONG_MATCH_TIER`: the node's NAME equals the probe,
    starts with it, or contains it whole. Nothing about a stopword list, which would be a
    guess; the rule is that the name has to contain what was typed.
    """
    terms = list(variants.entities)
    named_identifier = bool(terms)
    if not terms:
        # probes[0] is the caller's own wording; probes[1], when present, is that wording
        # with the interrogative scaffolding removed, which is the better lexical query.
        probes = variants.probes
        terms = [probes[1] if len(probes) > 1 else probes[0]] if probes else []

    failures: list[dict[str, str]] = []

    async def _candidates(term: str) -> list[str]:
        try:
            resp = await stub.search_entities(
                SearchEntitiesRequest(project_id=project_id, query=term, limit=3),
            )
        except Exception as exc:
            logger.warning(
                "Anchor resolution failed: term=%r, project=%s", term, project_id,
                exc_info=True,
            )
            # Declared, not swallowed. This is the worst place in the half to lose a failure:
            # every structural handler starts from the anchors, so an unreachable
            # graph-service produces no anchors, every handler then legitimately returns
            # nothing, and the page comes out looking like a question the project has no
            # answer to. `_resolve_target` failed exactly this way behind `brief_me_on`
            # until AF-8, where it was the worst of the fifteen readers found.
            failures.append(degraded_marker("anchors", term, exc))
            return []
        rows = json.loads(resp.json_payload).get("results") or []
        kept: list[str] = []
        for row in rows:
            fqn = str(row.get("fqn") or "")
            if not fqn or is_test_fqn(fqn):
                continue
            if not named_identifier and not _is_strong_match(row):
                logger.debug(
                    "Anchor refused: weak match for keyword probe %r -> %s", term, fqn,
                )
                continue
            kept.append(fqn)
        return kept

    # One round trip per term, run together: the same rule `_fetch_vector_data` states about
    # its probes — more terms must buy coverage, not latency. Selection is a separate pass so
    # that concurrency cannot reorder the outcome: results are folded in TERM order, which
    # keeps the anchors the caller gets a function of what they wrote and nothing else.
    # Derived at the slice rather than recomputed by the caller: a second `len(...) - CAP`
    # elsewhere would drift the moment this line changes, and the drift would be silent.
    asked = terms[:MAX_ANCHORS]
    coverage = AnchorCoverage(
        # `named` counts the caller's OWN identifiers. When they named none, `terms` holds a
        # derived probe instead, and a probe the caller did not write is not theirs to be told
        # about — so the report stays empty rather than announcing a drop of something they
        # never asked for.
        named=len(variants.entities),
        not_looked_up=max(0, len(variants.entities) - len(asked)),
        cap=MAX_ANCHORS,
    )
    per_term = await asyncio.gather(*[_candidates(t) for t in asked])

    anchors: list[str] = []
    for candidates in per_term:
        for fqn in candidates:
            if fqn not in anchors:
                # One anchor per term: its best match, not a page of near-misses.
                anchors.append(fqn)
                break
    return Fetched(
        entries=AnchorResult(fqns=tuple(anchors[:MAX_ANCHORS]), coverage=coverage),
        # One marker for the section: a dead peer fails every term, and three identical
        # sentences describe the same outage three times.
        degraded=failures[0] if failures else None,
    )


def _neighbour_edges(
    rows: list[dict[str, Any]], relation: str, key: str,
) -> tuple[list[dict[str, str]], int]:
    """Turn one relation's rows into edges, and report how many were left out."""
    targets: list[dict[str, str]] = []
    for row in rows[:MAX_NEIGHBOURS_PER_RELATION]:
        target = str(row.get(key) or row.get("fqn") or "")
        if target:
            targets.append({"type": relation, "target": target})
    return targets, max(0, len(rows) - MAX_NEIGHBOURS_PER_RELATION)


async def _handle_entity_context(
    servicer: RAGServiceServicer,
    stub: GraphServiceStub,
    context: GraphQueryContext,
) -> list[dict[str, Any]]:
    """Describe the entities the question named — the graph half's answer to most questions.

    Reuses `GetEntityContext`, the RPC behind the `explore_entity` tool, rather than a
    private traversal. Two reasons, and the second is the stronger one: it is maintained and
    exercised by a tool people actually use, and the bespoke `Traverse` path it replaces
    returned nodes with an EMPTY fqn (its Cypher returns whole paths, which the servicer
    maps as if they were nodes), so fixing only the start FQN would have produced the same
    unkeyable rows this change exists to remove.

    Conventions and knowledge are deliberately dropped from the projection: both reach the
    agent through their own channels, and the vector half already indexes knowledge chunks,
    so carrying them here would spend the shared token budget on a duplicate.
    """
    if not context.anchors:
        return []

    async def _one(fqn: str) -> dict[str, Any] | None:
        resp = await stub.get_entity_context(
            GetEntityContextRequest(project_id=context.project_id, fqn=fqn),
        )
        data = json.loads(resp.json_payload)
        entity = data.get("entity") or {}
        if not entity:
            return None

        edges: list[dict[str, str]] = []
        omitted = 0
        for relation, field, key in (
            ("DEPENDS_ON", "dependencies", "fqn"),
            ("DEPENDED_ON_BY", "dependents", "fqn"),
            ("CONTAINS", "children", "fqn"),
        ):
            found, dropped = _neighbour_edges(list(data.get(field) or []), relation, key)
            edges.extend(found)
            omitted += dropped

        properties: dict[str, Any] = {
            "file_path": data.get("file_path") or entity.get("file_path") or "",
            "arch_group": (data.get("arch_group") or {}).get("name") or "",
            "breadcrumb": " / ".join(
                str(step.get("name") or step.get("fqn") or "")
                for step in (data.get("breadcrumb") or [])
            ),
            "smells": ", ".join(
                str(s.get("description") or s.get("smell_type") or "")
                for s in (data.get("smells") or [])
            ),
            "patterns": ", ".join(
                str(p.get("pattern_type") or "") for p in (data.get("patterns") or [])
            ),
        }
        if omitted:
            # Said out loud rather than trimmed silently: a neighbour list that hides its
            # own truncation is read as complete, and "depends on nothing else" is a
            # conclusion the reader would then draw from our budget, not from the graph.
            properties["neighbours_omitted"] = str(omitted)

        return {
            "node": {
                "fqn": str(entity.get("fqn") or fqn),
                "type": str(entity.get("node_type") or entity.get("label") or "Entity"),
            },
            "properties": {k: v for k, v in properties.items() if v},
            "edges": edges,
        }

    gathered = await asyncio.gather(
        *[_one(fqn) for fqn in context.anchors], return_exceptions=True,
    )
    results: list[dict[str, Any]] = []
    for fqn, outcome in zip(context.anchors, gathered, strict=True):
        if isinstance(outcome, BaseException):
            logger.warning("Entity context failed: fqn=%s", fqn, exc_info=outcome)
        elif outcome is not None:
            results.append(outcome)
    return results


async def _handle_find_cycles(
    servicer: RAGServiceServicer,
    stub: GraphServiceStub,
    context: GraphQueryContext,
) -> list[dict[str, Any]]:
    """Handle 'find_cycles' graph query.

    Question-independent by nature and legitimately so: "are there dependency cycles" IS
    the whole question, and there is no narrower version of it to ask. It still takes the
    context, because a handler that cannot see the question is how the registry acquires
    one that answers a different one.
    """
    resp = await stub.query(
        GraphQueryRequest(
            cypher=FIND_CYCLES_CYPHER,
            parameters={"project_id": context.project_id},
            project_id=context.project_id,
        )
    )
    results: list[dict[str, Any]] = []
    for values in query_rows(resp):
        cycle = values.get("cycle") or []
        edge_types = values.get("edge_types") or []
        chain_parts = []
        for i, fqn_val in enumerate(cycle):
            fqn_str = _extract_string_value(fqn_val)
            edge = ""
            if i < len(edge_types):
                edge = f" -[{_extract_string_value(edge_types[i])}]-> "
            chain_parts.append(f"{fqn_str}{edge}")
        results.append({"cycle": " ".join(chain_parts)})
    return results


async def _handle_fetch_smells(
    servicer: RAGServiceServicer,
    stub: GraphServiceStub,
    context: GraphQueryContext,
) -> list[dict[str, Any]]:
    """Handle 'fetch_smells' graph query — deduplicate and enrich with neighbors.

    Two things this used to do that spent the whole page on two arbitrary rows:

    * it ignored the question, so "the smells of `check_conventions`" and "the smells of
      the parser" returned the same first smells the Cypher happened to order first;
    * it appended the SAME module-structure block to EVERY smell chunk. Measured on this
      project: three smell rows carrying 32 259 characters between them, against 513
      characters of retrieved text, and 51 chunks dropped by the trim.

    The block is now one chunk of its own, and smells are narrowed to what the question
    named when it named anything.
    """
    project_id = context.project_id
    resp = await stub.query(
        GraphQueryRequest(
            cypher=SMELLS_WITH_CONTEXT_CYPHER,
            parameters={"project_id": project_id},
            project_id=project_id,
        )
    )

    smell_map: dict[str, list[str]] = {}
    smell_desc: dict[str, str] = {}
    for values in query_rows(resp):
        smell_fqn = _extract_string_value(values.get("smell_fqn"))
        description = _extract_string_value(values.get("description"))
        source_fqn = _extract_string_value(values.get("source_fqn"))
        rel_type = _extract_string_value(values.get("rel_type"))
        target_fqn = _extract_string_value(values.get("target_fqn"))

        if smell_fqn not in smell_desc:
            smell_desc[smell_fqn] = description
            smell_map[smell_fqn] = []

        if rel_type and target_fqn and source_fqn:
            line = f"  {source_fqn} -[{rel_type}]-> {target_fqn}"
            if line not in smell_map[smell_fqn]:
                smell_map[smell_fqn].append(line)

    wanted = _smells_the_question_asked_about(smell_map.keys(), context)

    results: list[dict[str, Any]] = []
    for smell_fqn in wanted:
        edges = smell_map[smell_fqn]
        content = f"Smell: {smell_desc[smell_fqn]}"
        if edges:
            shown = edges[:MAX_EVIDENCE_LINES]
            omitted = len(edges) - len(shown)
            content += "\nDependency evidence:\n" + "\n".join(shown)
            if omitted:
                content += f"\n  (+{omitted} more dependency edges not shown)"
        else:
            content += "\n(No direct import evidence found in graph)"
        results.append({
            "node": {"fqn": smell_fqn, "type": "ArchSmell"},
            "properties": {},
            "smell_detail": content,
        })

    # One chunk for the module structure, not a copy inside every smell. It is refactoring
    # context for the whole answer, so it is the same text however many smells are shown —
    # which is exactly why repeating it per smell cost the page everything else.
    neighbor_info = await servicer._fetch_smell_neighbors(stub, project_id, wanted)
    if results and neighbor_info:
        results.append({
            "node": {
                "fqn": f"{project_id}::module_structure/for_refactoring",
                "type": "ModuleStructure",
            },
            "properties": {},
            "smell_detail": (
                "Existing module structure (for refactoring context):\n" + neighbor_info
            ),
        })
    return results


def _smells_the_question_asked_about(
    smell_fqns: Iterable[str],
    context: GraphQueryContext,
) -> list[str]:
    """Narrow the project's smells to the ones the question is about.

    A smell FQN carries the offending entity's name after its colon
    (`smell/long_method:check_conventions`), so a question that named an entity can be
    matched against it without another round trip.

    When the question named nothing, or named nothing that has a smell, the project's
    smells are returned unnarrowed — "what are the quality problems here?" is a real
    question and the honest answer to it is the whole list. That case is what keeps this
    from silently answering a narrower question than the one asked.
    """
    all_fqns = list(smell_fqns)
    needles = [t.lower() for t in context.variants.entities]
    if not needles:
        return all_fqns
    matched = [f for f in all_fqns if any(n in f.lower() for n in needles)]
    return matched or all_fqns


# Dispatch table for graph query handlers. Every string `QueryRouter` can put in
# `graph_queries` must be a key here — `tests/unit/test_rag/test_graph_query_registry.py`
# derives the requirement from the router rather than from a list, because the one time
# this went wrong the missing key was the router's DEFAULT (`"traverse"`), which meant the
# commonest route in the product fell through to a handler nobody had chosen.
_GRAPH_QUERY_HANDLERS: dict[str, Any] = {
    "entity_context": _handle_entity_context,
    "find_cycles": _handle_find_cycles,
    "fetch_smells": _handle_fetch_smells,
}
