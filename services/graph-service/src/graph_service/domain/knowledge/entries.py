"""Knowledge entry CRUD and entity linking.

Stores decisions, diagrams, notes, changelogs in Neo4j
with DOCUMENTS edges to affected entities.

Soft-delete: deleted entries keep deleted_at timestamp,
are excluded from hooks/context delivery but visible in UI.

Body validation (ADR-054): every writer that can put a diagram into a body runs
it past a ``DiagramValidator`` first — the rule "a stored body renders" is a
property of the knowledge domain, so it is enforced here, at the storage
boundary, where no writer can go around it. ``import_knowledge`` is the one
deliberate exception: it copies bodies from another project verbatim, and
rewriting them would break the content-hash identity that dedup relies on.
The invariant is pinned by test_diagram_validation_invariant.py.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ai_council_shared.knowledge_source_key import (
    align_source_title,
    source_key,
)
from ai_council_shared.pattern_inference import infer_patterns_from_text
from ai_council_shared.subject_terms import (
    SubjectTerm,
    subject_terms_ranked,
    title_carries_subject,
)

from graph_service.diagram_validation import (
    STATE_VALID,
    DiagramValidator,
    NullDiagramValidator,
    ValidationOutcome,
)
from graph_service.domain import visibility
from graph_service.domain.anchor_whereabouts import with_whereabouts
from graph_service.domain.anchors import (
    AnchorResult,
    BranchAnchor,
    MoveResult,
)
from graph_service.domain.decision_options import (
    DecisionRationale,
    read_rationale,
    write_rationale,
)
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.hash_guard import HashGuard, content_hash_guard
from graph_service.domain.held import TRUSTED, EntryLayer, line_established, settled_hold, tied_to_code
from graph_service.domain.knowledge.write_scope import SeenFrom, unseen_report
from graph_service.domain.pattern_bindings import (
    PATTERN_BINDINGS,
    LinkOutcome,
    PatternBinding,
    parse_bindings,
)
from graph_service.domain.provenance import (
    NO_CITATION,
    Citation,
)
from graph_service.domain.provisional import (
    review_replaces_the_draft,
)
from graph_service.rows import integer, text

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.anchoring import (
    _anchor_an_orphaned_draft,
    _anchor_failures,
    _anchor_new_entry,
    _place_revived_entry,
    settle_placement,
)
from graph_service.domain.knowledge.defect_tags import StoredEntry, defect_tags_refusal
from graph_service.domain.knowledge.delivery_report import (
    _correction_placement_result,
    _delivery_crossing_result,
    _delivery_reach,
    _drop_unrescuable_guesses,
)
from graph_service.domain.knowledge.edit_refusals import (
    PriorRead,
    moved_since_the_caller_read,
    nothing_written,
    stored_entry_refusal,
)
from graph_service.domain.knowledge.linking import (
    _link_and_record,
)
from graph_service.domain.knowledge.node_props import (
    BODY_SET,
    _build_knowledge_props,
    body_params,
)
from graph_service.domain.knowledge.prior_state import WRITTEN_OVER, prior_state
from graph_service.domain.knowledge.promotion import (
    _find_provisional_by_work_ref,
    _promote_if_provisional,
)
from graph_service.domain.knowledge.provenance_links import (
    link_touched_files,
    record_knowledge_provenance,
)
from graph_service.domain.knowledge.queries import (
    COUNT_DOCUMENTS_EDGES_CYPHER,
    ENTRY_HEAD_CYPHER,
    ENTRY_HEAD_PARAMS,
)
from graph_service.domain.knowledge.rows import (
    TitleRoad,
    _knowledge_fqn,
    _knowledge_hash_from_row,
    _parse_tags,
    _requirement_number_refusal,
    _TitleLookup,
    tags_json,
)
from graph_service.domain.knowledge.title_road import found_by_title
from graph_service.extension import build_tags_refusal

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


async def _clear_deleted_at(repo: Neo4jRepository, fqn: str) -> None:
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) "
        "WHERE k.deleted_at IS NOT NULL REMOVE k.deleted_at",
        fqn=fqn,
    )


@dataclass(frozen=True)
class _NewEntry:
    """What one `create_knowledge` call asks to write, its ticket title already repaired."""

    entry_type: str
    title: str
    content: str
    fmt: str
    tags: list[str] | None
    affected_patterns: list[str] | None
    author_ids: list[str] | None
    is_draft: bool
    draft_owner_id: str
    validator: DiagramValidator | None
    anchors: list[BranchAnchor] | None
    layer: EntryLayer
    provenance_source: str
    citation: Citation
    work_ref: str
    applies_when: str
    rationale: DecisionRationale | None

    @property
    def provisional(self) -> bool:
        """Whether a machine wrote this entry and nobody checked it (AM-6.1)."""
        return self.layer.provisional

    @property
    def writer_uid(self) -> str:
        """Whose drafts this call reads and writes: the draft's owner, else its first author."""
        return self.draft_owner_id or (self.author_ids[0] if self.author_ids else "")


@dataclass(frozen=True)
class _Prepared:
    """A new entry before it is stored: its address, its node, and what validation made of it."""

    fqn: str
    props: dict[str, Any]
    outcome: ValidationOutcome
    affected_patterns: list[str]
    inferred_patterns: bool


@dataclass(frozen=True)
class _Created:
    """What writing a new entry left behind, for the answer to its caller."""

    ask: _NewEntry
    prepared: _Prepared
    link: LinkOutcome
    dropped_guesses: list[PatternBinding]
    affected_patterns: list[str]
    anchoring: AnchorResult
    write_fixes: list[dict[str, str]]


# Why an update may not be written: the writer's line, the stored entry, or the defect check (ADR-234).
def _edit_refusal(
    basis: line_edits.EditBasis, fqn: str, guard: HashGuard, tags_after: list[str], title: str | None,
) -> dict[str, Any] | None:
    existing = basis.stored
    stored = StoredEntry(text(existing, "title"), tuple(_parse_tags(existing.get("tags"))))
    defect = defect_tags_refusal(tags_after, fqn=fqn, title=title, stored=stored)
    defect = defect or build_tags_refusal(tags_after, fqn=fqn, title=title, stored=stored)
    return basis.refusal or stored_entry_refusal(existing, fqn, guard) or defect


async def create_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    entry_type: str,
    title: str,
    content: str,
    fmt: str = "markdown",
    tags: list[str] | None = None,
    affected_patterns: list[str] | None = None,
    author_ids: list[str] | None = None,
    is_draft: bool = False,
    draft_owner_id: str = "",
    upsert_by_title: bool | SeenFrom | TitleRoad = False,
    validator: DiagramValidator | None = None,
    anchors: list[BranchAnchor] | None = None,
    layer: EntryLayer = TRUSTED,
    provenance_source: str = "session",
    citation: Citation = NO_CITATION,
    work_ref: str = "",
    applies_when: str = "",
    rationale: DecisionRationale | None = None,
) -> dict[str, Any]:
    """Create a knowledge entry and link to affected entities.

    ``anchors`` binds the entry to the (repository, branch) pairs it belongs to
    (ADR-061 §1). Left ``None`` it falls back to the project's default branches —
    exactly where an entry is visible today, so a caller that knows nothing about
    branches keeps behaving as it always has. The branch-aware callers arrive with
    the MCP contract (B2.4).

    An entry that ends up with no anchor at all is not lost: the branch sweep's
    migration pass binds anything unanchored on its next run. That convergence is
    deliberate — a project whose branches have never been swept can still be
    written to, and the entry joins the dimension as soon as the graph learns what
    the default branch is.

    Identity is a fresh UUID, so two entries never collide on their FQN —
    even when their titles slugify identically (the historical data-loss
    bug). ``upsert_by_title`` selects the channel semantics:

    * ``False`` (UI "Create"): always create a brand-new node.
    * ``True`` (MCP ``store_knowledge``): if a live or soft-deleted entry
      with the same (title, type) already exists, update/restore it in
      place instead of creating a duplicate. This preserves the documented
      idempotency contract without depending on the FQN scheme.
    * ``SeenFrom(line)``: the same, among the entries a reader on the writer's line sees
      (BR-1.3). A same-titled entry outside it is left as it is, and the answer names it.

    Raises ``InvalidDiagramError`` when the body is a diagram that will not parse.
    """
    uid = draft_owner_id or (author_ids[0] if author_ids else "")

    # AF-147. A title that names a ticket is that ticket's upsert key, and the rule
    # "use your own number" lived only in the distillation prompt. When the structured
    # tag and the prose disagree the tag decides, and the writer is told — the same
    # channel the diagram validator reports its repairs through (ADR-054).
    title, title_fix = align_source_title(title, tags or [])
    write_fixes: list[dict[str, str]] = (
        [{"rule": "source_title", "message": title_fix}] if title_fix else []
    )
    incoming_source = source_key(tags or [], work_ref)
    ask = _NewEntry(
        entry_type, title, content, fmt, tags, affected_patterns, author_ids, is_draft,
        draft_owner_id, validator, anchors, layer, provenance_source, citation, work_ref,
        applies_when, rationale,
    )

    # In draft mode we never upsert: a draft must never silently mutate a
    # shared/published (or another user's) entry. Always create a fresh draft
    # node instead, preserving draft isolation.
    #
    # The body is NOT validated before this branch: the upsert path lands in
    # update_knowledge, which validates on its own. Validating here as well would
    # cost a second round-trip and hand the caller two copies of every fix.
    found = await found_by_title(repo, project_id, ask, upsert_by_title)
    # ADR-234: judged by the tags the entry will carry, before a write over a found entry revives or promotes it.
    refusal = defect_tags_refusal(tags, fqn=found.fqn, title=title, stored=found.stored(title))
    # The build's own check (ADR-230, `GraphExtension`), asked when the defect check passed, with the same arguments.
    refusal = refusal or build_tags_refusal(tags, fqn=found.fqn, title=title, stored=found.stored(title))
    if refusal is not None:
        return refusal
    if found.fqn:
        return await _write_over_found(repo, project_id, found, ask, write_fixes)

    # AM-11.3: one unit of work gets at most one draft. `provisional` deliberately bypasses
    # `upsert_by_title` (a machine draft must never overwrite a trusted entry), which removes
    # the usual dedup — so the work reference is the slot, mirroring the two-key pattern the
    # import and seed paths already use (`hash_backfill`: slot + body hash).
    if layer.provisional and work_ref:
        captured = await _capture_slot_taken(repo, project_id, ask)
        if captured is not None:
            return captured

    refusal = await _requirement_number_refusal(
        repo, project_id, fqn="", title=title, tags=tags or [], caller_user_id=uid,
    )
    if refusal is not None:
        return refusal

    outcome, inferred_anchors, inferred_patterns = await _checked_new_entry(ask)
    fqn = _knowledge_fqn(project_id, entry_type)
    now = datetime.now(UTC).isoformat()
    props = _build_knowledge_props(
        entry_type, title, outcome.content, outcome.fmt, tags, inferred_anchors, project_id, now,
        author_ids=author_ids,
        is_draft=is_draft,
        draft_owner_id=draft_owner_id,
        validation_state=outcome.state,
        provenance_source=provenance_source,
        cited_files=citation.paths,
        work_ref=work_ref,
        applies_when=applies_when,
    )
    # AM-6.1 / HK-D25: a write into a layer outside trusted knowledge (a machine draft; an entry whose line is not
    # established) is stamped HERE rather than by the caller, so a writer cannot forget.
    props.update(layer.stamp(now))
    await repo.upsert_node("KnowledgeEntry", fqn, props)
    logger.info("Created knowledge entry: %s (fqn=%s, draft=%s)", title, fqn, is_draft)
    prepared = _Prepared(fqn, props, outcome, inferred_anchors, inferred_patterns)

    link, dropped_guesses, linked_patterns = await _link_new_entry(repo, project_id, prepared, ask)
    anchoring = await _anchor_new_entry(repo, project_id, prepared.fqn, anchors)

    # AM-9.3: the rationale is edges, not node properties, so it is written after the node
    # exists. Both write paths must do this — create AND upsert — because a field wired into
    # only one of them looks handled and is not (the lesson from AM-11's four-hop drop).
    if rationale is not None:
        await write_rationale(repo, prepared.fqn, project_id, rationale)

    created = _Created(ask, prepared, link, dropped_guesses, linked_patterns, anchoring, write_fixes)
    result = await _created_answer(repo, project_id, created)
    result.update(await _created_extras(repo, created, found, incoming_source))
    bound = tied_to_code(link.linked, citation)
    result.update(await settled_hold(repo, prepared.fqn, layer, prepared.props, bound=bound))
    return result


async def _write_over_found(
    repo: Neo4jRepository, project_id: str, found: _TitleLookup, ask: _NewEntry,
    write_fixes: list[dict[str, str]],
) -> dict[str, Any]:
    """Write the call over the same-titled entry it found, reviving and promoting it as needed.

    What the entry held is read before anything touches it, for the audit row (`WRITTEN_OVER`, BR-1.6).
    """
    existing_fqn = found.fqn
    before = await prior_state(repo, project_id, existing_fqn, ask.writer_uid, line=found.writer)
    stale = moved_since_the_caller_read(before, existing_fqn, found.expected)
    if stale is not None:  # judged before the promotion below, which writes (defect ae957b1f)
        return stale
    releasing = bool(found.held) and line_established(ask.layer, ask.anchors)
    placement = await _place_over_found(repo, project_id, found, ask, releasing=releasing)
    # AM-6.2: writing over a provisional entry promotes it. Done BEFORE the body is
    # overwritten so the draft's own hash is what gets recorded as the origin.
    promoted = await _promote_if_provisional(
        repo, existing_fqn,
        head_takes_it=await line_edits.head_takes_the_write(repo, project_id, existing_fqn, found.writer),
    )
    result = await _upsert_and_cite(repo, project_id, found, ask, placement)
    await settle_placement(repo, result, placement, releasing=releasing, held_reason=found.held)
    if promoted:
        # Reported, not silent: the writer needs to know their entry left the provisional layer.
        result["promoted_from_provisional"] = True
    if write_fixes:
        result["fixes"] = [*write_fixes, *(result.get("fixes") or [])]
    if "error" not in result:
        result[WRITTEN_OVER] = before
    return result


async def _upsert_and_cite(
    repo: Neo4jRepository, project_id: str, found: _TitleLookup, ask: _NewEntry,
    placement: MoveResult | None,
) -> dict[str, Any]:
    """Write the body over the found entry, then the files the caller cited, if it cited any."""
    result = await _upsert_existing_entry(
        repo, project_id, found.fqn,
        # A request the placement honoured was not ignored; one it could not honour
        # (no placement happened) is reported by the ordinary "not changed" path.
        requested_anchors=ask.anchors if placement is None else None,
        entry_type=ask.entry_type,
        title=ask.title,
        content=ask.content,
        fmt=ask.fmt,
        tags=ask.tags,
        affected_patterns=ask.affected_patterns,
        author_ids=ask.author_ids,
        found=found,
        validator=ask.validator,
        applies_when=ask.applies_when,
        rationale=ask.rationale,
    )
    if ask.citation:
        # The update contract carries no provenance on purpose — ADR-053 keeps it out
        # of the content hash — so the citation cannot ride along with the body and
        # has to be written by the call built for exactly that. Without this the
        # files vanish here and nothing reports it: the `knowledge-provenance` hook
        # covers the SILENT case and stands down when the caller cited files itself.
        #
        # `only_if_absent=False`: this write replaces the body, so the citation
        # belongs to the body that is now stored, not to the one it replaced — the
        # revision of the writer's line when the write landed as one (BR-4.3c-2b-3).
        provenance = await record_knowledge_provenance(
            repo, project_id, str(result.get("revision") or found.fqn),
            citation=ask.citation,
            source=ask.provenance_source,
        )
        result["provenance"] = provenance
    return result


async def _place_over_found(
    repo: Neo4jRepository, project_id: str, found: _TitleLookup, ask: _NewEntry, *, releasing: bool,
) -> MoveResult | None:
    """Place the found entry afresh when this write is an act of placement; ``None`` when it is an edit.

    Two writes are: one reviving a deleted entry (ADR-116), and one from an established line over a held entry
    (HK-D25) — neither entry has readers whose view the move would change. Done BEFORE the body is written, so the
    answer reads the branches it now lives on and the writer's line sees what it writes.
    """
    if found.was_deleted:
        await _clear_deleted_at(repo, found.fqn)
    if not (found.was_deleted or releasing):
        return None
    return await _place_revived_entry(repo, project_id, found.fqn, ask.anchors)


async def _capture_slot_taken(
    repo: Neo4jRepository, project_id: str, ask: _NewEntry,
) -> dict[str, Any] | None:
    """The answer for a unit of work that already has its draft, or None when the slot is free."""
    already = await _find_provisional_by_work_ref(repo, project_id, ask.work_ref)
    if not already:
        return None
    # The slot is taken — but a taken slot holding an ANCHORLESS entry is not a
    # finished job, and re-running the seed is the natural moment to notice.
    #
    # The historical seed wrote `changed_files=[]` for every unit, on the belief that
    # the working stand was gone. It is not: 41 forge clones carry full history, and
    # `git show --first-parent` answers on them (measured 2026-08-23 — one real merge
    # in this project's own clone yields 17 files, and 0 without the flag). Sessions
    # 0d and f2 measured the backlog it produced: **380 of the 500 anchorless entries
    # on this install are recoverable from exactly this key**.
    #
    # So a re-seed now repairs instead of skipping — and only ever repairs: the body,
    # the title and any anchors an author has since written are untouched. Filling in
    # from nothing can add delivery, never remove it, which is what makes this safe to
    # do without asking whether a human has edited the entry in between.
    repaired = await _anchor_an_orphaned_draft(
        repo, project_id, already, ask.affected_patterns,
    )
    if repaired:
        logger.info(
            "Anchored an existing draft for %s (%s): %d links",
            ask.work_ref, already, repaired,
        )
    else:
        logger.info(
            "Skipping capture: %s already has a draft (%s)", ask.work_ref, already,
        )
    return {
        "fqn": already,
        "work_ref": ask.work_ref,
        "already_captured": True,
        "anchored_now": repaired,
    }


async def _checked_new_entry(ask: _NewEntry) -> tuple[ValidationOutcome, list[str], bool]:
    """The new entry's validated body, its anchors (guessed when none were given), and whether they were."""
    outcome = await (ask.validator or NullDiagramValidator()).validate(ask.content, ask.fmt)

    # Guess anchors when the author gave none — for EVERY caller, not just the one that
    # thought to do it.
    #
    # This heuristic lived inside the MCP tool, so it ran for agents and for nobody else. A
    # person creating an entry through the UI leaves the anchor field alone (the form counts
    # itself valid on title and body), and receives an entry no hook will ever deliver, with
    # no inference and no warning anywhere in the chain. Found by session 0d.
    #
    # Doing it here rather than in a third surface is the point: a guess made by the operation
    # cannot be forgotten by a caller, and the next surface inherits it without knowing it
    # exists. `delivery_reach` below then reports `unanchored` only when even the guess found
    # nothing — which is the honest version of that verdict.
    inferred_patterns = False
    affected_patterns = ask.affected_patterns
    # `is None`, not falsiness. An EMPTY list is an answer — "bind this entry to nothing" —
    # and guessing over it hands the author anchors they explicitly declined, which every
    # surface downstream then reads as theirs. The same distinction `cited_files` makes, where
    # an empty list records "this entry cites nothing" rather than "nobody said yet".
    if affected_patterns is None:
        affected_patterns = infer_patterns_from_text(ask.title, outcome.content)
        inferred_patterns = bool(affected_patterns)
    return outcome, affected_patterns, inferred_patterns


async def _link_new_entry(
    repo: Neo4jRepository, project_id: str, prepared: _Prepared, ask: _NewEntry,
) -> tuple[LinkOutcome, list[PatternBinding], list[str]]:
    """Link a stored new entry to its code and files; the links, withdrawn guesses, kept anchors."""
    fqn = prepared.fqn
    affected_patterns = prepared.affected_patterns
    link = LinkOutcome(0)
    if affected_patterns:
        link = await _link_and_record(repo, project_id, fqn, affected_patterns)

    # A fresh entry whose author named files carries them in its props and never passes through
    # `record_knowledge_provenance`, so the edges have to be built here too. Both roads or
    # neither: an entry that reaches code only when the citation happened to arrive by the other
    # route is the same silent asymmetry that lost `cited_files` on upsert.
    if ask.citation:
        await link_touched_files(repo, project_id, fqn, ask.citation, source=ask.provenance_source)

    # A GUESS the write has just measured as unrescuable does not stay on the entry (AF-212).
    #
    # `infer_patterns_from_text` runs only when the author gave no anchors, so everything here
    # is the system's own output — and `_link_and_record` above judged it in the same call.
    # `topic_word` and `invalid_pattern` cannot become correct later: over-broad worsens as the
    # graph grows, and a pattern that does not compile never will. Keeping them costs the
    # author the one thing `MAX_INFERRED_PATTERNS` was capped to protect — a list short enough
    # to read and sort rather than delete wholesale.
    #
    # `no_match` is KEPT, and that is the substance rather than an omission: a guess naming a
    # class the agent has only just written matches nothing today and matches after the next
    # analysis. Dropping it would delete exactly the guesses most likely to be right about work
    # in progress.
    #
    # Never applied to the author's own patterns — those are intent, and intent is reported,
    # not edited. Said out loud in the response either way: a silent repair teaches nothing.
    dropped_guesses: list[PatternBinding] = []
    if prepared.inferred_patterns and link.bindings:
        link, dropped_guesses, affected_patterns = await _drop_unrescuable_guesses(
            repo, project_id, fqn, prepared.props, link,
        )
    return link, dropped_guesses, affected_patterns


async def _created_answer(
    repo: Neo4jRepository, project_id: str, created: _Created,
) -> dict[str, Any]:
    """What `create_knowledge` answers for an entry it wrote new."""
    ask, prepared, link, anchoring = created.ask, created.prepared, created.link, created.anchoring
    outcome = prepared.outcome
    return {
        # CONFIRMED anchors, and where they landed. The author's next read is
        # branch-scoped, so "which branches hold this entry" is not decoration:
        # it is the difference between finding it again and not.
        "anchor_count": anchoring.written,
        # NAMES, not `repo_id/branch` pairs — the other write path (the upsert below)
        # reads `b.name` from the graph and puts bare names into this same field, and one
        # response field carrying two shapes is what made the reader guess (AF-322).
        "anchored_branches": anchoring.written_branch_names,
        "anchor_failures": _anchor_failures(anchoring),
        "fqn": prepared.fqn,
        "type": ask.entry_type,
        "title": ask.title,
        "format": outcome.fmt,
        "tags": ask.tags or [],
        "author_ids": ask.author_ids or [],
        "linked_count": link.linked,
        # Legible where `linked_count` alone is ambiguous — see `_delivery_reach`.
        "delivery_reach": _delivery_reach(created.affected_patterns, link.linked),
        # Why the links could not be written, beside the count of those the entry kept — see
        # `LinkOutcome.error`. Empty when they were.
        "link_error": link.error,
        # Said out loud: an anchor the author did not write is one they should look at.
        "patterns_inferred": prepared.inferred_patterns,
        # And the guesses this call MADE and then withdrew, with the reason. A repair the
        # author cannot see is indistinguishable from an inference that never happened, and
        # the next reader "fixes" the absence by writing the same dead pattern by hand.
        "guesses_dropped": [b.as_dict() for b in created.dropped_guesses],
        **_findability(ask.title, outcome.content),
        # Why each anchor did or did not become an edge. The author can still fix a pattern
        # at this moment and never could before: `linked_count` answers "did ANY anchor
        # land", and 412 of this project's 919 entries with patterns had a dead one while
        # answering yes.
        PATTERN_BINDINGS: await with_whereabouts(repo, project_id, link.bindings),
        # And what each LIVE anchor actually caught — up to three of them, by name.
        # `pattern_bindings` says a pattern bound N entities; it cannot say WHICH, and
        # which is the whole question. Measured on the live graph 2026-09-09: no fan
        # threshold and no directory-spread statistic separates a legitimately wide
        # pattern from an under-specified one (".*compose\\.yml.*" spreads over 17
        # directories and is right; ".*i\\.e.*" caught 40 entities of prose and is
        # garbage). The difference is the author's intent, so the author is shown the
        # entities and nobody else is asked to judge.
        #
        # A LITERAL key, deliberately: the gateway sweep that catches a `response_model`
        # dropping a field reads literal string keys, and `PATTERN_BINDINGS` above is a
        # module constant it cannot see — so that neighbour survives this hop only
        # because no model filters it (`knowledge/note/acde2ebcfedc4baba4b71b4fb14af2d8`).
        # This key does not inherit that blind spot.
        "bound_examples": dict(link.bound_examples),
        # The body as STORED — the caller re-indexes this into Qdrant, and after an
        # auto-repair the request body is no longer what the graph holds.
        "content": outcome.content,
        # The hash the node was written with — what the caller's next guarded write sends.
        "content_hash": prepared.props["content_hash"],
        "validation_state": outcome.state,
        "fixes": [*created.write_fixes, *outcome.fixes],
    }


def _findability(title: str, content: str) -> dict[str, Any]:
    """The words a searcher would type to find this entry, and whether its title carries them."""
    # The words an agent would type to find this entry again, and whether the title has
    # any of them. Produced HERE, at the write, for the reason the neighbouring keys give:
    # this is the only place that knows what was finally stored, and a caller recomputing
    # it from the request would drift the moment a body is auto-repaired.
    #
    # Measured on this project: a title carries one of its body's commonest identifiers
    # about 15% of the time, and `instability`/`abstractness` appear in zero of 1046
    # titles after a day of work on them. That is why an entry can exist and be unfindable
    # by anyone who does not already know its name.
    # Each term with the two facts that PLACE it — not that rank how much to believe it.
    #
    # On an instance a term used once is as likely to be right as one used seven times
    # (shuffle control ~0 for both), and it is in fact MORE distinctive: median corpus
    # frequency 10 against 21, distinctive 71.3 % against 59.8 %. What `count` and
    # `tie_width` say is how PRONOUNCED the entry's subject is, not how much to trust the
    # word.
    #
    # This comment previously said the opposite — "how much to trust", "measured
    # reliability" — carrying over a proposal that its own author retracted within the hour.
    # It survived the retraction because a comment is not executed and nothing pointed at
    # it. The separation figures it quoted are real and are about the SEPARATION of a
    # measure, which is not the accuracy of one term; reading one as the other is the
    # substitution this line was making.
    # Derived from the dataclass, not listed. A hand-written key list is exactly the
    # registry whose completeness correctness depends on: a FIFTH field on
    # `SubjectTerm` would be dropped here in silence, and the renderer downstream
    # would read `t.get("<new>")` as `None` and draw a plausible default. Nothing
    # would fail. Measured 2026-09-11 by session `ai-council-2d`: all four fields do
    # cross today, so this closes the possibility rather than a live loss.
    #
    # Cheap only because `SubjectTerm` is a dataclass — `fields()` does not read a
    # NamedTuple the same way, which is a second dividend of that change.
    #
    # The literal keys are gone DELIBERATELY, and that has a named cost: a static
    # field-loss sweep reads literal dict keys, so on the day a `response_model` is
    # added to the knowledge routes it will say nothing about these four
    # (`knowledge/note/acde2ebcfedc4baba4b71b4fb14af2d8` documents that sweep and its
    # blind spot for non-literal keys). What still speaks is `response_fidelity`, which
    # compares the keys a request ACTUALLY produced and is indifferent to how the dict
    # was built. Traded knowingly: every field crossing beats four keys being greppable.
    return {
        "search_terms": [
            {f.name: getattr(t, f.name) for f in fields(SubjectTerm)}
            for t in subject_terms_ranked(content)
        ],
        "title_carries_subject": title_carries_subject(title, content),
    }


async def _created_extras(
    repo: Neo4jRepository, created: _Created, found: _TitleLookup, incoming_source: str,
) -> dict[str, Any]:
    """The keys a new entry's answer carries only when they apply: a refused upsert, a draft, a rationale."""
    extras: dict[str, Any] = {}
    if found.unseen:
        # BR-1.3: same-titled entries out of the writer's sight were left alone; a new one was written.
        extras["upsert_unseen"] = unseen_report(found.unseen)
    if found.blocked_by_source:
        # AF-147. An upsert was asked for, a same-titled entry exists, and it belongs to
        # somebody else's source — so a fresh entry was created instead of overwriting it.
        # Said out loud on purpose: the writer asked for idempotency and did not get it,
        # and the silent alternative is exactly how one ticket's note replaced another's.
        extras["upsert_refused"] = {
            "reason": "an entry with this title belongs to a different source",
            "held_by": found.blocked_by_source,
            "wrote": incoming_source or "unslotted",
        }
    if created.ask.is_draft:
        extras["is_draft"] = True
        extras["draft_owner_id"] = created.ask.draft_owner_id
    if created.ask.rationale is not None:
        extras["rationale"] = await read_rationale(repo, created.prepared.fqn)
    return extras


#: How many former titles an entry keeps. An entry renamed twenty times would otherwise carry a
#: paragraph of dead wording that any of its words could match, turning a precise filter into a
#: broad one — the opposite of the problem this solves. Five covers every rename history on this
#: base and bounds the row.
MAX_FORMER_TITLES = 5


def _former_titles(row: Mapping[str, Any]) -> list[str]:
    """Titles this entry used to have, oldest first. Stored as JSON, like `tags`."""
    raw = row.get("former_titles")
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    return [str(t) for t in parsed if str(t).strip()] if isinstance(parsed, list) else []


async def _links_kept(
    repo: Neo4jRepository, project_id: str, fqn: str, existing: Mapping[str, Any],
) -> LinkOutcome:
    """The entry's links as they stand, for an update that sent no anchors — nothing is relinked.

    The verdicts are the stored ones: no linking ran, so the standing decision is what is true,
    and recomputing it would charge a full pattern scan to an edit that changed a tag. There are
    no examples — nothing was matched on this call, and empty means "not measured", never "these
    anchors caught nothing".
    """
    rows = await repo.query(COUNT_DOCUMENTS_EDGES_CYPHER, fqn=fqn, pid=project_id)
    return LinkOutcome(
        linked=int((rows[0].get("linked") if rows else 0) or 0),
        bindings=tuple(parse_bindings(existing.get(PATTERN_BINDINGS))),
    )


@dataclass(frozen=True)
class _Edit:
    """The fields one `update_knowledge` call asks to change; `None` keeps what is stored."""

    title: str | None
    content: str | None
    fmt: str | None
    tags: list[str] | None
    affected_patterns: list[str] | None
    author_ids: list[str] | None
    applies_when: str


@dataclass(frozen=True)
class _Checked:
    """An edit after its title repair and its diagram validation — the values that are written."""

    edit: _Edit
    fixes: list[dict[str, Any]]
    validation_state: str | None


@dataclass(frozen=True)
class _Applied:
    """What the write of one edit left behind, for the answer to its caller."""

    existing: dict[str, Any]
    checked: _Checked
    row: dict[str, Any]
    link: LinkOutcome
    stored_patterns: list[str]
    promoted: bool


async def update_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    *,
    title: str | None = None,
    content: str | None = None,
    fmt: str | None = None,
    tags: list[str] | None = None,
    affected_patterns: list[str] | None = None,
    author_ids: list[str] | None = None,
    validator: DiagramValidator | None = None,
    applies_when: str = "",
    expected_content_hash: str | PriorRead = "",
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Update an existing knowledge entry. Only provided fields are changed; ``writer`` is the line the edit is
    made from (``line_edits``). The caller is ``author_ids[0]``: whose drafts the edit may see.
    Raises ``InvalidDiagramError`` when the resulting body is a diagram that will not parse.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    uid = author_ids[0] if author_ids else ""
    basis = await _read_basis(repo, project_id, fqn, uid, writer)
    if basis is None:
        return {"error": "Knowledge entry not found", "fqn": fqn, "not_found": True}
    existing = basis.stored
    # HK-7.31 / AF-111: two questions, two fields. `expected_content_hash` is the CALLER's own read and is the
    # only proof of it; `composed_over_hash` is the version THIS call's read built the body over and may hold
    # only the compare-and-set. Sharing one field let a tool's own read promote a draft its caller never saw.
    stored_hash = text(existing, "content_hash")
    prior = expected_content_hash if isinstance(expected_content_hash, PriorRead) else PriorRead(expected_content_hash)
    read_by_the_caller = content_hash_guard(stored=stored_hash, expected=prior.expected)
    guard = read_by_the_caller if prior.expected else content_hash_guard(
        stored=stored_hash, expected=prior.composed,
    )
    # KC-2.13, ADR-234: judged by what the entry will carry — the new title or tags, else the stored ones.
    tags_after = tags if tags is not None else _parse_tags(existing.get("tags"))
    refusal = _edit_refusal(basis, fqn, guard, tags_after, title)
    if refusal is None:
        refusal = await _requirement_number_refusal(
            repo, project_id, fqn=fqn,
            title=title if title is not None else text(existing, "title"), tags=tags_after, caller_user_id=uid,
        )
    if refusal is not None:
        return refusal

    promoted = await _promote_a_reviewed_draft(repo, fqn, basis, read_by_the_caller, content)
    checked = await _checked_edit(
        _Edit(title, content, fmt, tags, line_edits.kept_patterns(basis, affected_patterns), author_ids, applies_when),
        existing, validator,
    )
    row = await _write_edit(repo, basis, _update_assignments(project_id, fqn, existing, checked), checked, guard)
    if row is None:
        now = await _read_basis(repo, project_id, fqn, uid, writer)
        return nothing_written(fqn, now.stored if now else None, prior.expected or prior.composed)
    logger.info("Updated knowledge entry: %s", fqn)

    link, stored_patterns = await _relinked(repo, project_id, fqn, checked.edit, existing)
    return await _update_answer(
        repo, project_id, _Applied(existing, checked, row, link, stored_patterns, promoted),
    )


async def _read_basis(
    repo: Neo4jRepository, project_id: str, fqn: str, uid: str, writer: visibility.WriterLine | None,
) -> line_edits.EditBasis | None:
    """The entry's head and what the writer's line edits of it (``line_edits.edit_basis``); None when there is none."""
    rows = await repo.query(ENTRY_HEAD_CYPHER, fqn=fqn, pid=project_id, uid=uid, **ENTRY_HEAD_PARAMS)
    return await line_edits.edit_basis(repo, project_id, fqn, rows[0], writer) if rows else None


async def _promote_a_reviewed_draft(
    repo: Neo4jRepository, fqn: str, basis: line_edits.EditBasis, guard: HashGuard,
    content: str | None,
) -> bool:
    """Promote a provisional draft this update proves it read and replaces, when the head takes it; whether it did."""
    # AF-111, second half — and the half that can actually move `promoted_at`.
    #
    # Promotion had exactly ONE call site: the upsert-by-title branch of `create_knowledge`.
    # So an agent who FOUND a draft (`include_drafts=true`) and deliberately rewrote it got
    # no promotion, and the only road was to guess a machine title letter for letter. Measured
    # on the live base 2026-08-27: 390 provisional entries, 0 promoted ever, and 0 of them
    # carry a title any non-draft entry also carries — so loosening the title guard alone
    # promotes nothing. This is the road with candidates on it.
    #
    # WHAT DECIDES, and why it is not "did the caller declare a source slot".
    #
    # A slot is a property of the CALL; what AM-6.2 asks about is a property of the caller's
    # KNOWLEDGE — that they saw this was a draft and chose to stand behind it. The two are
    # linked only by convention, and the convention is enforced nowhere: `ticket_id` is
    # optional, so a distillation omitting it would read as a human, and a caller handed an
    # FQN by a hook or a colleague can call `update_knowledge` having never seen the entry is
    # provisional at all. Both would promote on a slot test. (`47` supplied this axis.)
    #
    # `expected_content_hash` cannot be produced without reading the body. It is evidence of
    # knowledge rather than of call shape, and omitting it fails CLOSED — the entry keeps its
    # stamp. So promotion is exactly compare-and-set, which is also why it costs nothing to
    # ask for: the same parameter that proves the read protects the review from a concurrent
    # write, on the one path AF-82 deliberately left unguarded.
    #
    # Done BEFORE the body is overwritten, same reason as the create path: the hash recorded
    # as the origin must be the DRAFT's, not the reviewed text's.
    # TWO conditions, because the hash alone has a door beside it (`47`, hours after the
    # first half shipped). On the append path `_compose_append` reads the body and hands its
    # OWN hash back, so the guard verifies for a caller who never saw the draft — and the
    # discriminator slides back onto the FORM of the call, which is what it was built to
    # avoid. `review_replaces_the_draft` carries the other half and says why.
    #
    # HK-7.31: the hash this proves with is the CALLER's alone (`read_by_the_caller`). The version a tool's
    # own read composed the body over travels separately (`composed_over_hash`) and never promotes.
    promoted = False
    if guard.verified and review_replaces_the_draft(
        stored=str(basis.stored.get("content") or ""), incoming=content,
    ):
        promoted = await _promote_if_provisional(repo, fqn, head_takes_it=basis.head_takes_it)
    return promoted


async def _checked_edit(
    edit: _Edit, existing: dict[str, Any], validator: DiagramValidator | None,
) -> _Checked:
    """The edit with its ticket title repaired and its body validated, and what was repaired."""
    # AF-147, same rule as the create path and for the same reason: a title naming a
    # ticket IS that ticket's upsert key. The tags to judge against are the effective
    # ones — the caller's when it sent any, otherwise what the entry already carries,
    # because renaming an entry without touching its tags must not escape the check.
    fixes: list[dict[str, Any]] = []
    title = edit.title
    effective_tags = edit.tags if edit.tags is not None else _parse_tags(existing.get("tags"))
    if title is not None:
        title, title_fix = align_source_title(title, effective_tags)
        if title_fix:
            fixes.append({"rule": "source_title", "message": title_fix})

    content, fmt, validation_state = await _validated_body(edit, existing, validator, fixes)
    return _Checked(replace(edit, title=title, content=content, fmt=fmt), fixes, validation_state)


async def _validated_body(
    edit: _Edit, existing: dict[str, Any], validator: DiagramValidator | None,
    fixes: list[dict[str, Any]],
) -> tuple[str | None, str | None, str | None]:
    """The content and format to write after validation, and the validation state (None: not run)."""
    content, fmt = edit.content, edit.fmt
    # A partial update means the body being validated exists only as
    # "stored row + overrides": editing the content alone keeps the stored format,
    # and switching the format alone re-reads the stored content as a diagram.
    # Either way the pair (content, format) is what has to render.
    validation_state: str | None = None
    if content is not None or fmt is not None:
        effective_content = content if content is not None else existing.get("content", "")
        effective_fmt = fmt if fmt is not None else existing.get("format", "markdown")

        outcome = await (validator or NullDiagramValidator()).validate(
            effective_content, effective_fmt,
        )
        # Extended, not replaced: a title repair recorded above must not be dropped
        # because the same call also touched the body.
        fixes.extend(outcome.fixes)
        validation_state = outcome.state
        # Write the VALIDATED value of any field the caller supplied, and any field the
        # validator moved away from what is stored.
        #
        # Comparing the verdict against the STORED row alone was wrong, and wrong in
        # the one direction that matters: the downgrade target is always "markdown",
        # so `outcome.fmt != stored_fmt` is False exactly when the stored format is
        # already markdown — i.e. when an author flips a markdown note to "mermaid".
        # The downgrade was then discarded, the caller's `mermaid` was written over
        # prose, and the UI cheerfully reported "auto-repaired" on an entry that now
        # renders as a red parse box. That is the failure this whole feature exists to
        # prevent, reachable from the ordinary edit form.
        stored_content = existing.get("content")
        stored_fmt = existing.get("format")
        if content is not None or outcome.content != stored_content:
            content = outcome.content
        if fmt is not None or outcome.fmt != stored_fmt:
            fmt = outcome.fmt
    return content, fmt, validation_state


#: The head takes a guarded edit only while it still holds the hash read before the edit (``$read_hash``). The entry's
#: write lock is taken before the hash is compared — Neo4j's lost-update idiom, as ``revisions._LOCK_ENTRY`` — so
#: writers released together compare against the last committed edit, not the text each statement began with.
_STILL_AS_READ = "SET k._LOCK_ = true REMOVE k._LOCK_ WITH k WHERE k.content_hash = $read_hash "


async def _write_edit(
    repo: Neo4jRepository, basis: line_edits.EditBasis, assignments: tuple[list[str], dict[str, Any]],
    checked: _Checked, guard: HashGuard,
) -> dict[str, Any] | None:
    """Write the checked edit — on the head in one statement, or where the writer's line records it (``line_edits``);
    the row it returned, or None when nothing matched or the entry moved meanwhile. A verified ``guard`` (the caller
    proved the text it read) writes the head only while it still holds that text."""
    set_parts, params = assignments
    if basis.view is not None:
        return await line_edits.write_edit(repo, basis, assignments=assignments, author_ids=checked.edit.author_ids)
    still = _STILL_AS_READ if guard.verified else ""
    cypher = (
        f"MATCH (k:KnowledgeEntry {{fqn: $fqn, project_id: $pid}}) {still}"
        f"SET {', '.join(set_parts)} RETURN {line_edits.EDITED_HEAD_ROW}"
    )
    result_rows = await repo.query(cypher, **params, read_hash=text(basis.stored, "content_hash"))
    return result_rows[0] if result_rows else None


def _update_assignments(
    project_id: str, fqn: str, existing: dict[str, Any], checked: _Checked,
) -> tuple[list[str], dict[str, Any]]:
    """The SET clauses of one update and their parameters — only the fields the edit names."""
    edit = checked.edit
    # Build SET clause from provided fields
    set_parts = ["k.updated_at = datetime()"]
    params: dict[str, Any] = {"fqn": fqn, "pid": project_id}

    if checked.validation_state is not None:
        set_parts.append("k.validation_state = $validation_state")
        params["validation_state"] = checked.validation_state

    # AM-11.4: the field lives on BOTH write paths. Wiring only the create path left it
    # NULL for every upsert — and `store_knowledge` upserts by (title, type), so in
    # practice that meant almost always. Caught by reading the node after a live write,
    # not by a test: the delivery still fired because the title alone matched.
    if edit.applies_when.strip():
        set_parts.append("k.applies_when = $applies_when")
        params["applies_when"] = edit.applies_when.strip()

    if edit.title is not None:
        set_parts.append("k.title = $title")
        params["title"] = edit.title
        _remember_former_title(edit.title, existing, set_parts, params)
    _assign_stored_fields(edit, existing, set_parts, params)

    # Keep the body hash in step with the body on every write — a stale hash
    # would make a changed entry look like a duplicate on the next import.
    set_parts.append("k.content_hash = $content_hash")
    params["content_hash"] = _knowledge_hash_from_row(
        existing,
        title=edit.title, content=edit.content, fmt=edit.fmt,
        tags=edit.tags, affected_patterns=edit.affected_patterns,
    )
    return set_parts, params


def _remember_former_title(
    title: str, existing: dict[str, Any], set_parts: list[str], params: dict[str, Any],
) -> None:
    """Keep the title a rename replaces among `former_titles`, so the road that led here survives."""
    # A rename must not break the road that led here.
    #
    # `list_knowledge(name_match=...)` is the surface agents actually use — 410 calls
    # against 31 to `ask_question` across 225 transcripts, 75 % of them a single ordinary
    # word — and it filters on the TITLE. So renaming an entry silently cuts every path
    # that reached it by its old wording.
    #
    # The argument is STRUCTURAL, not statistical, and the statistic that first
    # justified this has been withdrawn.
    #
    # Structural: the filter reads the title. Change the title and every path that reached
    # the entry by its old wording is gone — that follows from the query, not from a
    # sample, and needs no number.
    #
    # The number this shipped with ("44 of 59 lost filter/open pairs are alive and merely
    # renamed") was retracted by its own author within the hour: 19 of those 44 entries had
    # `created_at == updated_at` and so could never have been renamed at all, and the
    # remaining 25 were EDITED, which is not the same thing — this project appends to
    # bodies constantly and that moves `updated_at` identically. **The magnitude of the
    # loss is currently unmeasured.** What would measure it: replay each filter against the
    # base and count golds that the filter provably used to return.
    #
    # Kept anyway, because the structural fact stands and the cost is one bounded property.
    # And this project renames deliberately — naming the subject in a title is worth 2.6x
    # in R@1, paired within the entry — so the road has to survive the practice.
    old_title = str(existing.get("title") or "")
    if old_title and old_title != title:
        former = _former_titles(existing)
        if old_title not in former:
            params["former_titles"] = json.dumps(
                [*former, old_title][-MAX_FORMER_TITLES:], ensure_ascii=False,
            )
            set_parts.append("k.former_titles = $former_titles")


def _assign_stored_fields(
    edit: _Edit, existing: dict[str, Any], set_parts: list[str], params: dict[str, Any],
) -> None:
    """SET the body, format, tags, anchors and authors the edit names; authors are merged in."""
    if edit.content is not None:
        set_parts.append(BODY_SET)
        params.update(body_params(edit.content))
    if edit.fmt is not None:
        set_parts.append("k.format = $fmt")
        params["fmt"] = edit.fmt
    if edit.tags is not None:
        set_parts.append("k.tags = $tags")
        params["tags"] = tags_json(edit.tags)
    if edit.affected_patterns is not None:
        set_parts.append("k.affected_patterns = $affected_patterns")
        params["affected_patterns"] = json.dumps(edit.affected_patterns)
    if edit.author_ids is not None:
        existing_authors = _parse_tags(existing.get("author_ids"))
        merged = list(dict.fromkeys(existing_authors + edit.author_ids))
        set_parts.append("k.author_ids = $author_ids")
        params["author_ids"] = json.dumps(merged)


async def _relinked(
    repo: Neo4jRepository, project_id: str, fqn: str, edit: _Edit, existing: dict[str, Any],
) -> tuple[LinkOutcome, list[str]]:
    """The entry's links after the update, and the anchors it now stores."""
    # Re-link entities if patterns changed; otherwise leave existing
    # DOCUMENTS edges in place. ``linked_count`` is always the *post-
    # update total* — historically this returned 0 whenever the caller
    # omitted ``affected_patterns``, which read as "edges were wiped"
    # even though they were preserved. Reporting the real total avoids
    # that confusion (see also: tests/unit/test_graph_service/
    # test_knowledge.py::test_update_preserves_links_when_patterns_omitted).
    if edit.affected_patterns is not None:
        link = await _link_and_record(repo, project_id, fqn, edit.affected_patterns)
        stored_patterns = edit.affected_patterns
    else:
        link = await _links_kept(repo, project_id, fqn, existing)
        stored_patterns = _parse_tags(existing.get("affected_patterns"))
    return link, stored_patterns


async def _update_answer(
    repo: Neo4jRepository, project_id: str, applied: _Applied,
) -> dict[str, Any]:
    """What `update_knowledge` answers once the write landed."""
    r, existing, edit, link = applied.row, applied.existing, applied.checked.edit, applied.link
    return {
        "fqn": r.get("fqn", ""),
        "type": r.get("type", ""),
        "title": r.get("title", ""),
        "format": r.get("format", "markdown"),
        "tags": _parse_tags(r.get("tags")),
        "linked_count": link.linked,
        # Third write path, and the one a REST caller reaches. Found by the gate below rather
        # than by reading — the first version of this change stated the verdict on create and
        # store and quietly left update saying only `linked_count: 0`.
        "delivery_reach": _delivery_reach(applied.stored_patterns, link.linked),
        # See `LinkOutcome.error`; empty when the links were written or no linking ran.
        "link_error": link.error,
        # The per-anchor verdict, same contract as create_knowledge: this is the tool the
        # author repairs a dead pattern WITH, so it must report on the repair too.
        PATTERN_BINDINGS: await with_whereabouts(repo, project_id, link.bindings),
        # And what each LIVE anchor actually caught — up to three of them, by name.
        # `pattern_bindings` says a pattern bound N entities; it cannot say WHICH, and
        # which is the whole question. Measured on the live graph 2026-09-09: no fan
        # threshold and no directory-spread statistic separates a legitimately wide
        # pattern from an under-specified one (".*compose\\.yml.*" spreads over 17
        # directories and is right; ".*i\\.e.*" caught 40 entities of prose and is
        # garbage). The difference is the author's intent, so the author is shown the
        # entities and nobody else is asked to judge.
        #
        # A LITERAL key, deliberately: the gateway sweep that catches a `response_model`
        # dropping a field reads literal string keys, and `PATTERN_BINDINGS` above is a
        # module constant it cannot see — so that neighbour survives this hop only
        # because no model filters it (`knowledge/note/acde2ebcfedc4baba4b71b4fb14af2d8`).
        # This key does not inherit that blind spot.
        "bound_examples": dict(link.bound_examples),
        # Lets callers distinguish "no patterns stored" from "patterns
        # stored but their edges were severed by a re-analysis" (the
        # latter shows linked_count=0 with a non-empty pattern list).
        "has_stored_patterns": bool(applied.stored_patterns),
        "updated": True,
        "content_hash": text(r, "content_hash"),
        # Same key the create path sets, so one renderer serves both roads. Only present
        # when it happened: a `False` on every ordinary edit would train the reader to
        # skip the line, and this is the one thing about the write they cannot infer.
        **({"promoted_from_provisional": True} if applied.promoted else {}),
        # Where the edit was recorded when it is not the head (BR-4.3): the revision of the writer's line.
        **({"revision": text(r, "revision")} if r.get("revision") else {}),
        # The body as STORED (see create_knowledge) — post-repair, so the caller
        # re-indexes what the graph actually holds.
        "content": edit.content if edit.content is not None else existing.get("content", ""),
        # `or`, not a .get default: the Cypher always RETURNs the key, so a pre-ADR-054
        # entry yields an explicit None rather than falling back to the default.
        "validation_state": (
            applied.checked.validation_state or existing.get("validation_state") or STATE_VALID
        ),
        "fixes": applied.checked.fixes,
        # AF-281: the write path echoes a title, so it owes the assembly marker beside it.
        # Read off the STORED node rather than recomputed: an entry can already be an
        # assembly from an earlier merge, and this edit did not change that.
        "assembled_at": text(r, "assembled_at"),
        "assembled_from_count": integer(r, "assembled_from_count"),
        **_reach_after_update(applied),
    }


def _reach_after_update(applied: _Applied) -> dict[str, Any]:
    """What this update did to the entry's reach: a crossed delivery size, a misplaced correction."""
    r, existing, edit = applied.row, applied.existing, applied.checked.edit
    # A correction appended past the indexed window is a correction search cannot see.
    #
    # Corrections here are appended, not rewritten — that is the shape of a durable body
    # and it is what this project does. The consequence is not stylistic: the embedded
    # text is `title | type | body` capped at `max_chars_for(ARCHITECTURE_INSIGHTS)`, so
    # a withdrawal past the cap is absent from what any vector query matches, while the
    # claim it withdraws sits in the head and is fully indexed. The entry stays findable
    # by the statement that was taken back and unfindable by the taking back.
    #
    # Measured 2026-08-24 across three detector settings, because the population is defined
    # by a string detector and this base discusses supersession as a SUBJECT: 94 % past the
    # window on `## Correction` headings alone (n=33), 89 % adding retracted/withdrawn and its Russian twin
    # (n=57), 81 % on the full marker list (n=202). Under the rule actually shipped — a
    # DECORATED marker, since hard wrapping makes a bare line start meaningless — 86 % of
    # 57, median offset 4 740. Population varies sixfold, verdict does not move; the
    # median only ever moves AWAY from the window as the rule tightens.
    #
    # Reported to the AUTHOR, at write time, because that is where a hint is acted on —
    # on this base a hint to an author is taken, a hint to a searcher was taken 4 times
    # in 25. Nothing is rewritten automatically: where a marker belongs in a body is a
    # judgement about meaning, and the author is the one holding it.
    # What THIS write did to the entry's reach, when it changed it.
    #
    # Session a4 lived the case: their 46 231-character chronicle went to 51 149 and then
    # 53 189 while they added correction flags to it — the repair this base spent the night
    # arguing for — and crossed the read threshold doing so. For two hours the entry could
    # not be read whole, and no layer of the stack said a word. They cut it back to 39 664
    # only after measuring by hand.
    #
    # The CROSSING is the news, not the state. An entry that has been over a threshold for
    # weeks would otherwise warn on every tag edit, and a warning that fires on every write
    # is one nobody reads — the same trade `correction_placement` makes.
    old_content = str(existing.get("content") or "")
    new_content = edit.content if edit.content is not None else old_content
    old_title = str(existing.get("title") or "")
    return {
        **_delivery_crossing_result(
            old_content=old_content,
            new_content=new_content,
            old_title=old_title,
            new_title=edit.title if edit.title is not None else old_title,
        ),
        **_correction_placement_result(
            old_content=old_content,
            new_content=new_content,
            title=r.get("title", "") or old_title,
            old_title=old_title,
            entry_type=r.get("type", "") or str(existing.get("type") or ""),
        ),
    }


async def _branch_names_of(repo: Neo4jRepository, project_id: str, fqn: str) -> list[str]:
    """The branches this entry is on NOW — asked of the graph, not inferred from a request,
    because the upsert's report exists to say that the request did not decide them."""
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid})-[:ANCHORED_IN]->(b:Branch) "
        "RETURN collect(DISTINCT b.name) AS names",
        fqn=fqn, pid=project_id,
    )
    return [str(n) for n in ((rows[0].get("names") if rows else None) or [])]


#: The keys an edit's answer carries only when they happened, which the store by title hands on: the crossing of
#: the delivery threshold; where a correction landed — re-storing a body with a correction appended is the COMMON way
#: a correction gets written, since `store_knowledge` upserts by (title, type); and the revision of the writer's
#: branch the edit was recorded as (BR-4.3) — the writer's hook names that text in its reading of the tree, so a key
#: dropped here sends the reading to the head.
_CARRIED_FROM_THE_EDIT = ("delivery_crossing", "correction_placement", "revision")


async def _upsert_existing_entry(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    *,
    entry_type: str,
    title: str,
    content: str,
    fmt: str,
    tags: list[str] | None,
    affected_patterns: list[str] | None,
    author_ids: list[str] | None,
    found: _TitleLookup,
    requested_anchors: list[BranchAnchor] | None = None,
    validator: DiagramValidator | None = None,
    applies_when: str = "",
    rationale: DecisionRationale | None = None,
) -> dict[str, Any]:
    """Update an existing (title, type)-matched entry, returning create-shape result.

    Used by ``create_knowledge(upsert_by_title=True)``. The title already
    matches by construction, so it is not re-set. Empty/absent
    ``affected_patterns`` is passed as ``None`` so existing DOCUMENTS edges
    are preserved rather than wiped — mirroring the create path's
    ``if affected_patterns:`` guard.
    """
    # How long the body was BEFORE this overwrite — read here, because one line down it is
    # gone. "Replaced an entry" and "replaced a 12 000-character entry with 97 characters"
    # are different news and only the second is an emergency; a reader shown both numbers
    # catches the mistake in the same turn instead of an hour later, in somebody else's
    # message. (Session f2's point, after the body lost on 2026-08-23.) The body the writer's
    # line sees: that is the text this overwrite replaces (ADR-233).
    previous_length = await line_edits.seen_length(repo, project_id, fqn, found.writer)

    upd = await update_knowledge(
        repo, project_id, fqn,
        title=None,
        content=content,
        fmt=fmt,
        tags=tags,
        affected_patterns=(affected_patterns or None),
        author_ids=author_ids,
        validator=validator,
        applies_when=applies_when,
        writer=found.writer,
        expected_content_hash=found.expected,  # HK-7.31: a title match is an edit (defect 58ef0c67)
    )
    if upd.get("error"):
        return upd
    # AM-9.3: the SECOND write path. A rationale wired into create alone would look handled
    # while every re-store silently dropped it, and re-storing is the common case for an
    # agent revisiting a decision.
    if rationale is not None:
        await write_rationale(repo, fqn, project_id, rationale)
    current_branches = await _branch_names_of(repo, project_id, fqn)

    return {
        "fqn": upd.get("fqn", fqn),
        "type": upd.get("type", entry_type),
        "title": upd.get("title", title),
        "format": upd.get("format", fmt),
        "tags": upd.get("tags", tags or []),
        "author_ids": author_ids or [],
        "linked_count": upd.get("linked_count", 0),
        "delivery_reach": _delivery_reach(
            affected_patterns, int(upd.get("linked_count", 0) or 0),
        ),
        "link_error": upd.get("link_error", ""),
        "upserted": True,
        "restored": found.was_deleted,
        # The hash the update left — carried by hand like every key of this second road.
        "content_hash": upd.get("content_hash", ""),
        # The SECOND write path, and it builds its own dict rather than passing `upd`
        # through — so every key the update path computes has to be carried here by hand or
        # it is silently dropped (`_CARRIED_FROM_THE_EDIT`).
        **{key: upd[key] for key in _CARRIED_FROM_THE_EDIT if key in upd},
        # Where the entry ACTUALLY lives, and what the caller asked for and did not get.
        #
        # An EDIT never moves a live entry's branch anchor — deliberately: an edit made from
        # somebody's feature branch must not drag a settled entry out of the default view,
        # which is a visibility regression worse than the inconvenience. Moving one is its own
        # act (`move_knowledge`, the author's or an admin's, ADR-116), and a write that revives
        # a DELETED entry re-places it (`_place_revived_entry`) — neither happens here. But
        # until 2026-08-23 the caller was told nothing: the request was accepted, dropped, and
        # the response said only "stored". Found by storing an entry from
        # `research/associative-memory`, finding it anchored to `stable`, re-storing, and
        # watching nothing change, silently.
        #
        # An accepted-and-discarded argument is the same defect class this module has now paid
        # for four times in the other direction (a computed value dropped before its reader).
        # Here the value travels the other way and dies just as quietly.
        # How much body this overwrite replaced, and with how much.
        #
        # "Replaced an entry" and "replaced a 12 000-character entry with 97 characters" are
        # different news, and only the second is an emergency. Session f2's point, after the
        # loss on 2026-08-23: a reader who sees the sizes catches the mistake in the same
        # turn instead of an hour later in somebody else's message.
        #
        # Read from the graph BEFORE the write, in the same query as the branches, so it
        # costs nothing extra and cannot disagree with what was actually there.
        "previous_length": previous_length,
        "anchored_branches": current_branches,
        "anchor_request_ignored": [
            a.branch for a in (requested_anchors or [])
            if a.branch and a.branch not in current_branches
        ],
        # This is the MCP store_knowledge path. Dropping these here would mean the
        # agent is auto-repaired and never told — the one thing this feature exists
        # to prevent.
        "content": upd.get("content", content),
        "validation_state": upd.get("validation_state", STATE_VALID),
        "fixes": upd.get("fixes", []),
    }


