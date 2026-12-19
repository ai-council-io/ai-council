"""Ticket ↔ code links: the ``:MENTIONS`` edge, and why a ticket has none (AF-69).

``knowledge/note/1149a495468347efa78da9a106d06e8a`` has declared ``(Ticket)-[:MENTIONS]->(File|Class|Function|
CodePackage|ArchGroup)`` since ADR-056, and nothing has ever written it. A declared
edge that is never written reads as a working link — the same defect class as
``QueryVariants.since`` and ``superseded_by`` — so every reader who wanted "in which
ticket was X done" either fell back to matching words or gave up.

## Where the evidence comes from

The distillation agent (ADR-056 phase 5) writes one ``:KnowledgeEntry`` per ticket and names
the code it touched in ``affected_patterns``; ``knowledge._link_to_entities`` resolves
those patterns into ``(KnowledgeEntry)-[:DOCUMENTS]->(Entity)``. So the graph has always
known the ticket→code relation as a two-hop shape:

    (:Ticket)<-[:DISTILLED_FROM]-(:KnowledgeEntry)-[:DOCUMENTS]->(code)

This module materialises that shape as ``:MENTIONS``. Two reasons it is materialised
rather than read as a traversal, both of which the implementation has to keep true:

* **The contract outlives its evidence.** ``source`` names which evidence produced the
  edge. Today there is one — ``distilled``. The half of the schema comment that is not
  covered yet ("the source's related revisions") is a genuinely non-derivable source, and
  when it lands readers do not change.
* **The reverse direction is the expensive one.** "Which tickets touched this file" runs
  backwards through every ``DOCUMENTS`` edge in the project (132 784 of them on the
  reference installation) against 204 tickets. One edge makes it a lookup.

## Why a materialised copy is allowed to exist here

This project has an explicit precedent against denormalising a derivable value (see the
entry "Session ``edited_files`` derived from ``client_hook_event`` — no denormalised
column"). The difference is not that the derivation is expensive; it is that this copy is
**proved** rather than trusted: :func:`reconcile_ticket_mentions` computes the derived set
and makes the stored set equal to it — adding what is missing and deleting what no longer
follows — so a second run of the same reconcile changes nothing. Drift is not prevented by
discipline at the write sites; it is erased on every sweep, exactly as the ticket sync
already does for the denormalised ``distill_state``.

## What is deliberately NOT decided here

No ``confidence`` number, and no cut-off on how many entities a ticket may mention. A note
that resolved to 96 entities is a topic note rather than a precise reference, but the bar
that separates the two is a judgement, and this programme has repeatedly found that a
threshold chosen by judgement is a defect (AF-104, AF-108). Ranking and trimming therefore
happen on the READ side, inside the response budget, which announces what it dropped.

## Emptiness is an answer, and it has causes

143 of 208 distilled notes on the reference installation resolve to no code at all. Until
now every one of them looked identical from outside: an empty list. :func:`diagnose_tickets`
separates the four causes, because they call for four different actions — see
:data:`REASON_NOT_DISTILLED` and friends.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from ai_council_shared.graph_labels import specific_label
from ai_council_shared.knowledge_source_key import (
    ticket_id_from_tags,
    ticket_ids_from_tags,
    ticket_number_in_title,
)

from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.provenance import (
    PROVENANCE_SOURCE,
    PROVENANCE_WORK_REF,
    SOURCE_DISTILL,
)
from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

__all__ = [
    "MENTIONS_SOURCES",
    "REASON_LINKED",
    "REASON_NOT_DISTILLED",
    "REASON_NO_MATCH",
    "REASON_NO_PATTERNS",
    "REASON_TOPIC_WORD",
    "SOURCE_DISTILLED",
    "diagnose_tickets",
    "get_ticket_code_links",
    "own_ticket",
    "prune_contradictory_distill_links",
    "reconcile_ticket_mentions",
]

#: Which evidence produced a ``:MENTIONS`` edge. A closed set so the field stays
#: queryable, and so a reader can weigh a link derived from a distilled note against a
#: link that will one day come from the tracker's own linked revisions (AF-145).
SOURCE_DISTILLED = "distilled"
MENTIONS_SOURCES = frozenset({SOURCE_DISTILLED})

#: Labels that are NOT code and must never be the target of ``:MENTIONS``.
#:
#: Two families, excluded for two different reasons.
#:
#: **Not code at all.** ``:Ticket`` is here for a reason that surprises: every node written
#: through ``upsert_node`` gets the ``:Entity`` marker, tickets included — the docstring in
#: ``orchestrator_service.ticket_graph`` that said otherwise was stale. So a pattern like
#: ``ticket/redmine/10583`` can legally produce a ``DOCUMENTS`` edge onto another ticket,
#: and without this guard a ticket would "mention" a ticket as though it were code.
#:
#: **Statements ABOUT code, rather than code.** A smell, a finding, a measure or a detected
#: pattern is a claim someone made about a file; it is not an area a ticket touched. Found
#: by looking at the rendered panel, not at the code: a ticket showed
#: ``smell/long_method:build_orchestrator`` in "code this ticket touched", and the same
#: smell appeared again two sections below under "known problems" — the pattern
#: ``build_orchestrator`` matches the smell's FQN as readily as the function's. One fact,
#: two places, one of them wrong.
_NON_CODE_LABELS = (
    "KnowledgeEntry",
    "Convention",
    "Ticket",
    "TicketSource",
    "Finding",
    "ArchSmell",
    "DetectedPattern",
    "Measure",
    "QualityAssessment",
    "FitnessFunction",
    "LayerMetadata",
    "KnowledgeReviewAcquittal",
    "AnalysisSource",
    "Branch",
)

_CODE_TARGET = " AND ".join(f"NOT n:{label}" for label in _NON_CODE_LABELS)

#: The ticket has no distilled note at all — distillation has not run for it.
REASON_NOT_DISTILLED = "not_distilled"
#: The note exists and named no code. The ticket may simply not be about code.
REASON_NO_PATTERNS = "no_patterns"
#: Every pattern the note named matched MORE entities than the precision guard allows,
#: so ``_link_to_entities`` dropped it as a topic word rather than a reference.
REASON_TOPIC_WORD = "topic_word"
#: Every pattern matched nothing in this project. On the reference installation this is
#: what a ticket source bound to a project whose repositories hold different code looks
#: like — 102 tickets out of 102, and nothing said so before this reason existed.
REASON_NO_MATCH = "no_match"
#: Nothing matched, and at least one pattern could not be COUNTED (its query failed or ran out
#: of its bound — ``count_pattern_matches`` leaves such a pattern out). No cause is claimed:
#: read as zero, that pattern would say the ticket's code is not in this project, and the repair
#: offered for ``no_match`` — check the source's binding — would repair the one thing not broken.
#: The same word the ticket-advice surface already uses for "no claim" (``rag_service.ticket_advice``).
REASON_UNKNOWN = "unknown"
#: Not empty at all.
REASON_LINKED = "linked"


# ---------------------------------------------------------------------------
# Reconcile
# ---------------------------------------------------------------------------

#: Add every link the evidence implies. MERGE on (type, source, via) so a second run
#: writes nothing new, and so an edge can be traced back to the note that justifies it.
#:
#: **The full delivery predicate, and the narrower one written here first was wrong.**
#:
#: The first version of this comment argued for `deleted_at IS NULL` alone: "this query
#: delivers nothing — it derives `MENTIONS` edges from notes, and an edge is not the note."
#: That reasoning was written before its own subject was measured, and the measurement
#: reverses it: **both read queries return `m.via`, which IS the note's FQN**, and neither
#: applies any predicate. So the edge is a durable, unfiltered projection of the note's
#: existence, not an unrelated fact about code.
#:
#: A private or unreviewed draft could therefore materialise a permanent edge that anyone
#: reading this project's ticket links can see. The FQN is opaque — no title, no body, and
#: `get_knowledge` still refuses the entry itself — so what leaks is the EXISTENCE of somebody
#: else's unpublished work, not its content. Small, and it is still the provisional layer's
#: whole purpose: an unreviewed machine draft must not become trusted structure.
#:
#: **Materialising is stronger than reading, so it takes the stronger predicate.** A reader
#: can be filtered afterwards; an edge written into the graph is a fact from then on, and the
#: two readers of it have no identity to filter by (`TicketCodeLinksRequest` carries no
#: `caller_user_id`).
#:
#: The prune half below carries the IDENTICAL predicate, as its own comment demands — and the
#: consequence is deliberate: edges already derived from provisional, draft or archived notes
#: are removed by the next reconciliation, and counted in its `removed`.
#:
#: `$uid` is empty on the sweep, which is fail-closed by construction: with no identity the
#: draft term admits published entries only, and a sweep that materialises public structure
#: should derive it from published entries only.
#:
#: (The cardinality question this comment used to raise — whether a COUNT over these edges
#: reaches a reader — was measured the same day and answered no: `_COUNT_MENTIONS_CYPHER`
#: feeds the reconciliation log, `get_ticket_code_links` returns lists rather than counts, the
#: UI has no consumer, and the MCP ticket tool counts tickets, journals and attachments. That
#: answer stands; it simply was not the whole question.)
_ADD_MENTIONS_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[:DISTILLED_FROM]->(t:Ticket) "
    f"WHERE {delivery_visibility_filter('k')} "
    "MATCH (k)-[:DOCUMENTS]->(n:Entity) "
    f"WHERE {_CODE_TARGET} "
    "MERGE (t)-[m:MENTIONS {source: $source, via: k.fqn}]->(n) "
    "ON CREATE SET m.created_at = $now "
    "SET m.updated_at = $now "
    "RETURN count(m) AS total, sum(CASE WHEN m.created_at = $now THEN 1 ELSE 0 END) AS added"
)

#: Delete every stored link the evidence no longer implies — a re-distilled note that
#: named different code, a deleted note, an entity that disappeared in re-analysis.
#: Without this half the reconcile would only ever grow, which is how a denormalised
#: copy stops being a copy.
_PRUNE_MENTIONS_CYPHER = (
    "MATCH (t:Ticket {project_id: $pid})-[m:MENTIONS {source: $source}]->(n) "
    # The SAME predicate the add half uses, target filter included. Getting this wrong is
    # not a cosmetic asymmetry: an edge the add half would no longer create but the prune
    # half still justifies survives forever, and the stored set stops equalling the
    # derived one — which is the entire argument for storing it. Observed live when the
    # non-code labels were added to `_CODE_TARGET`: the smell edges already written
    # reported `removed=0` because the prune did not know about the new filter.
    f"WHERE NOT ({_CODE_TARGET}) OR NOT EXISTS {{ "
    "  MATCH (k:KnowledgeEntry {fqn: m.via})-[:DISTILLED_FROM]->(t) "
    f"  WHERE {delivery_visibility_filter('k')} "
    "  MATCH (k)-[:DOCUMENTS]->(n) "
    "} "
    "DELETE m "
    "RETURN count(m) AS removed"
)

_COUNT_MENTIONS_CYPHER = (
    "MATCH (t:Ticket {project_id: $pid})-[m:MENTIONS]->() "
    "RETURN count(m) AS edges, count(DISTINCT t) AS tickets"
)

#: A note is the distillation of ONE ticket (AF-147).
#:
#: `upsert_by_title` matches on the title, so a note titled with another ticket's number
#: overwrote that ticket's note, and the orchestrator then hung a SECOND `DISTILLED_FROM`
#: edge on the survivor. Live: tickets 10599 and 10622 share one entry, one body and two
#: edges — and this sweep RE-ASSERTED that second edge on every pass, so the contradiction
#: was not a leftover, it was actively maintained.
#:
#: Which edge survives is decided by the note's own `ticket_id=` tag, the same structured
#: field `align_source_title` trusts over the prose in the title. When the tag names none
#: of the tickets the note points at, NOTHING is deleted: "I cannot tell which is right"
#: and "they are all wrong" are different answers, and only one of them is knowable here.
#: The returned rows name every edge dropped so the caller can say so out loud.
_FIND_SHARED_DISTILL_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[:DISTILLED_FROM]->(t:Ticket) "
    "WITH k, collect(t.external_id) AS tickets "
    "WHERE size(tickets) > 1 "
    "RETURN k.fqn AS fqn, k.tags AS tags, tickets AS tickets"
)

_DROP_DISTILL_EDGE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $kfqn, project_id: $pid})"
    "-[d:DISTILLED_FROM]->(:Ticket {project_id: $pid, external_id: $eid}) "
    "DELETE d "
    "RETURN count(d) AS removed"
)

#: Tell the truth about who wrote a distilled note (AF-68).
#:
#: The distill agent writes through the ordinary ``store_knowledge`` tool, which carries no
#: provenance argument, so graph-service defaulted every one of these entries to
#: ``session`` — "a person wrote this while working". ADR-056 predates the provenance field
#: and nobody came back to it. The entry stays in the TRUSTED layer (see the ADR for why the
#: expiring provisional layer is the wrong home for it), but it stops claiming a human.
#:
#: ``provenance_source`` is excluded from ``knowledge_content_hash`` by ADR-053, so this
#: write cannot change an entry's identity — the property it sets describes how the entry
#: came to be, not what it says.
_STAMP_PROVENANCE_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid})-[:DISTILLED_FROM]->(t:Ticket) "
    f"WHERE coalesce(k.{PROVENANCE_SOURCE}, '') <> $source "
    f"SET k.{PROVENANCE_SOURCE} = $source, "
    f"    k.{PROVENANCE_WORK_REF} = coalesce(t.url, t.fqn) "
    "RETURN count(k) AS stamped"
)


#: Ticket notes the `DISTILLED_FROM` edge never reached (KC-2.17), read for the stamp below.
#:
#: Measured 2026-10-07 on the dev stand: 96 entries titled `Ticket #<id>: …` with that id as their
#: one `ticket_id=` tag and a ticket of that id in their project carried no edge — so the stamp
#: above never named them ticket history, and knowledge review read them as claims about today's
#: code. Which entries is decided in Python (`ticket_id_from_tags`, `ticket_number_in_title`), the
#: same reading the distillation and the title alignment use; the tags are JSON text in the store.
_UNLINKED_TICKET_NOTES_CYPHER = (
    "MATCH (k:KnowledgeEntry {project_id: $pid}) "
    "WHERE k.title STARTS WITH 'Ticket #' "
    f"  AND coalesce(k.{PROVENANCE_SOURCE}, '') <> $source "
    "  AND NOT (k)-[:DISTILLED_FROM]->(:Ticket) "
    "RETURN k.fqn AS fqn, k.title AS title, k.tags AS tags"
)

#: Stamp them as the edge would have, but only where the ticket the note names exists in the
#: project — a note whose ticket is not there stays as it is.
_STAMP_UNLINKED_CYPHER = (
    "UNWIND $rows AS row "
    "MATCH (k:KnowledgeEntry {fqn: row.fqn}) "
    f"WHERE k.project_id = $pid AND coalesce(k.{PROVENANCE_SOURCE}, '') <> $source "
    "MATCH (t:Ticket {project_id: $pid, external_id: row.ticket}) "
    "WITH k, min(coalesce(t.url, t.fqn)) AS ref "
    f"SET k.{PROVENANCE_SOURCE} = $source, k.{PROVENANCE_WORK_REF} = ref "
    "RETURN count(k) AS stamped"
)


async def stamp_unlinked_ticket_notes(repo: Neo4jRepository, project_id: str) -> int:
    """Name as ticket history the ticket notes no `DISTILLED_FROM` edge reaches; returns how many.

    What it does not do: it claims an entry only when its title and its tags name ONE ticket, the
    same one, and that ticket exists in the project. An assembly carrying several `ticket_id=`
    tags, a title naming another number, a ticket that is gone — each stays unstamped, because
    "this is that ticket's note" is then a guess (measured on the stand: one such assembly). It
    creates no edge: the edge is the ticket sweep's to write, and a note without it still has no
    `:MENTIONS` links.
    """
    rows = await repo.query(_UNLINKED_TICKET_NOTES_CYPHER, pid=project_id, source=SOURCE_DISTILL)
    claimed = [
        {"fqn": str(row["fqn"]), "ticket": ticket}
        for row in rows
        if (ticket := own_ticket(str(row.get("title") or ""), row.get("tags")))
    ]
    if not claimed:
        return 0
    stamped = await repo.query(_STAMP_UNLINKED_CYPHER, pid=project_id, source=SOURCE_DISTILL, rows=claimed)
    return int(stamped[0].get("stamped") or 0) if stamped else 0


async def stamp_ticket_history(repo: Neo4jRepository, project_id: str) -> tuple[int, int]:
    """Restore ticket provenance and return the counts of linked and unlinked notes stamped."""
    rows = await repo.query(_STAMP_PROVENANCE_CYPHER, pid=project_id, source=SOURCE_DISTILL)
    linked = int(rows[0].get("stamped") or 0) if rows else 0
    unlinked = await stamp_unlinked_ticket_notes(repo, project_id)
    return linked, unlinked


async def prune_contradictory_distill_links(
    repo: Neo4jRepository, project_id: str,
) -> list[dict[str, str]]:
    """Leave each distilled note pointing at the ONE ticket it belongs to (AF-147).

    The note's own ``ticket_id=`` tag decides — the same structured field
    ``align_source_title`` trusts over the number written into the title, and for the
    same reason: both came from a model, but only one of them is a field the rest of
    the system indexes and filters on.

    When the tag names none of the tickets the note points at, NOTHING is deleted.
    "I cannot tell which of these is right" and "they are all wrong" are different
    answers, and only the first one is knowable from here; guessing would destroy the
    surviving half of a pair whose other half is already gone.

    Returns one row per dropped edge, so the caller can say what it did rather than
    quietly converging.
    """
    rows = await repo.query(_FIND_SHARED_DISTILL_CYPHER, pid=project_id)
    dropped: list[dict[str, str]] = []
    for row in rows:
        tickets = [str(t) for t in (row.get("tickets") or [])]
        # The entry's whole ticket-tag SET. Several edges are LEGITIMATE on an entry
        # assembled out of several ticket notes — `merge_knowledge` unions the
        # tags, so the assembly really is the distillation of all of them. Reading one
        # "owner" off the first tag would have deleted 61 true edges off the live entry
        # that carries 62 of them.
        owners = set(ticket_ids_from_tags(_tags_of(row.get("tags"))))
        recognised = [t for t in tickets if t in owners]
        contradictory = [t for t in tickets if t not in owners]
        # An edge is dropped only when the tags positively identify at least one OTHER
        # edge as legitimate. Tags naming none of these tickets is "I cannot tell which
        # is right", not "they are all wrong" — and on that reading the rule would have
        # deleted BOTH edges of the very pair it exists to repair.
        if not recognised or not contradictory:
            if not recognised:
                logger.warning(
                    "Ticket distill link: %s points at %d tickets (%s) and its tags name "
                    "none of them — leaving every edge in place, a human has to say which "
                    "is right", row.get("fqn"), len(tickets), ", ".join(tickets),
                )
            continue
        kept = ", ".join(sorted(recognised))
        for external_id in contradictory:
            await repo.query(
                _DROP_DISTILL_EDGE_CYPHER,
                pid=project_id, kfqn=str(row.get("fqn") or ""), eid=external_id,
            )
            dropped.append({
                "knowledge_fqn": str(row.get("fqn") or ""),
                "dropped_ticket": external_id,
                "kept_ticket": kept,
            })
    if dropped:
        logger.info(
            "Ticket distill links: dropped %d contradictory DISTILLED_FROM edge(s) in %s",
            len(dropped), project_id,
        )
    return dropped


def own_ticket(title: str, raw_tags: object) -> str:
    """The one ticket a note's title and its one ``ticket_id=`` tag both name, or "".

    The rule that a note no `DISTILLED_FROM` edge reaches is that ticket's history — read here for
    the stamp and by the delivery that names the ticket (`claim_delivery.ticket_history`), so the
    two cannot name different tickets. An assembly (several tags) and a title naming another number
    have no answer.
    """
    ticket = ticket_id_from_tags(_tags_of(raw_tags))
    return ticket if ticket and ticket == ticket_number_in_title(title) else ""


def _tags_of(raw: object) -> list[str]:
    """The entry's tags as a list, from the JSON string Neo4j stores."""
    if isinstance(raw, list):
        return [str(t) for t in raw]
    try:
        parsed = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return [str(t) for t in parsed] if isinstance(parsed, list) else []


async def reconcile_ticket_mentions(
    repo: Neo4jRepository, project_id: str,
) -> dict[str, Any]:
    """Make the stored ``:MENTIONS`` set equal the set its evidence implies.

    Idempotent and convergent by construction: the first statement adds what is missing,
    the second removes what no longer follows, and a second call therefore reports
    ``added=0, removed=0``. That property is the whole argument for storing a derived
    relation at all, so it is asserted by a test rather than assumed.

    Also stamps the truthful provenance of the distilled notes themselves (AF-68) — the
    same owner, in the same pass, because both facts follow from the same edge and a
    second writer for the second fact is a second thing to forget.
    """
    now = datetime.now(UTC).isoformat()

    # FIRST, because every `:MENTIONS` edge below is derived from a `DISTILLED_FROM`
    # edge: reconciling on a base where one note claims two tickets projects that
    # contradiction onto the code links as well. This sweep used to RE-ASSERT the bad
    # edge on every pass, so the contradiction was maintained rather than left behind.
    unstuck = await prune_contradictory_distill_links(repo, project_id)

    add_rows = await repo.query(
        _ADD_MENTIONS_CYPHER, pid=project_id, source=SOURCE_DISTILLED, now=now,
        # No identity on a sweep, and that is the correct value rather than a missing one:
        # an empty `$uid` makes the draft term admit published entries only (fail-closed),
        # which is exactly what a pass materialising public structure should derive from.
        uid="",
    )
    added = int(add_rows[0].get("added") or 0) if add_rows else 0

    prune_rows = await repo.query(
        _PRUNE_MENTIONS_CYPHER, pid=project_id, source=SOURCE_DISTILLED,
        # Same value as the add half, or the two would justify different sets and the stored
        # edges would stop equalling the derived ones — the asymmetry this file already
        # records an incident for.
        uid="",
    )
    removed = int(prune_rows[0].get("removed") or 0) if prune_rows else 0

    stamped, unlinked = await stamp_ticket_history(repo, project_id)

    count_rows = await repo.query(_COUNT_MENTIONS_CYPHER, pid=project_id)
    edges = int(count_rows[0].get("edges") or 0) if count_rows else 0
    tickets = int(count_rows[0].get("tickets") or 0) if count_rows else 0

    logger.info(
        "Ticket mentions reconciled for %s: +%d / -%d → %d edge(s) over %d ticket(s); "
        "%d note(s) restamped as %s (%d of them reached by no edge)",
        project_id, added, removed, edges, tickets, stamped + unlinked, SOURCE_DISTILL, unlinked,
    )
    return {
        "project_id": project_id,
        "added": added,
        "removed": removed,
        "edges": edges,
        "tickets_with_links": tickets,
        "provenance_stamped": stamped + unlinked,
        # AF-147: reported, not silent. A note that stopped being two tickets' note is
        # a ticket whose knowledge is GONE, and somebody has to be able to see that.
        "distill_links_unstuck": unstuck,
    }


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

#: Ticket → code. ``via`` travels with every row so a reader can show WHY the link exists
#: and follow it back to the note that justified it.
_LINKS_FOR_TICKETS_CYPHER = (
    "MATCH (t:Ticket {project_id: $pid})-[m:MENTIONS]->(n) "
    "WHERE t.external_id IN $external_ids "
    "RETURN t.external_id AS external_id, n.fqn AS fqn, n.name AS name, "
    # `:File` nodes store the path under `path`; code entities under `file_path`. Reading
    # only one of them is how the whole per-file enrichment came back empty on the first
    # live run — five resolved files, none of them enriched, and the conventions and risks
    # sections silently said nothing. `enforcement._RESOLVE_TARGET_CYPHER` had the same
    # coalesce for the same reason.
    "       labels(n) AS labels, coalesce(n.file_path, n.path) AS file_path, "
    "       m.source AS source, m.via AS via "
    "ORDER BY external_id, fqn"
)

#: Code → tickets. The direction that used to require a backwards scan of every
#: ``DOCUMENTS`` edge in the project.
_TICKETS_FOR_ENTITIES_CYPHER = (
    # `:Entity` on the mentioned end lets the planner seek it by fqn; unlabelled, it read every
    # ticket and filtered what they mention (tests/integration/test_no_lookup_by_fqn_scans_the_graph_neo4j.py).
    "MATCH (t:Ticket {project_id: $pid})-[m:MENTIONS]->(n:Entity) "
    "WHERE n.fqn IN $fqns "
    "RETURN DISTINCT t.external_id AS external_id, t.subject AS subject, "
    "       t.status AS status, t.url AS url, t.tracker AS tracker, "
    "       n.fqn AS fqn, m.source AS source, m.via AS via "
    "ORDER BY external_id"
)


def _entity_kind(labels: object) -> str:
    """The most specific label of an entity, for display.

    The markers (`graph_labels.MARKER_LABELS`) say nothing; the interesting label is whatever sits
    next to them. Returns ``"Entity"`` only when there genuinely is nothing else.
    """
    return specific_label(labels if isinstance(labels, list) else []) or "Entity"


async def get_ticket_code_links(
    repo: Neo4jRepository,
    project_id: str,
    *,
    external_ids: list[str] | None = None,
    entity_fqns: list[str] | None = None,
) -> dict[str, Any]:
    """The ``:MENTIONS`` links of some tickets, of some entities, or of both.

    One RPC for both directions on purpose. They are the same relation asked from two
    ends, and a second RPC would leave a reader holding two registries that can disagree —
    the mistake AF-5 recorded when it extended ``GetToolUsage`` instead of adding a
    sibling.

    Never partially answers: asking for tickets and entities at once returns both sets,
    and asking for neither returns two empty ones rather than the whole project.
    """
    ids = [str(value) for value in (external_ids or []) if str(value).strip()]
    fqns = [str(value) for value in (entity_fqns or []) if str(value).strip()]

    code: list[dict[str, Any]] = []
    if ids:
        rows = await repo.query(
            _LINKS_FOR_TICKETS_CYPHER, pid=project_id, external_ids=ids,
        )
        code = [
            {
                "external_id": str(row.get("external_id") or ""),
                "fqn": str(row.get("fqn") or ""),
                "name": str(row.get("name") or ""),
                "kind": _entity_kind(row.get("labels")),
                "file_path": str(row.get("file_path") or ""),
                "source": str(row.get("source") or ""),
                "via": str(row.get("via") or ""),
            }
            for row in rows
        ]

    tickets: list[dict[str, Any]] = []
    if fqns:
        rows = await repo.query(
            _TICKETS_FOR_ENTITIES_CYPHER, pid=project_id, fqns=fqns,
        )
        tickets = [
            {
                "external_id": str(row.get("external_id") or ""),
                "subject": str(row.get("subject") or ""),
                "status": str(row.get("status") or ""),
                "url": str(row.get("url") or ""),
                "tracker": str(row.get("tracker") or ""),
                "fqn": str(row.get("fqn") or ""),
                "source": str(row.get("source") or ""),
                "via": str(row.get("via") or ""),
            }
            for row in rows
        ]

    return {"code": code, "tickets": tickets}


# ---------------------------------------------------------------------------
# Diagnosis of emptiness
# ---------------------------------------------------------------------------

#: Everything needed to explain one ticket's emptiness, in one round-trip: does a note
#: exist, what did it name, and how many links survived.
_TICKET_EVIDENCE_CYPHER = (
    "MATCH (t:Ticket {project_id: $pid}) "
    "WHERE t.external_id IN $external_ids "
    "OPTIONAL MATCH (k:KnowledgeEntry)-[:DISTILLED_FROM]->(t) "
    "  WHERE k.deleted_at IS NULL "
    "OPTIONAL MATCH (t)-[m:MENTIONS]->() "
    "RETURN t.external_id AS external_id, "
    "       collect(DISTINCT k.affected_patterns) AS patterns, "
    "       count(DISTINCT k) AS notes, "
    "       count(DISTINCT m) AS links"
)


def _classify(notes: int, patterns: list[str], links: int, counts: dict[str, int]) -> str:
    """Which of the four causes explains an empty ticket.

    Order matters and is not arbitrary: each step rules out the cheaper explanation
    before reaching for the next, so the reason a reader gets is the FIRST thing that
    would have to be fixed, not the last thing that went wrong.
    """
    if links > 0:
        return REASON_LINKED
    if notes == 0:
        return REASON_NOT_DISTILLED
    if not patterns:
        return REASON_NO_PATTERNS
    # A pattern that matched entities but produced no link was dropped by the precision
    # guard; one that matched nothing never had a chance. Both leave the ticket empty and
    # they are fixed differently, so they are never collapsed into "no links".
    if any(counts.get(pattern, 0) > 0 for pattern in patterns):
        return REASON_TOPIC_WORD
    # Absent from ``counts`` means NOT COUNTED, never zero — see REASON_UNKNOWN.
    if any(pattern not in counts for pattern in patterns):
        return REASON_UNKNOWN
    return REASON_NO_MATCH


async def diagnose_tickets(
    repo: Neo4jRepository,
    project_id: str,
    external_ids: list[str],
    *,
    count_matches: Any,  # noqa: ANN401 — injected counter, see below
) -> dict[str, dict[str, Any]]:
    """Why each of these tickets has the links it has — or has none.

    ``count_matches`` is the pattern counter from :mod:`graph_service.domain.knowledge`,
    passed in rather than imported so that this module cannot drift from the guard that
    actually decides which patterns become links: the diagnosis and the decision run the
    same code or they are not a diagnosis.

    Only tickets that ended up with no links pay for the pattern count — it is a regex
    scan over the project's entities, and the answer for a ticket that HAS links is
    already known.
    """
    ids = [str(value) for value in external_ids if str(value).strip()]
    if not ids:
        return {}

    rows = await repo.query(
        _TICKET_EVIDENCE_CYPHER, pid=project_id, external_ids=ids,
    )

    raw: dict[str, tuple[int, list[str], int]] = {}
    empty_patterns: list[str] = []
    for row in rows:
        external_id = str(row.get("external_id") or "")
        notes = int(row.get("notes") or 0)
        links = int(row.get("links") or 0)
        patterns = _merge_patterns(row.get("patterns"))
        raw[external_id] = (notes, patterns, links)
        if links == 0 and patterns:
            empty_patterns.extend(patterns)

    counts: dict[str, int] = {}
    if empty_patterns:
        # Deduplicated: the same subsystem word appears across many tickets and one count
        # answers for all of them.
        counts = await count_matches(repo, project_id, sorted(set(empty_patterns)))

    return {
        external_id: {
            "reason": _classify(notes, patterns, links, counts),
            "links": links,
            "patterns": patterns,
            "pattern_matches": {
                pattern: counts[pattern] for pattern in patterns if pattern in counts
            },
        }
        for external_id, (notes, patterns, links) in raw.items()
    }


def _merge_patterns(raw: object) -> list[str]:
    """Every ``affected_patterns`` value collected for one ticket, flattened.

    The property is a JSON string on the node and a ticket may have more than one note
    (older distillations left duplicates behind), so this tolerates a list of strings, a
    list of lists, and anything malformed — a broken value must not sink the diagnosis of
    the ticket next to it.
    """
    import json  # noqa: PLC0415 — local: only this fallback path needs it

    out: list[str] = []
    items = raw if isinstance(raw, list) else [raw]
    for item in items:
        if item is None:
            continue
        if isinstance(item, list):
            out.extend(str(value) for value in item if str(value).strip())
            continue
        if not isinstance(item, str):
            # A non-string scalar inside a LIST used to be dropped, while the same value
            # arriving inside a JSON string was kept as its text — one value, two spellings,
            # two answers, under an annotation promising `list[str]`. It keeps the tolerance
            # this function documents (a malformed member must not sink the ticket beside it)
            # and stops that tolerance depending on how the property happened to be stored.
            text = str(item).strip()
            if text:
                out.append(text)
            continue
        if not item.strip():
            continue
        try:
            decoded = json.loads(item)
        except (TypeError, ValueError):
            out.append(item)
            continue
        if isinstance(decoded, list):
            out.extend(str(value) for value in decoded if str(value).strip())
        elif str(decoded).strip():
            out.append(str(decoded))
    # Stable and deduplicated so two reads of the same ticket give the same answer.
    return sorted(set(out))
