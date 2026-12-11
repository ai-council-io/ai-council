"""Enforcement tool handlers — brief_me_on, check_conventions, find_similar.

These handlers aggregate data from graph-service and vector-service
to provide pre-edit context for AI agents.  No LLM calls — pure aggregation.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Awaitable
from pathlib import PurePosixPath
from typing import Any, ClassVar, cast

from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    GraphServiceStub,
    ListKnowledgeRequest,
    ProjectEntityRequest,
    ProjectRequest,
    QueryResponse,
    ResolveFilePathsRequest,
)
from ai_council_proto.ai_council.vector.v1 import (
    EmbeddingSide,
    EmbedRequest,
    SearchRequest,
    VectorServiceStub,
)
from ai_council_shared.degradation import Fetched, degraded_marker, gather_sections
from ai_council_shared.embedding_model import model_that_answered
from ai_council_shared.embedding_text import EMBEDDING_MAX_CHARS
from ai_council_shared.graph_labels import (
    governed_exclusion,
    project_scope_match,
    specific_label,
)
from ai_council_shared.graph_query import query_rows
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.knowledge_visibility import ReaderLine as SearchLine
from ai_council_shared.knowledge_visibility import admitted, point_revision, visible_knowledge_fqns
from ai_council_shared.procedure_intent import (
    PROCEDURE_TYPE,
    procedure_matches_intent,
)
from ai_council_shared.retrieval_floors import code_floor_on, relevance_floor_for_model
from ai_council_shared.testness import is_test_fqn
from ai_council_shared.vector_collections import CODE_ELEMENTS, KNOWLEDGE_COLLECTION

from rag_service.config import settings
from rag_service.reader_line import NO_LINE, ReaderLine
from rag_service.relevance import (
    BRIEFING_SIMILARITY_FLOOR,
    CODE_SIMILARITY_FLOOR,
    POSITIVE_EXAMPLE_FLOOR,
)

logger = logging.getLogger(__name__)

# Cypher: resolve a target that names no FILE — an FQN, an entity name, a directory, a package —
# to an entity node. Supports: exact FQN, exact name, FQN suffix, and the dot-normalized path
# (e.g. "services/state-service" → "services.state-service").
#
# A file is never found here: a path is asked of graph-service's ResolveFilePaths first, the
# resolution every path road reads with (ADR-186). Matching a file by an FQN suffix in this
# service was a second resolver that read no branch layer and no repository root.
_RESOLVE_TARGET_CYPHER = (
    "MATCH (n:Entity {project_id: $pid}) "
    "WHERE (n.fqn = $target "
    "   OR n.name = $target "
    "   OR n.fqn ENDS WITH $target "
    "   OR n.fqn ENDS WITH $target_dotted "
    "   OR n.fqn CONTAINS $target_dotted) "
    "  AND NOT n:File "
    # A brief's target is code. `:Entity` is on every node, so without this the lookup reaches
    # :Convention and :KnowledgeEntry nodes too, past the predicates graph-service applies to
    # them — and the Query RPC's plan guard refuses the scan for exactly that reason (AF-240).
    f"  AND {governed_exclusion('n')} "
    # File nodes store the path under `path`; code entities under `file_path`.
    "RETURN n.fqn AS fqn, n.name AS name, labels(n) AS labels, "
    "       coalesce(n.file_path, n.path) AS file_path, n.start_line AS start_line "
    "ORDER BY CASE WHEN n.fqn = $target THEN 0 "
    "              WHEN n.name = $target THEN 1 "
    "              WHEN n.fqn ENDS WITH $target THEN 2 "
    "              WHEN n.fqn ENDS WITH $target_dotted THEN 3 "
    "              ELSE 4 END, size(n.fqn) "
    "LIMIT 1"
)

# Cypher: native smells for a file — keyed by file_path (robust to the unreliable
# DETECTED_IN edge), the same key external findings use, so both sources resolve
# identically and stay unified per file (phase 5.2.b).
# An f-string rather than `+` over the two helpers: `test_query_rpc_write_access.py` reads each
# Query-RPC site's Cypher statically, and a call inside a `+` chain makes the whole text
# unreadable — a site it could not read passed both of its checks in silence (ADR-170). An
# f-string's literal halves carry every clause, which is what that gate judges.
_SMELLS_FOR_FILE_CYPHER = (
    f"{project_scope_match('s', 'ArchSmell')}AND {governed_exclusion('s')} "
    "AND s.file_path = $file_path "
    "RETURN s.smell_type AS type, s.severity AS severity, "
    "       s.description AS description, s.entity_fqn AS entity_fqn "
    "ORDER BY CASE toLower(coalesce(s.severity, 'medium')) "
    "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
    "WHEN 'low' THEN 3 ELSE 4 END, s.entity_fqn, s.smell_type, s.description "
    "LIMIT 10"
)

# Cypher: external findings (source-first, ADR-040) for a file. Findings are
# file-scoped, so keyed by file_path — unified with native smells in the consumer.
_FINDINGS_FOR_PATH_CYPHER = (
    f"{project_scope_match('f', 'Finding')}AND {governed_exclusion('f')} "
    "AND NOT f:ArchSmell AND f.file_path = $file_path "
    "RETURN f.source AS source, coalesce(f.rule_id, f.rule_name) AS kind, "
    "f.severity AS severity, f.message AS message, f.line AS line "
    "ORDER BY CASE toLower(coalesce(f.severity, 'medium')) "
    "WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 "
    "WHEN 'low' THEN 3 ELSE 4 END, f.line, f.source, kind, f.message "
    "LIMIT 10"
)

# Cypher: 1-hop dependencies (outgoing).
#
# Dependency edges are granularity-specific (the graph schema, `knowledge/note/1149a495468347efa78da9a106d06e8a`):
# packages relate via DEPENDS_ON, modules via IMPORTS. Physical :File nodes carry NEITHER — the
# edges hang off the :CodeModule mapped to the file. So when the target resolves
# to a File (the common case for a file-path brief), we hop File<-[:MAPPED_TO]-
# CodeModule first and read the module's edges; a code entity (module/package)
# is used as-is. Matching DEPENDS_ON|IMPORTS covers both package- and
# module-level 1-hop deps. Test-source deps are excluded (is_test marker).
_DEPENDENCIES_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) "
    # Both ends are read as `:Entity`, which every node carries: each says what it may not be,
    # or the Query RPC's plan guard refuses whichever the planner starts from (AF-240).
    f"WHERE {governed_exclusion('n')} "
    "OPTIONAL MATCH (n)<-[:MAPPED_TO]-(m:CodeModule {project_id: $pid}) "
    "WITH n, collect(m) AS mods "
    "WITH CASE WHEN n:File THEN mods ELSE [n] END AS sources "
    "UNWIND sources AS src "
    "MATCH (src)-[:DEPENDS_ON|IMPORTS]->(d:Entity {project_id: $pid}) "
    f"WHERE coalesce(d.is_test, 'false') <> 'true' AND {governed_exclusion('d')} "
    "RETURN DISTINCT d.fqn AS fqn, d.name AS name, labels(d) AS labels "
    # Ordered before the cut: without it the twenty were whatever order the store kept, and two
    # graphs holding the same rows briefed different twenty (an exact copy of keycloak-bench, 2026-10-28).
    "ORDER BY fqn "
    "LIMIT 20"
)

# Cypher: 1-hop dependents (incoming). Mirror of _DEPENDENCIES_CYPHER: expand a
# File target to its mapped CodeModule(s), then read incoming DEPENDS_ON|IMPORTS.
_DEPENDENTS_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid}) "
    f"WHERE {governed_exclusion('n')} "
    "OPTIONAL MATCH (n)<-[:MAPPED_TO]-(m:CodeModule {project_id: $pid}) "
    "WITH n, collect(m) AS mods "
    "WITH CASE WHEN n:File THEN mods ELSE [n] END AS targets "
    "UNWIND targets AS tgt "
    "MATCH (d:Entity {project_id: $pid})-[:DEPENDS_ON|IMPORTS]->(tgt) "
    f"WHERE coalesce(d.is_test, 'false') <> 'true' AND {governed_exclusion('d')} "
    "RETURN DISTINCT d.fqn AS fqn, d.name AS name, labels(d) AS labels "
    # Ordered before the cut: without it the twenty were whatever order the store kept, and two
    # graphs holding the same rows briefed different twenty (an exact copy of keycloak-bench, 2026-10-28).
    "ORDER BY fqn "
    "LIMIT 20"
)

# Cypher: arch group for entity.
_ARCH_GROUP_CYPHER = (
    "MATCH (n:Entity {fqn: $fqn, project_id: $pid})-[:BELONGS_TO]->"
    "(g:ArchGroup {project_id: $pid}) "
    f"WHERE {governed_exclusion('n')} "
    "RETURN g.name AS group_name, g.architecture_style AS style "
    "LIMIT 1"
)

# Cypher: L5/L7 design patterns implemented by a batch of entities.
# Single call with UNWIND over $fqns keeps enrichment O(1) graph round-trips
# regardless of result count, critical for the 500ms p95 roadmap target.
_PATTERNS_FOR_ENTITIES_CYPHER = (
    "UNWIND $fqns AS fqn "
    "MATCH (n:Entity {fqn: fqn, project_id: $pid})"
    "-[:IMPLEMENTS_PATTERN]->(dp:DetectedPattern {project_id: $pid}) "
    f"WHERE {governed_exclusion('n')} "
    "RETURN DISTINCT fqn AS fqn, dp.type AS type"
)


def _bound_knowledge_fqns(context: dict[str, Any]) -> list[str]:
    """Every entry a path context names as bound to the path — delivered, or withheld as sent.

    Addresses only, in the context's order, each once. What it does not do: see past the
    context's delivery cap; ``knowledge_candidates`` counts every bound entry, and when it is
    larger the list is not the whole bound set (the caller is told so, `bound_knowledge_count`).
    """
    rows = [*(context.get("knowledge") or []), *(context.get("withheld") or [])]
    return list(dict.fromkeys(str(row["fqn"]) for row in rows if row.get("fqn")))


def _primary_label(labels: list[str]) -> str:
    """The node's type among its Neo4j labels — every marker skipped, from the registry."""
    return specific_label(labels) or "Unknown"


def _related_entities(reply: QueryResponse) -> list[dict[str, Any]]:
    """The dependencies or dependents a query returned: fqn, name and the node's type."""
    return [
        {
            "fqn": row.get("fqn") or "",
            "name": row.get("name") or "",
            "node_type": _primary_label(list(row.get("labels") or [])),
        }
        for row in query_rows(reply)
    ]


def _parse_conventions_payload(json_payload: str) -> list[dict[str, Any]]:
    """Parse a DomainJsonResponse.json_payload that holds a list of conventions.

    graph-service returns summaries shaped like
    ``{fqn, name, description, severity, category}``. Defensive defaults
    cover partially-populated records.

    A payload that cannot be parsed RAISES rather than returning nothing. Swallowing it
    here would rebuild the exact defect the callers were fixed for one level down: the
    caller would hand back `Fetched.ok([])`, and "the rulebook is unreadable" would once
    again be served as "this file has no rules".
    """
    raw = json.loads(json_payload) if json_payload else []
    if not isinstance(raw, list):
        msg = f"conventions payload is {type(raw).__name__}, expected a list"
        raise TypeError(msg)
    return [
        {
            "fqn": str(item.get("fqn", "")),
            "name": str(item.get("name", "")),
            "description": str(item.get("description", "")),
            "severity": str(item.get("severity", "should")),
            "category": str(item.get("category", "")),
            # "entity" (APPLIES_TO the target) or "project" (project-wide).
            # Used to drop project-scope conventions when the caller already
            # receives them via the UserPromptSubmit hook (entity_conventions_only).
            "scope": str(item.get("scope", "")),
        }
        for item in raw
        if isinstance(item, dict)
    ]


# ---------------------------------------------------------------------------
# Project-wide convention relevance filter
# ---------------------------------------------------------------------------
#
# `check_conventions_before_editing` previously merged every project-wide
# convention into every path result, multiplying output size by N_paths and
# leaving the caller to read 100KB+ of mostly-irrelevant rules.  Project-wide
# conventions are now returned ONCE at the top level, filtered to the rules a
# caller editing `paths` with stated `intent` actually needs to see.
#
# Heuristic:
#   * severity == "must"           → always included (hard rules apply)
#   * severity in {"should","note"} → included only if the convention's name
#                                     or description shares a meaningful token
#                                     with `intent` or with one of `paths`.
#
# The escape hatch for the full set is `list_conventions`.

_TOKEN_SPLIT = re.compile(r"[^a-zA-Z0-9]+")
_MIN_TOKEN_LEN = 4


def _harvest_context_tokens(paths: list[str], intent: str) -> set[str]:
    """Lowercased tokens (length >= 4) drawn from path basenames + intent."""
    tokens: set[str] = set()
    for path in paths:
        # Match against full path tokens — a convention saying "no direct DB
        # access in api-gateway" should match `services/api-gateway/...`.
        for part in _TOKEN_SPLIT.split(path.lower()):
            if len(part) >= _MIN_TOKEN_LEN:
                tokens.add(part)
        # Also harvest tokens from the basename (filename minus extension).
        stem = PurePosixPath(path).stem.lower()
        for part in _TOKEN_SPLIT.split(stem):
            if len(part) >= _MIN_TOKEN_LEN:
                tokens.add(part)
    if intent:
        for part in _TOKEN_SPLIT.split(intent.lower()):
            if len(part) >= _MIN_TOKEN_LEN:
                tokens.add(part)
    return tokens


def _convention_tokens(conv: dict[str, Any]) -> set[str]:
    text = (conv.get("name", "") + " " + conv.get("description", "")).lower()
    return {part for part in _TOKEN_SPLIT.split(text) if len(part) >= _MIN_TOKEN_LEN}


def _filter_project_conventions(
    conventions: list[dict[str, Any]],
    paths: list[str],
    intent: str,
) -> list[dict[str, Any]]:
    """Return conventions a caller editing `paths` with `intent` should see.

    See module-level comment for the rule set.
    """
    context_tokens = _harvest_context_tokens(paths, intent)
    filtered: list[dict[str, Any]] = []
    for conv in conventions:
        if conv.get("severity") == "must":
            filtered.append(conv)
            continue
        if context_tokens & _convention_tokens(conv):
            filtered.append(conv)
    return filtered


# ---------------------------------------------------------------------------
# Intent-warning matcher (semantic, M9)
# ---------------------------------------------------------------------------
#
# Keyword-overlap matching proved wrong in both directions: shared generic
# words ("directly", "gateway") produced spurious warnings against unrelated
# conventions, while a real conflict ("add business logic aggregation
# directly in the gateway route" vs "No smart API gateway") went undetected
# because the description phrases it differently ("thin proxy", "domain
# services"). The matcher now embeds the intent and each must-convention's
# description fragments (vector-service Embed RPC) and warns when the best
# fragment clears ``settings.intent_conflict_threshold`` — naming that
# fragment so the caller sees WHAT the intent collides with.

#: How much of a convention description one comparable fragment may carry.
#:
#: DERIVED from the embedder's cap, not chosen (AF-222). It was 240 while the embedder
#: truncated at 160, so a third of every long fragment never reached the model — and the
#: warning below QUOTES the fragment as "what your intent conflicts with". Quoting 240
#: characters when 160 of them produced the score is presenting evidence that was not
#: evidence. Tying the two together makes the quoted text exactly the compared text.
_INTENT_FRAGMENT_MAX_CHARS = EMBEDDING_MAX_CHARS
_INTENT_FRAGMENTS_PER_CONVENTION = 40
_INTENT_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def _intent_fragments(description: str) -> list[str]:
    """Split a convention description into embeddable fragments.

    Sentences are merged greedily up to _INTENT_FRAGMENT_MAX_CHARS so a
    warning can quote a focused fragment instead of the whole rule.
    """
    fragments: list[str] = []
    current = ""
    for raw in _INTENT_SENTENCE_SPLIT.split(description):
        sentence = raw.strip().strip("#*-`").strip()
        if not sentence:
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate) <= _INTENT_FRAGMENT_MAX_CHARS:
            current = candidate
            continue
        if current:
            fragments.append(current)
        current = sentence[:_INTENT_FRAGMENT_MAX_CHARS]
        if len(fragments) >= _INTENT_FRAGMENTS_PER_CONVENTION:
            return fragments
    if current and len(fragments) < _INTENT_FRAGMENTS_PER_CONVENTION:
        fragments.append(current)
    return fragments


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


# Vector-search snippets that match this pattern are graph-fallback
# descriptors (e.g. "PythonModule: c7b4...::python_module/foo.bar | name: foo.bar")
# emitted when the code_elements collection only carries the entity's
# metadata, not its source text. They contain no code to learn from and
# render as pure FQN noise in the formatter.
_SYNTHETIC_DESCRIPTOR_PREFIXES: tuple[str, ...] = (
    "PythonModule:",
    "PythonPackage:",
    "Class:",
    "Function:",
    "Method:",
)


def _is_synthetic_descriptor(snippet: str) -> bool:
    """True when ``snippet`` is a graph-fallback descriptor, not real code."""
    return snippet.startswith(_SYNTHETIC_DESCRIPTOR_PREFIXES) and "::" in snippet


# ---------------------------------------------------------------------------
# Knowledge entry ranking
# ---------------------------------------------------------------------------

#: How many entries a brief carries — and, since 2026-09-08, the only part of this
#: question that is still answered here.
#:
#: The COUNT belongs to this path: a brief is pulled and read in one go, where context
#: delivery is pushed onto a turn nobody asked for. The ORDER does not, and the reason is
#: not tidiness. Ranking needs the entry's anchor breadth and the kind of anchor that
#: matched — signals that exist on the Neo4j node and cross no RPC (a freshness stamp was a
#: third until it went with the curator, KC-2.21). A ranker at this end therefore scored half
#: its terms as constants and returned a list that looked ordered; `graph-service` now ranks
#: with all of them and this slices the top of it.
#:
#: What the shared ranker changed for this path, both deliberate: the +1 for a body over
#: 200 characters is gone (a length bonus, and the measured correlation between vocabulary
#: size and pickup is +0.28, so it taught "long" and called it "useful"), and the recency
#: BONUS became an age PENALTY (a bonus is earned by whatever rewrote a line last).
_KNOWLEDGE_TOP_N = 10


def _top_with_inherited(entries: list[dict[str, Any]], top: int) -> list[dict[str, Any]]:
    """The first ``top`` entries the brief found by their own anchors, each with the replacements it
    inherits placed before it (R-KR-25, `claim_delivery.deliver` puts them there): a replacement
    takes the replaced entry's place and does not spend one of the ``top``, and goes when it does."""
    kept: list[dict[str, Any]] = []
    waiting: list[dict[str, Any]] = []
    own = 0
    for entry in entries:
        if entry.get("inherited_from"):
            waiting.append(entry)
            continue
        if own < top:
            kept += [*waiting, entry]
            own += 1
        waiting = []
    return kept


def _briefing_payload(raw: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """`GetKnowledgeForBriefing`'s answer (graph-service `claim_delivery.briefing_payload`): the entries,
    and what replaced the target's approach when every one of them was replaced (R-KR-32).

    Anything else raises: a payload this end cannot read is a failed section, said as one, never an
    empty list a brief would print as «no saved knowledge».
    """
    payload = json.loads(raw)
    entries = payload.get("entries") if isinstance(payload, dict) else None
    replaced = payload.get("replaced_approach") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not isinstance(replaced, list):
        msg = f"knowledge payload is {type(payload).__name__} without its entries and replaced_approach"
        raise TypeError(msg)
    return entries, replaced


# ---------------------------------------------------------------------------
# BriefingHandler
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Declared degradation (AM-1.6.b-1)
# ---------------------------------------------------------------------------
# The mechanism itself lives in `ai_council_shared.degradation`. It started inside this file,
# moved out when the knowledge curator became its second reader (AF-32), and moved again into
# `shared` when task-workspace-service became its third (AF-75): a mechanism that lives inside
# one of its consumers is how the second copy gets written, and the wire contract it produces
# (`ai_council.common.v1.DegradedSource`) is likewise one message for the whole system.
# Re-exported here rather than re-imported at every call site: the gate test
# `test_every_section_declares_its_failure.py` and the handlers below both address these names
# through this module.

# What the arch-group section looks like when there is none — and, separately, when it
# could not be read. The two are told apart by the marker beside it, never by the value.
_EMPTY_ARCH_GROUP = {"arch_group": "", "layer": "", "bounded_context": ""}

# A section the brief's scope did not ask for (CD-5): nothing was read, so nothing failed — no marker.
_NOT_ASKED: Fetched[Any] = Fetched.ok([])


class BriefingHandler:
    """Aggregate everything needed before working with a target."""

    #: The readers of the OTHER branch of a brief — a target no entity carries, read as a place
    #: (ADR-148). Named here because the declared-failure gate assembles each branch separately:
    #: a reader missing from this list shows as a section the resolved brief never produces, and
    #: a name listed here that the unresolved brief does not reach shows there.
    UNRESOLVED_TARGET_READERS: ClassVar[tuple[str, ...]] = ("_fetch_path_conventions",)

    async def brief(
        self,
        project_id: str,
        target: str,
        scope: str = "edit",
        entity_conventions_only: bool = False,
        line: ReaderLine = NO_LINE,
    ) -> dict[str, Any]:
        """Return a comprehensive brief for *target*.

        Parallel calls to graph-service (entity resolve, conventions,
        dependencies, smells, knowledge, arch group) and vector-service
        (similar implementations).

        When ``entity_conventions_only`` is set, project-scope conventions are
        dropped from the result: the caller (e.g. mcp-server in the Claude Code
        context) already receives every project-wide convention in full via the
        always-on UserPromptSubmit hook, so repeating them here is pure
        duplication. Entity-bound conventions (APPLIES_TO the target) are always
        kept — they are target-specific and reach the agent nowhere else.
        """
        # Both peers are opened HERE, once, and handed down as stubs — the shape
        # `_resolve_target` and the graph sections already had. Until AF-76 the three
        # vector-service readers each built their own channel inside themselves, which
        # cost a connect per section and left nothing to substitute from outside: the
        # gate had to replace the stub CLASS to simulate an outage.
        #
        # `create_stub` rather than `create_channel` + `Stub(channel)`: the latter leaves
        # every call with no deadline at all, so a half-open HTTP/2 connection hangs
        # `brief_me_on` forever. These are plain unary calls with no budget of their own,
        # so they take the shared default.
        graph, graph_channel = create_stub(GraphServiceStub, settings.graph_service_host)
        vector, vector_channel = create_stub(
            VectorServiceStub, settings.vector_service_host,
        )
        try:
            # Step 1: resolve target to entity FQN.
            resolved = await self._resolve_target(graph, project_id, target, line)
            entity = resolved.entries
            if entity is not None and entity.get("candidates"):
                # A path naming two files names none; which one was meant is the caller's to say.
                brief = self._empty_brief(target)
                brief["summary"] = (
                    f"'{target}' names {len(entity['candidates'])} files: "
                    f"{', '.join(entity['candidates'])}. Ask again with one of these paths."
                )
                return brief
            if entity is None:
                # "Nothing matched" and "the lookup failed" produce the same empty brief,
                # so the marker is the only thing that tells them apart.
                brief = self._empty_brief(target)
                if resolved.degraded:
                    brief["degraded"] = [resolved.degraded]
                    brief["summary"] = (
                        f"Could not look up '{target}' — this is a failure to read, "
                        f"not a finding that the entity is absent."
                    )
                    return brief
                # A target the graph does not hold is read as a PLACE (ADR-148): most often it
                # is the file the agent is about to create, and a path rule exists to reach
                # exactly that. Until then this brief answered with an empty rulebook while the
                # hook and check_conventions delivered the path's rules.
                return self._brief_for_a_place(
                    target, brief,
                    await self._fetch_path_conventions(graph, project_id, target, line),
                    entity_conventions_only=entity_conventions_only,
                )

            fqn = entity["fqn"]
            node_type = _primary_label(entity.get("labels", []))
            file_path = entity.get("file_path", "") or ""

            # Step 2: parallel fetch of all context data.
            # get_entity_conventions returns entity-scope + project-scope
            # merged (graph-service owns that logic), so a single RPC is
            # enough — no client-side merge needed.
            #
            # `gather_sections` awaits and collects the markers in ONE call, so a section
            # added here is declared without anyone remembering to declare it. The previous
            # shape awaited eight and unwrapped one.
            sections, brief_degraded = await gather_sections(
                conventions=self._fetch_conventions(graph, project_id, fqn, line),
                knowledge=self._fetch_knowledge(graph, project_id, fqn, line),
                arch_group=self._fetch_arch_group(graph, project_id, fqn),
                **(self._sections_around(graph, vector, project_id, entity) if scope in self.WIDE_SCOPES else {}),
            )

            knowledge_fetch = sections["knowledge"]
            knowledge = knowledge_fetch.entries["entries"]
            all_deps = self._both_directions(sections)

            # Drop project-scope conventions when the caller receives them via
            # another channel (the UserPromptSubmit hook). Entity-bound rules stay.
            conventions = cast("list[dict[str, Any]]", sections["conventions"].entries)
            if entity_conventions_only:
                conventions = [
                    c for c in conventions if c.get("scope") != "project"
                ]

            summary = ""
            # Only a fetch that SUCCEEDED may claim the entity has nothing written about
            # it. Said after a failed read, this sentence is an invented fact in prose,
            # and it is the one line of the brief an agent acts on without checking.
            if not knowledge and not knowledge_fetch.degraded:
                summary = (
                    "No saved knowledge for this entity. "
                    "After your work, consider calling store_knowledge to "
                    "document architectural decisions or important context."
                )

            return {
                "target_fqn": fqn,
                "target_type": node_type,
                # Where the code asked about IS — a class asked for by its name too. The reader is
                # told the file, and the KB-first gate's marker opens that place (council-hooks kb-marker): a
                # question by class name used to open nothing, and the next Read of the class's own
                # file was refused (keycloak, 2026-10-27).
                "target_file": file_path,
                "arch_context": sections["arch_group"].entries,
                "knowledge": knowledge,
                # R-KR-32: every entry about the target was replaced — the code implements the
                # replaced approach, and this names what replaced it (KC-2.8).
                "replaced_approach": knowledge_fetch.entries["replaced_approach"],
                "conventions": conventions,
                "dependencies": all_deps,
                "smells": sections.get("smells", _NOT_ASKED).entries,
                "findings": sections.get("findings", _NOT_ASKED).entries,
                "similar": sections.get("similar", _NOT_ASKED).entries,
                "summary": summary,
                "degraded": brief_degraded,
            }
        except Exception as exc:
            logger.exception("BriefingHandler.brief failed for target=%s", target)
            brief = self._empty_brief(target)
            # An empty briefing that says nothing about why is the worst possible
            # answer to "what should I know before touching this": it reads as
            # "there is nothing to know".
            brief["degraded"] = [Fetched.failed("brief", target, exc).degraded or {}]
            return brief
        finally:
            await close_channel_safely(graph_channel)
            await close_channel_safely(vector_channel)

    #: The scopes in which a brief reaches past its target — to its neighbours, its problems and code
    #: that looks like it (CD-5). The default `edit` answers with the place's own entries and rules:
    #: on keycloak-bench the three blocks were 19 % of brief text and gave an agent 0.7 names a run
    #: (`knowledge/note/572982348c904182ac21d13f6d6f807c`).
    WIDE_SCOPES: ClassVar[frozenset[str]] = frozenset({"explore", "review"})

    def _sections_around(
        self, graph: GraphServiceStub, vector: VectorServiceStub, project_id: str, entity: dict[str, Any],
    ) -> dict[str, Awaitable[Fetched[Any]]]:
        """The readers of what surrounds the target, asked only for a wide scope."""
        fqn, file_path = entity["fqn"], entity.get("file_path", "") or ""
        return {
            "dependencies": self._fetch_dependencies(graph, project_id, fqn),
            "dependents": self._fetch_dependents(graph, project_id, fqn),
            "smells": self._fetch_smells(graph, project_id, file_path),
            "findings": self._fetch_findings(graph, project_id, file_path),
            "similar": self._fetch_similar(vector, project_id, entity["query_text"], limit=3),
        }

    @staticmethod
    def _both_directions(sections: dict[str, Fetched]) -> list[dict[str, Any]]:
        """What the target depends on, then what depends on it — one list, each row naming its
        direction; empty when the scope did not ask for them."""
        return [
            *({**d, "relationship": "depends_on"} for d in sections.get("dependencies", _NOT_ASKED).entries),
            *({**d, "relationship": "depended_by"} for d in sections.get("dependents", _NOT_ASKED).entries),
        ]

    @staticmethod
    def _brief_for_a_place(
        target: str,
        brief: dict[str, Any],
        fetched: Fetched,
        *,
        entity_conventions_only: bool,
    ) -> dict[str, Any]:
        """The brief of a target no entity carries: the rules that govern its path.

        What it does not do: know the target IS a file. A mistyped entity name reaches here too;
        it then receives no path rule (no glob names it) and, unless the caller receives project
        rules elsewhere, the project rules every file follows — true of any place.
        """
        rules = cast("list[dict[str, Any]]", fetched.entries)
        if entity_conventions_only:
            rules = [rule for rule in rules if rule.get("scope") != "project"]
        brief["conventions"] = rules
        if fetched.degraded:
            brief["degraded"] = [fetched.degraded]
        elif rules:
            brief["summary"] = (
                f"'{target}' is not in the analysed graph — a file not created or not analysed "
                "yet. The rules that govern its path are listed below."
            )
        return brief

    async def _fetch_path_conventions(
        self, graph: GraphServiceStub, project_id: str, path: str, line: ReaderLine = NO_LINE,
    ) -> Fetched:
        """The rules of a path, from the road the Read/Edit hook takes (GetConventionsForPath).

        Declared on failure for the reason `_fetch_conventions` gives: this section is read as
        "the rules for this file", and an unreadable rulebook must never look like an empty one.
        """
        try:
            resp = await graph.get_conventions_for_path(ConventionsForPathRequest(
                project_id=project_id, file_path=path, branch=line.branch, repo_id=line.repo_id, base=line.base,
            ))
            return Fetched.ok(_parse_conventions_payload(resp.json_payload))
        except Exception as exc:
            logger.warning("Failed to fetch the conventions of path %s", path, exc_info=True)
            return Fetched.failed("conventions", path, exc)

    def _empty_brief(self, target: str) -> dict[str, Any]:
        """The shape of a brief with nothing in it.

        `degraded` is always present, even empty. A key that appears only on the failure
        path invites callers to treat its absence as "fine", which is how the whole-brief
        collapse used to reach the reader with no banner at all.
        """
        return {
            "target_fqn": target,
            "target_type": "Unknown",
            # Unresolved: no stored path is known, and the caller's own spelling is not one.
            "target_file": "",
            "arch_context": dict(_EMPTY_ARCH_GROUP),
            "knowledge": [],
            "conventions": [],
            "dependencies": [],
            "smells": [],
            "findings": [],
            "similar": [],
            "summary": f"Could not resolve '{target}' to a known entity.",
            "degraded": [],
        }

    async def _resolve_target(
        self, graph: GraphServiceStub, project_id: str, target: str, line: ReaderLine = NO_LINE,
    ) -> Fetched[dict[str, Any] | None]:
        """Resolve a target to an entity, keeping "not found" apart from "could not look".

        The distinction is the whole point. A failed lookup used to return `None`, and the
        brief then answered "Could not resolve '<target>' to a known entity" — a statement
        about the PROJECT, made when the truth was that graph-service did not answer. It is
        also the earliest short circuit in the handler, so it hid every section behind it.

        A path is asked of graph-service's `ResolveFilePaths` first — the resolution the hook and
        ``check_conventions_before_editing`` read with: the reader's branch layers and the project's
        repository roots. An absolute path names no file there: the MCP tool placed it on evidence
        before it got here. A path naming two files answers ``{"candidates": [...]}``. Only a target
        no file answers reaches the entity query, which cannot return a file.

        ``query_text`` is what a search for the target asks with: a file found by its path is asked
        for by the path the project stores, however the caller spelled it — the caller's words put
        a home directory and a checkout name into the query, and one file then had other
        neighbours by its spelling. Anything else keeps the caller's words: an entity's name finds
        implementations like it, its file path would find its file's neighbours.
        """
        from ai_council_proto.ai_council.graph.v1 import QueryRequest
        try:
            files = json.loads((await graph.resolve_file_paths(ResolveFilePathsRequest(
                project_id=project_id, paths=[target], branch=line.branch, repo_id=line.repo_id,
            ))).json_payload)
            named = (files.get("files") or {}).get(target)
            if named:
                return Fetched.ok({
                    "fqn": named["fqn"], "labels": ["File"], "file_path": named["path"],
                    "query_text": named["path"],
                })
            candidates = (files.get("ambiguous") or {}).get(target)
            if candidates:
                return Fetched.ok({"candidates": list(candidates)})
        except Exception as exc:
            logger.warning("Failed to resolve target %s as a path", target, exc_info=True)
            return Fetched(entries=None, degraded=degraded_marker("resolve", target, exc))
        try:
            # Normalize file paths: "services/state-service" → "services.state-service"
            target_dotted = target.strip("/").replace("/", ".")
            resp = await graph.query(QueryRequest(
                cypher=_RESOLVE_TARGET_CYPHER,
                parameters={
                    "pid": project_id,
                    "target": target,
                    "target_dotted": target_dotted,
                },
                project_id=project_id,
            ))
            for vals in query_rows(resp):
                return Fetched.ok({
                    "fqn": vals.get("fqn") or target,
                    "labels": vals.get("labels") or [],
                    "file_path": vals.get("file_path") or "",
                    "query_text": target,
                })
        except Exception as exc:
            logger.warning("Failed to resolve target %s", target, exc_info=True)
            return Fetched(entries=None, degraded=degraded_marker("resolve", target, exc))
        # A query that ran and matched nothing IS a fact about the project.
        return Fetched.ok(None)

    async def _fetch_conventions(
        self, graph: GraphServiceStub, project_id: str, fqn: str, line: ReaderLine = NO_LINE,
    ) -> Fetched:
        """Fetch entity-scope + project-scope conventions via graph-service RPC.

        graph-service owns Convention storage; calling the dedicated RPC
        avoids duplicating (and drifting from) the underlying Cypher.

        A failure is declared rather than swallowed: this is the section an agent
        reads as "the rules for this module", and the KB-first gate makes
        `brief_me_on` the first call of the turn, so an empty rulebook here is
        acted on immediately.

        The reader's line travels for the same reason the knowledge half carries
        it (ADR-061 B2.4.c): a rule bound to code that exists only on the
        reader's branch is otherwise absent, and an absent rule is indistinguish-
        able from "no rule applies" — which is the one thing a MUST must never
        look like. Measured 2026-09-02: the branch reached `_fetch_knowledge` and
        stopped here, so one brief answered from two views of the project.
        """
        try:
            resp = await graph.get_entity_conventions(
                ProjectEntityRequest(
                    project_id=project_id, fqn=fqn, branch=line.branch, repo_id=line.repo_id, base=line.base,
                ),
            )
            return Fetched.ok(_parse_conventions_payload(resp.json_payload))
        except Exception as exc:
            logger.warning("Failed to fetch conventions for %s", fqn, exc_info=True)
            return Fetched.failed("conventions", fqn, exc)

    async def _fetch_dependencies(
        self, graph: GraphServiceStub, project_id: str, fqn: str,
    ) -> Fetched[list[dict[str, Any]]]:
        """What this entity depends on.

        Declared on failure so that "this module depends on nothing" — a strong claim an
        agent will act on — cannot be produced by an unreachable graph-service.
        """
        from ai_council_proto.ai_council.graph.v1 import QueryRequest
        try:
            resp = await graph.query(QueryRequest(
                cypher=_DEPENDENCIES_CYPHER,
                parameters={"pid": project_id, "fqn": fqn},
                project_id=project_id,
            ))
            return Fetched.ok(_related_entities(resp))
        except Exception as exc:
            logger.warning("Failed to fetch dependencies for %s", fqn, exc_info=True)
            return Fetched.failed("dependencies", fqn, exc)

    async def _fetch_dependents(
        self, graph: GraphServiceStub, project_id: str, fqn: str,
    ) -> Fetched[list[dict[str, Any]]]:
        """What depends on this entity — the blast radius of a change to it."""
        from ai_council_proto.ai_council.graph.v1 import QueryRequest
        try:
            resp = await graph.query(QueryRequest(
                cypher=_DEPENDENTS_CYPHER,
                parameters={"pid": project_id, "fqn": fqn},
                project_id=project_id,
            ))
            return Fetched.ok(_related_entities(resp))
        except Exception as exc:
            logger.warning("Failed to fetch dependents for %s", fqn, exc_info=True)
            return Fetched.failed("dependents", fqn, exc)

    async def _fetch_smells(
        self, graph: GraphServiceStub, project_id: str, file_path: str,
    ) -> Fetched[list[dict[str, Any]]]:
        """Native smells for the target's file, file-keyed (robust to edges)."""
        # No file to ask about is a fact, not a failure: nothing was left unread.
        if not file_path:
            return Fetched.ok([])
        from ai_council_proto.ai_council.graph.v1 import QueryRequest
        try:
            resp = await graph.query(QueryRequest(
                cypher=_SMELLS_FOR_FILE_CYPHER,
                parameters={"pid": project_id, "file_path": file_path},
                project_id=project_id,
            ))
            return Fetched.ok([
                {
                    "type": row.get("type") or "",
                    "severity": row.get("severity") or "",
                    "description": row.get("description") or "",
                    "entity_fqn": row.get("entity_fqn") or "",
                }
                for row in query_rows(resp)
            ])
        except Exception as exc:
            logger.warning(
                "Failed to fetch smells for %s", file_path, exc_info=True,
            )
            return Fetched.failed("smells", file_path, exc)

    async def _fetch_findings(
        self, graph: GraphServiceStub, project_id: str, file_path: str,
    ) -> Fetched[list[dict[str, Any]]]:
        """External findings (SonarQube, …) for the target's file, file-keyed."""
        # No file to ask about is a fact, not a failure: nothing was left unread.
        if not file_path:
            return Fetched.ok([])
        from ai_council_proto.ai_council.graph.v1 import QueryRequest
        try:
            resp = await graph.query(QueryRequest(
                cypher=_FINDINGS_FOR_PATH_CYPHER,
                parameters={"pid": project_id, "file_path": file_path},
                project_id=project_id,
            ))
            return Fetched.ok([
                {
                    "source": row["source"],
                    "kind": row.get("kind") or "",
                    "severity": row.get("severity") or "",
                    "message": row.get("message") or "",
                    "line": row.get("line"),
                }
                for row in query_rows(resp)
                if row.get("source")
            ])
        except Exception as exc:
            logger.warning(
                "Failed to fetch findings for %s", file_path, exc_info=True,
            )
            return Fetched.failed("findings", file_path, exc)

    async def _fetch_knowledge(
        self,
        graph: GraphServiceStub,
        project_id: str,
        fqn: str,
        line: ReaderLine = NO_LINE,
    ) -> Fetched[dict[str, list[dict[str, Any]]]]:
        """Knowledge documenting the target, via graph-service's own RPC: ``entries`` and
        ``replaced_approach`` (KC-2.8, R-KR-32 — judged by graph-service over every entry about the
        target, not over the ten kept here).

        The most expensive section to lose quietly, and the reason AF-6 leads its tier: the
        KB-first gate makes `brief_me_on` the first call of an agent's turn, so "no saved
        knowledge for this entity" is read and acted on before anything else. An agent told
        that by an outage goes and builds a second copy of what already exists.

        This used to run its own Cypher through the generic Query RPC — which
        meant the project's main reading tool saw neither the branch scope nor
        the draft filter, both of which live in graph-service's domain. A brief
        could therefore show another user's draft, and could never be narrowed
        to the reader's branch (ADR-061 §13, found 2026-08-02).

        The RANKING no longer happens here. It used to, for a reason that was true
        while it was written — how to order what the reader gets is a presentation
        decision, not a question about what they may see — and that reason quietly
        stopped covering the facts: ranking signals such as anchor breadth and
        whether an author anchored the entry or the tooling merely touched it live
        on the graph node and cross no RPC, so ranking at this end scored them as
        constants for every entry. graph-service ranks;
        `_KNOWLEDGE_TOP_N` still decides how much of that a brief carries.
        """
        try:
            resp = await graph.get_knowledge_for_briefing(
                ProjectEntityRequest(
                    project_id=project_id, fqn=fqn, branch=line.branch, repo_id=line.repo_id, base=line.base,
                ),
            )
            entries, replaced = _briefing_payload(resp.json_payload)
            return Fetched.ok({
                "entries": _top_with_inherited(entries, _KNOWLEDGE_TOP_N), "replaced_approach": replaced,
            })
        except Exception as exc:
            logger.warning("Failed to fetch knowledge for %s", fqn, exc_info=True)
            return Fetched(
                entries={"entries": [], "replaced_approach": []},
                degraded=degraded_marker("knowledge", fqn, exc),
            )

    async def _fetch_arch_group(
        self, graph: GraphServiceStub, project_id: str, fqn: str,
    ) -> Fetched[dict[str, str]]:
        """The architectural group the target sits in, if any."""
        from ai_council_proto.ai_council.graph.v1 import QueryRequest
        try:
            resp = await graph.query(QueryRequest(
                cypher=_ARCH_GROUP_CYPHER,
                parameters={"pid": project_id, "fqn": fqn},
                project_id=project_id,
            ))
            for vals in query_rows(resp):
                return Fetched.ok({
                    "arch_group": vals.get("group_name") or "",
                    "layer": "",
                    "bounded_context": vals.get("style") or "",
                })
        except Exception as exc:
            logger.warning("Failed to fetch arch group for %s", fqn, exc_info=True)
            return Fetched(entries=_EMPTY_ARCH_GROUP, degraded=degraded_marker(
                "arch_group", fqn, exc,
            ))
        return Fetched.ok(_EMPTY_ARCH_GROUP)

    async def _fetch_similar(
        self,
        vector: VectorServiceStub,
        project_id: str,
        query_text: str,
        limit: int = 3,
    ) -> Fetched[list[dict[str, Any]]]:
        """Semantic search via vector-service for similar implementations."""
        try:
            resp = await vector.search(SearchRequest(
                collection_name=CODE_ELEMENTS,
                query_text=query_text,
                limit=limit,
                filter={"project_id": project_id},
            ))
            floor = code_floor_on(BRIEFING_SIMILARITY_FLOOR, model_that_answered(resp.model, CODE_ELEMENTS))
            return Fetched.ok([
                {
                    "fqn": r.fqn.value if r.fqn else "",
                    "name": r.metadata.get("name", ""),
                    "node_type": r.metadata.get("label", ""),
                    "file_path": r.metadata.get("file_path", r.metadata.get("path", "")),
                    "start_line": int(r.metadata.get("start_line", "0")),
                    "snippet": r.text[:500] if r.text else "",
                    "score": r.score,
                    "patterns": [],
                    "knowledge": [],
                }
                for r in resp.results
                if floor is None or r.score >= floor
            ])
        except Exception as exc:
            logger.warning("Vector search failed for brief", exc_info=True)
            return Fetched.failed("similar", query_text, exc)


# ---------------------------------------------------------------------------
# ConventionCheckHandler
# ---------------------------------------------------------------------------

class ConventionCheckHandler:
    """Check applicable conventions before editing files."""

    async def check(
        self,
        project_id: str,
        paths: list[str],
        intent: str = "",
        line: ReaderLine = NO_LINE,
    ) -> dict[str, Any]:
        """Check conventions for the given paths.

        Returns per-path convention results and intent-level warnings.
        """
        # See `BriefingHandler.brief` for why both peers are opened here rather than
        # inside the readers, and why through `create_stub`.
        graph, graph_channel = create_stub(GraphServiceStub, settings.graph_service_host)
        vector, vector_channel = create_stub(
            VectorServiceStub, settings.vector_service_host,
        )
        try:
            # Parallel: fetch context for each path + project conventions.
            tasks: list[Any] = [
                self._check_path(graph, vector, project_id, path, line)
                for path in paths
            ]
            tasks.append(self._fetch_project_conventions(graph, project_id))
            # AM-11.4: procedures are fetched only when the caller stated an intent. With no
            # intent there is nothing to match against, and delivering all of them would turn
            # the channel into noise — so the round trip is not even made.
            want_procedures = bool(intent.strip())
            if want_procedures:
                tasks.append(self._fetch_procedures(graph, project_id))

            # Not `gather_sections`: the task list here is built at runtime (one per path,
            # plus an optional procedures fetch), so it has no fixed set of names to bind
            # markers to. The collection below is therefore explicit, and the end-to-end
            # case in `test_every_section_declares_its_failure.py` is what keeps it honest.
            results_raw = await asyncio.gather(*tasks)
            procedures_fetch: Fetched[list[dict[str, Any]]] | None = None
            if want_procedures:
                procedures_fetch = cast("Fetched[list[dict[str, Any]]]", results_raw[-1])
                results_raw = results_raw[:-1]
            path_results = list(results_raw[:-1])
            project_fetch = cast("Fetched[list[dict[str, Any]]]", results_raw[-1])
            project_conventions_raw = project_fetch.entries

            # Collected from every section that failed, then handed to the
            # caller. Without this the declaration would die inside the handler
            # and the answer would go out looking complete.
            degraded: list[dict[str, str]] = []
            if project_fetch.degraded:
                degraded.append(project_fetch.degraded)
            if procedures_fetch is not None and procedures_fetch.degraded:
                degraded.append(procedures_fetch.degraded)
            for pr in path_results:
                degraded.extend(cast("list[dict[str, str]]", pr.pop("degraded", [])))

            # Project-wide conventions are returned ONCE at the top level,
            # filtered to ones the caller actually needs (see module-level
            # comment on `_filter_project_conventions`).  The previous
            # multiply-into-every-path behaviour produced 100KB+ outputs.
            project_conventions = _filter_project_conventions(
                project_conventions_raw, paths, intent,
            )

            # Generate intent warnings against both path-bound and
            # project-wide must-conventions.
            intent_fetch = await self._check_intent(
                vector, path_results, project_conventions, intent,
            )
            if intent_fetch.degraded:
                degraded.append(intent_fetch.degraded)

            # Match on the light listing, then fetch bodies for the FEW that matched.
            # `list_knowledge` omits `content` by design — bodies are large and most
            # callers do not want them — and a procedure delivered without its body tells
            # the agent nothing. Live verification caught exactly that: the match fired,
            # the title arrived, and the instruction was empty.
            matched = [
                entry for entry in (procedures_fetch.entries if procedures_fetch else [])
                if procedure_matches_intent(entry, intent)
            ]
            procedures_hydrated = await self._hydrate_procedures(graph, project_id, matched)
            if procedures_hydrated.degraded:
                degraded.append(procedures_hydrated.degraded)

            return {
                "results": path_results,
                "project_conventions": project_conventions,
                "warnings": intent_fetch.entries,
                "degraded": degraded,
                # A separate list from the conventions: a convention is a RULE the caller
                # must obey, a procedure is an INSTRUCTION for how to do the thing, and one
                # list would make an instruction read as a constraint.
                "procedures": procedures_hydrated.entries,
            }
        except Exception as exc:
            # The whole check collapsed, which is the most misleading empty of
            # all: "no rules anywhere". Say so instead.
            logger.exception("ConventionCheckHandler.check failed")
            return {
                "results": [], "project_conventions": [], "warnings": [], "procedures": [],
                "degraded": [Fetched.failed("check", ",".join(paths), exc).degraded or {}],
            }
        finally:
            await close_channel_safely(graph_channel)
            await close_channel_safely(vector_channel)

    async def _check_path(
        self,
        graph: GraphServiceStub,
        vector: VectorServiceStub,
        project_id: str,
        path: str,
        line: ReaderLine = NO_LINE,
    ) -> dict[str, Any]:
        """Get conventions and smells for a single path, on the reader's line."""
        try:
            resp = await graph.get_context_for_path(
                ConventionsForPathRequest(
                    project_id=project_id, file_path=path, branch=line.branch, repo_id=line.repo_id, base=line.base,
                ),
            )
            data = json.loads(resp.json_payload)
            resolved_fqn = data.get("entity_fqn", path)

            # Fetch positive examples from vector search.
            examples = await self._fetch_positive_examples(vector, project_id, path)

            return {
                # Always present, even empty: `check` lifts this key out of every path
                # result, and a key that exists only on the failure branch made a
                # nested failure (vector-service down) invisible at the top level.
                "degraded": [examples.degraded] if examples.degraded else [],
                "path": path,
                "resolved_fqn": resolved_fqn,
                "conventions": data.get("conventions", []),
                "recent_violations": [
                    {
                        "type": s.get("type", ""),
                        "severity": s.get("severity", ""),
                        "description": s.get("description", ""),
                        # Prefer per-smell entity_fqn (child function/class)
                        # over the module-level fallback, so the caller knows
                        # which specific entity carries the smell.
                        "entity_fqn": s.get("entity_fqn") or resolved_fqn,
                    }
                    for s in data.get("smells", [])
                ],
                # External findings (source-first) for the file — unified with
                # native smells by the consumer; source kept as metadata.
                "findings": data.get("findings", []),
                "positive_examples": examples.entries,
                # Which knowledge is bound to this path, by address: this check is not a knowledge
                # channel (the hook and brief_me_on carry the bodies), but its reader has to tell a
                # bound entry from an unbound one — mcp-server's `not_bound_here` lists entries
                # near the file that are NOT bound to it. Dropped here until 2026-09-30, it listed
                # the keycloak class's own #53238 and #52802 under that claim.
                "bound_knowledge_fqns": _bound_knowledge_fqns(data),
                "bound_knowledge_count": int(data.get("knowledge_candidates") or 0),
            }
        except Exception as exc:
            logger.warning("Failed to check path %s", path, exc_info=True)
            return {
                "degraded": [Fetched.failed("path", path, exc).degraded or {}],
                "path": path,
                "resolved_fqn": path,
                "conventions": [],
                "recent_violations": [],
                "positive_examples": [],
                "bound_knowledge_fqns": [],
                "bound_knowledge_count": 0,
            }

    async def _hydrate_procedures(
        self,
        graph: GraphServiceStub,
        project_id: str,
        matched: list[dict[str, Any]],
    ) -> Fetched[list[dict[str, Any]]]:
        """Fetch the body of each matched procedure, concurrently.

        Only the matches are hydrated, so the cost is proportional to what will actually be
        delivered rather than to how many procedures the project has.

        A body that cannot be read yields the entry WITHOUT one rather than dropping it: the
        title and its condition still tell the reader something exists and where to look,
        while silently omitting it would hide the fact that a procedure applied.

        The empty body is DECLARED, though. A procedure whose instruction is blank reads as
        "there is nothing more to say here" — which is precisely wrong when the instruction
        exists and could not be fetched.
        """
        if not matched:
            return Fetched.ok([])

        unread: list[str] = []

        async def one(entry: dict[str, Any]) -> dict[str, Any]:
            content = ""
            try:
                resp = await graph.get_knowledge(
                    ProjectEntityRequest(project_id=project_id, fqn=entry.get("fqn", "")),
                )
                content = str(json.loads(resp.json_payload).get("content") or "")
            except Exception:
                logger.warning(
                    "Could not read the body of procedure %s", entry.get("fqn", ""),
                    exc_info=True,
                )
                unread.append(str(entry.get("fqn", "")))
            return {
                "fqn": entry.get("fqn", ""),
                "title": entry.get("title", ""),
                "content": content,
                "applies_when": entry.get("applies_when", ""),
            }

        hydrated = list(await asyncio.gather(*[one(entry) for entry in matched]))
        if not unread:
            return Fetched.ok(hydrated)
        return Fetched(
            entries=hydrated,
            degraded=degraded_marker(
                "procedure_body",
                ",".join(unread[:3]),
                RuntimeError(f"{len(unread)} of {len(matched)} procedure bodies unread"),
            ),
        )

    async def _fetch_procedures(
        self, graph: GraphServiceStub, project_id: str,
    ) -> Fetched:
        """Fetch this project's `procedure` entries for intent matching (AM-11.4).

        A `Fetched` rather than a bare list, for the same reason the convention fetch is one:
        a failure here must be DECLARED. An empty procedure list looks identical to "this
        project has no procedures", and an agent told nothing writes code as if there were
        nothing to know.
        """
        try:
            resp = await graph.list_knowledge(
                ListKnowledgeRequest(project_id=project_id, type=PROCEDURE_TYPE),
            )
            payload = json.loads(resp.json_payload)
            return Fetched.ok(list(payload.get("entries") or []))
        except Exception as exc:
            logger.warning("Failed to fetch procedures", exc_info=True)
            return Fetched.failed("procedures", project_id, exc)

    async def _fetch_project_conventions(
        self, graph: GraphServiceStub, project_id: str,
    ) -> Fetched:
        """Fetch project-scope conventions via graph-service RPC.

        Delegates to graph-service's ``GetProjectConventions`` so rag-service
        never touches Convention storage internals directly. This is the fix
        for the filter drift where the old raw Cypher used ``enabled: true``
        (boolean) while graph-service persists ``enabled: 'true'`` (string).
        """
        try:
            resp = await graph.get_project_conventions(
                ProjectRequest(project_id=project_id),
            )
            return Fetched.ok(_parse_conventions_payload(resp.json_payload))
        except Exception as exc:
            # Project-scope rules reach every file and are the channel the
            # default conventions ride on, so losing them quietly is the worst
            # case of the class: the agent writes code having been told the
            # project has no rules at all.
            logger.warning("Failed to fetch project conventions", exc_info=True)
            return Fetched.failed("project_conventions", "", exc)

    async def _fetch_positive_examples(
        self,
        vector: VectorServiceStub,
        project_id: str,
        path: str,
        limit: int = 3,
    ) -> Fetched[list[dict[str, Any]]]:
        """Find well-implemented similar code via vector search.

        Skips two flavours of useless results:

          1. Empty ``r.text`` — the vector store has nothing to chunk for
             this entity.
          2. Synthetic graph-fallback descriptors of the form
             ``"<NodeType>: <FQN> | name: <name>"`` — emitted when the
             collection only has the entity's metadata, not its source.
             These render as pure FQN noise in the formatter (the FQN
             repeated twice with no code) and carry no guidance: a positive
             example without code is not an example.
        """
        try:
            # Use the file path as a query — semantic match on code_elements.
            resp = await vector.search(SearchRequest(
                collection_name=CODE_ELEMENTS,
                query_text=path,
                limit=limit,
                filter={"project_id": project_id},
            ))
            floor = code_floor_on(POSITIVE_EXAMPLE_FLOOR, model_that_answered(resp.model, CODE_ELEMENTS))
            examples: list[dict[str, Any]] = []
            for r in resp.results:
                if floor is not None and r.score < floor:
                    continue
                snippet = r.text[:500] if r.text else ""
                if not snippet or _is_synthetic_descriptor(snippet):
                    continue
                examples.append({
                    "fqn": r.fqn.value if r.fqn else "",
                    "name": r.metadata.get("name", ""),
                    "node_type": r.metadata.get("label", ""),
                    "file_path": r.metadata.get("file_path", r.metadata.get("path", "")),
                    "start_line": int(r.metadata.get("start_line", "0")),
                    "snippet": snippet,
                    "score": r.score,
                    "patterns": [],
                    "knowledge": [],
                })
            return Fetched.ok(examples)
        except Exception as exc:
            logger.warning("Vector search for positive examples failed", exc_info=True)
            return Fetched.failed("positive_examples", path, exc)

    async def _check_intent(
        self,
        vector: VectorServiceStub,
        path_results: list[dict[str, Any]],
        project_conventions: list[dict[str, Any]],
        intent: str,
    ) -> Fetched[list[dict[str, Any]]]:
        """Semantic intent-vs-must-convention conflict check (M9).

        Embeds the intent together with description fragments of every
        applicable must-convention and warns when the best fragment's cosine
        similarity clears ``settings.intent_conflict_threshold``. The warning
        quotes that fragment so the caller sees what exactly conflicts.

        Still fails open — an Embed failure yields no warnings rather than failing the
        answer — but the failure is now DECLARED. "No conflict with any must-rule" is a
        reassurance, and an unreachable embedder must not be able to issue it.
        """
        # Nothing was asked, so nothing was left unread.
        if not intent:
            return Fetched.ok([])

        conventions: list[dict[str, Any]] = []
        seen_fqns: set[str] = set()
        for conv in (
            [c for pr in path_results for c in pr["conventions"]]
            + list(project_conventions)
        ):
            fqn = conv.get("fqn", "")
            if conv.get("severity") != "must" or fqn in seen_fqns:
                continue
            seen_fqns.add(fqn)
            conventions.append(conv)
        # No must-rules in scope means there is nothing this check could have found.
        if not conventions:
            return Fetched.ok([])

        fragment_texts: list[str] = []
        spans: list[tuple[dict[str, Any], list[str]]] = []
        for conv in conventions:
            fragments = _intent_fragments(
                f"{conv.get('name', '')}. {conv.get('description', '')}"
            )
            spans.append((conv, fragments))
            fragment_texts.extend(fragments)

        # TWO calls, not one batch (AF-222). The intent is what we are searching WITH and the
        # rule fragments are what we are searching THROUGH, so on an asymmetric model they are
        # not the same call — one instruction prefix, one none. They used to travel together
        # in a single `EmbedRequest`, which is exactly the shape that cannot express a side.
        try:
            intent_resp, fragment_resp = await asyncio.gather(
                vector.embed(EmbedRequest(
                    texts=[intent], side=EmbeddingSide.QUERY,
                )),
                vector.embed(EmbedRequest(
                    texts=fragment_texts, side=EmbeddingSide.DOCUMENT,
                )),
            )
            intent_vectors = [list(e.values) for e in intent_resp.embeddings]
            vectors = [list(e.values) for e in fragment_resp.embeddings]
        except Exception as exc:
            logger.warning(
                "Intent-conflict embedding failed; skipping intent warnings",
                exc_info=True,
            )
            return Fetched.failed("intent_check", intent, exc)
        if len(intent_vectors) != 1 or len(vectors) != len(fragment_texts):
            logger.warning(
                "Embed returned %d intent + %d fragment vectors for 1 + %d texts; "
                "skipping intent warnings",
                len(intent_vectors), len(vectors), len(fragment_texts),
            )
            return Fetched.failed(
                "intent_check",
                intent,
                RuntimeError(
                    f"embedder returned {len(intent_vectors)}+{len(vectors)} vectors for "
                    f"1+{len(fragment_texts)} texts"
                ),
            )

        intent_vec = intent_vectors[0]
        threshold = settings.intent_conflict_threshold
        warnings: list[dict[str, Any]] = []
        offset = 0
        for conv, fragments in spans:
            best_score, best_fragment = 0.0, ""
            for i, fragment in enumerate(fragments):
                score = _cosine(intent_vec, vectors[offset + i])
                if score > best_score:
                    best_score, best_fragment = score, fragment
            offset += len(fragments)
            if best_score < threshold:
                continue
            warnings.append({
                "convention_name": conv["name"],
                "severity": "must",
                "reason": (
                    f"Intent likely conflicts with must-convention "
                    f"'{conv['name']}' (similarity {best_score:.2f}). "
                    f"Conflicting fragment: \"{best_fragment}\". The full rule is "
                    f"in this answer when it carries it, in the project rulebook "
                    f"your context window holds, or in list_conventions()."
                ),
            })
        warnings.sort(
            key=lambda w: w["reason"], reverse=False,
        )
        return Fetched.ok(warnings)


# ---------------------------------------------------------------------------
# SimilarityHandler
# ---------------------------------------------------------------------------

class SimilarityHandler:
    """Find similar implementations via semantic search."""

    async def find(
        self,
        project_id: str,
        description: str,
        entity_type: str = "",
        limit: int = 10, *, line: SearchLine,
    ) -> dict[str, Any]:
        """Search for similar implementations in code_elements and knowledge.

        Returns ranked results with code fragments and linked knowledge, plus what
        could not be read. Both knowledge halves — the entries matching the description and
        the ones attached to each code row — are what the asker's ``line`` sees (BR-4.5b).

        Declaring the failure matters more here than almost anywhere else in this
        module. The tool exists to be called BEFORE writing new code, precisely so the
        author does not invent a pattern the project already has. With vector-service
        down, the previous shape answered `results: []` — "this project contains
        nothing like that" — which is the one sentence that sends the caller off to
        invent it. Two searches ran under `return_exceptions=True` and both exceptions
        were dropped on the floor; the outer handler turned any remaining failure into
        the same empty answer.
        """
        effective_limit = min(limit, 50) if limit > 0 else 10

        # See `BriefingHandler.brief` for why both peers are opened here, once, and
        # through `create_stub`.
        vector, vector_channel = create_stub(
            VectorServiceStub, settings.vector_service_host,
        )
        graph, graph_channel = create_stub(
            GraphServiceStub, settings.graph_service_host,
        )
        try:
            # One call awaits both searches AND collects their markers, so a search
            # added here cannot be awaited without being declared.
            sections, degraded = await gather_sections(
                code=self._search_code(
                    vector, project_id, description, entity_type, effective_limit,
                ),
                knowledge=self._search_knowledge(
                    vector, graph, project_id, description, effective_limit // 2 or 1, line=line,
                ),
            )
            code_hits = cast("list[dict[str, Any]]", sections["code"].entries)
            knowledge_hits = cast("list[dict[str, Any]]", sections["knowledge"].entries)

            # Test helpers are noise when looking for a pattern to copy — filter by
            # path-style FQN (M13, mirrors M7). Filtering happens here rather than in
            # the search so `total_searched` keeps meaning "vectors looked at".
            results = [r for r in code_hits if not is_test_fqn(r["fqn"])]

            # Enrich code results with the knowledge LINKED to them. No longer gated on the
            # semantic search having returned something: the two are different questions, and
            # using one as a switch for the other made a caller's linked knowledge appear or
            # vanish for a reason that had nothing to do with them.
            if results:
                enriched = await self._enrich_with_knowledge(graph, project_id, results, line=line)
                if enriched.degraded:
                    degraded.append(enriched.degraded)

            # Enrich code results with L5/L7 detected design patterns.
            if results:
                patterned = await self._enrich_with_patterns(graph, project_id, results)
                if patterned.degraded:
                    degraded.append(patterned.degraded)

            # Sort by score descending, limit.
            results.sort(key=lambda x: -x["score"])
            results = results[:effective_limit]

            return {
                "results": results,
                # Knowledge that matches the DESCRIPTION, beside the knowledge attached to
                # the code rows. Separate keys because they answer separate questions, and
                # collapsing them would hide which is which from the reader.
                "matched_knowledge": knowledge_hits,
                "total_searched": len(code_hits) + len(knowledge_hits),
                "degraded": degraded,
            }
        except Exception as exc:
            logger.exception("SimilarityHandler.find failed")
            return {
                "results": [],
                "matched_knowledge": [],
                "total_searched": 0,
                "degraded": [
                    Fetched.failed("similar", description, exc).degraded or {},
                ],
            }
        finally:
            await close_channel_safely(vector_channel)
            await close_channel_safely(graph_channel)

    async def _search_code(
        self,
        vector: VectorServiceStub,
        project_id: str,
        query_text: str,
        entity_type: str,
        limit: int,
    ) -> Fetched[list[dict[str, Any]]]:
        """Semantic search over `code_elements`, mapped but unfiltered."""
        try:
            resp = await vector.search(SearchRequest(
                collection_name=CODE_ELEMENTS,
                query_text=query_text,
                limit=limit,
                filter=self._build_filter(project_id, entity_type),
            ))
        except Exception as exc:
            logger.warning("Similarity code search failed", exc_info=True)
            return Fetched.failed("similar_code", query_text, exc)
        floor = code_floor_on(CODE_SIMILARITY_FLOOR, model_that_answered(resp.model, CODE_ELEMENTS))
        return Fetched.ok([
            {
                "fqn": r.fqn.value if r.fqn else "",
                "name": r.metadata.get("name", ""),
                "node_type": r.metadata.get("label", ""),
                "file_path": r.metadata.get("file_path", r.metadata.get("path", "")),
                "start_line": int(r.metadata.get("start_line", "0")),
                "snippet": r.text[:500] if r.text else "",
                "score": r.score,
                "patterns": [],
                "knowledge": [],
            }
            for r in resp.results
            if floor is None or r.score >= floor
        ])

    async def _search_knowledge(
        self,
        vector: VectorServiceStub,
        graph: GraphServiceStub,
        project_id: str,
        query_text: str,
        limit: int, *, line: SearchLine,
    ) -> Fetched[list[dict[str, Any]]]:
        """Semantic search over the KNOWLEDGE collection for entries about the description.

        It searched `architecture` — arch groups, endpoints, detected patterns — while being
        called `knowledge` everywhere and while this tool's docstring promised "linked
        knowledge entries". So `find_similar_implementations` had never once returned a
        written entry, on any installation (AF-144: four readers, four independent omissions
        of the one collection that holds them).

        What made it worse than a missing feature: the result was used ONLY as an on/off gate
        for the per-entity enrichment below, and never read. Whether a caller got any of their
        project's knowledge therefore turned on whether an unrelated search happened to hit.

        The rows carry their title and body now, because they answer in their own right: an
        entry about the thing being built is worth reading even when the code most like it
        lives somewhere else entirely.
        """
        try:
            resp = await vector.search(SearchRequest(
                collection_name=KNOWLEDGE_COLLECTION,
                query_text=query_text,
                limit=limit,
                filter={"project_id": project_id},
            ))
        except Exception as exc:
            logger.warning("Similarity knowledge search failed", exc_info=True)
            return Fetched.failed("similar_knowledge", query_text, exc)
        # The relevance floor of the model that scored these rows (ADR-199); `None` — a model
        # nobody measured — carries them unfiltered rather than cut by another model's number.
        floor = relevance_floor_for_model(model_that_answered(resp.model, KNOWLEDGE_COLLECTION))
        hits = [
            r for r in resp.results
            if r.fqn and r.fqn.value and (floor is None or r.score >= floor)
        ]
        try:
            # ADR-126: the index holds a point for every entry — another user's draft, a
            # deleted one — and this page prints a title and 200 characters of body. The caller
            # is not known here, so the published entries only.
            visible = await visible_knowledge_fqns(graph, project_id, (r.fqn.value for r in hits), line=line)
        except Exception as exc:
            logger.warning("Visibility check for similar knowledge failed", exc_info=True)
            return Fetched.failed("similar_knowledge", query_text, exc)
        return Fetched.ok([
            {
                "fqn": r.fqn.value,
                "title": r.metadata.get("title", ""),
                "type": r.metadata.get("type", ""),
                "content": (r.text or "")[:200],
                "score": r.score,
            }
            for r in hits
            # A point of another line's revision (BR-4.5) passes only to a reader that gets that text.
            if admitted(project_id, r.fqn.value, visible, revision=point_revision(r.metadata))
        ])

    def _build_filter(
        self, project_id: str, entity_type: str,
    ) -> dict[str, str]:
        f: dict[str, str] = {"project_id": project_id}
        if entity_type:
            f["label"] = entity_type
        return f

    async def _enrich_with_knowledge(
        self,
        graph: GraphServiceStub,
        project_id: str,
        results: list[dict[str, Any]], *, line: SearchLine,
    ) -> Fetched[None]:
        """Enrich code results with linked knowledge entries from graph, as the asker's ``line`` sees them.

        One marker for the section, not one per FQN: a dead graph-service would
        otherwise mint a marker for every result and bury the rest of the banner. A
        PARTIAL failure still declares — "some of these results may be missing the
        knowledge attached to them" is exactly what the reader needs to know.
        """
        failure: tuple[str, BaseException] | None = None
        for result in results:
            fqn = result["fqn"]
            if not fqn:
                continue
            try:
                # Same RPC as the brief, for the same reason: the branch
                # scope and the draft filter live in graph-service, and a
                # raw query here would see neither.
                resp = await graph.get_knowledge_for_briefing(ProjectEntityRequest(
                    project_id=project_id, fqn=fqn, branch=line.branch, repo_id=line.repo_id, base=line.base,
                ))
                entries, _ = _briefing_payload(resp.json_payload)
                result["knowledge"] = [
                    {
                        "fqn": e.get("fqn", ""),
                        "type": e.get("type", ""),
                        "title": e.get("title", ""),
                        "content": (e.get("content") or "")[:200],
                        "created_at": e.get("created_at", ""),
                    }
                    for e in entries
                ]
            except Exception as exc:  # noqa: PERF203
                logger.warning(
                    "knowledge enrichment failed for %s", fqn, exc_info=True,
                )
                if failure is None:
                    failure = (fqn, exc)
        if failure is not None:
            return Fetched(
                entries=None,
                degraded=degraded_marker("knowledge_enrichment", *failure),
            )
        return Fetched.ok(None)

    async def _enrich_with_patterns(
        self,
        graph: GraphServiceStub,
        project_id: str,
        results: list[dict[str, Any]],
    ) -> Fetched[None]:
        """Populate `result["patterns"]` from IMPLEMENTS_PATTERN edges.

        Uses a single batched UNWIND query across all result FQNs so
        enrichment cost is O(1) graph calls independent of result count.
        Non-critical — patterns decorate a result rather than carry it — but the
        failure is DECLARED: a result list with no patterns on it otherwise reads
        as "none of this implements a known pattern".
        """
        fqns = [r["fqn"] for r in results if r.get("fqn")]
        if not fqns:
            return Fetched.ok(None)

        from ai_council_proto.ai_council.graph.v1 import QueryRequest

        # gRPC `map<string,string>` forces string values; graph-service
        # JSON-decodes list-shaped params via _parse_query_params so
        # `UNWIND $fqns` receives a native list on the Neo4j side.
        try:
            # Decoded inside the try: a reply that cannot be read is the same failed read.
            rows = query_rows(await graph.query(QueryRequest(
                cypher=_PATTERNS_FOR_ENTITIES_CYPHER,
                parameters={
                    "pid": project_id,
                    "fqns": json.dumps(fqns),
                },
                project_id=project_id,
            )))
        except Exception as exc:
            logger.warning("pattern enrichment query failed", exc_info=True)
            return Fetched(
                entries=None,
                degraded=degraded_marker("pattern_enrichment", fqns[0], exc),
            )

        by_fqn: dict[str, list[str]] = {}
        for vals in rows:
            fqn = vals.get("fqn") or ""
            ptype = vals.get("type") or ""
            if not fqn or not ptype:
                continue
            bucket = by_fqn.setdefault(fqn, [])
            if ptype not in bucket:
                bucket.append(ptype)

        for result in results:
            result["patterns"] = by_fqn.get(result["fqn"], [])
        return Fetched.ok(None)
