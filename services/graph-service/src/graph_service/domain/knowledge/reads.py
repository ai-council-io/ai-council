"""Reading knowledge entries: one by its address, a batch, and the entries that speak for code.

`get_knowledge` reads one entry by its address, with the text the reader's line sees; `knowledge_by_address`
reads entries under the reader's scope (drafts, deletions and the branches the reader may see); `get_knowledge_batch`
reads several. `get_knowledge_for_entity`, `get_knowledge_for_entities` and
`get_knowledge_for_briefing` read the entries documenting code and rank what is delivered
(`_ranked_delivery`). Writing entries lives in `graph_service.domain.knowledge.entries`, which
imports nothing from here; the listing lives in `graph_service.domain.knowledge.listing`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from ai_council_shared.knowledge_ranking import rank_knowledge_entries
from ai_council_shared.pattern_matching import readable_anchor

from graph_service.domain import visibility
from graph_service.domain.anchor_whereabouts import with_whereabouts
from graph_service.domain.decision_options import read_rationale
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.knowledge.line_edits import TEXT_BEFORE_A_DELETION_CYPHER
from graph_service.domain.knowledge.linking import resolve_pattern_bindings
from graph_service.domain.knowledge.promotion import DRAFT_LABEL, PROMOTED_FROM_EDGE
from graph_service.domain.knowledge.queries import (
    _DELIVERY_FILTER,
    DELIVERY_CUT,
    GET_HEAD_TEXT_CYPHER,
    GET_KNOWLEDGE_CYPHER,
    GET_REVISION_CYPHER,
    HEAD_EXISTS_CYPHER,
    INHERITED_KNOWLEDGE_CYPHER,
    KNOWLEDGE_CONTRADICTIONS_PROJECTION,
    KNOWLEDGE_FOR_BRIEFING_CYPHER,
    KNOWLEDGE_FOR_ENTITIES_CYPHER,
    KNOWLEDGE_FOR_ENTITY_CYPHER,
    LINE_TEXTS_CYPHER,
    REVISION_EXISTS_CYPHER,
)
from graph_service.domain.knowledge.revision_select import TEXT_BY_ADDRESS, chosen, text_seen
from graph_service.domain.knowledge.revisions import entry_of_text_address, is_head_text_address, is_revision_address
from graph_service.domain.knowledge.rows import _entry_from_row, _parse_tags, _timestamp, read_contradictions
from graph_service.domain.pattern_bindings import PATTERN_BINDINGS

if TYPE_CHECKING:
    from graph_service.domain.file_scope import EntityScope
    from graph_service.repository import Neo4jRepository


async def draft_history(
    repo: Neo4jRepository, project_id: str, fqn: str,
) -> list[dict[str, Any]]:
    """Every draft this entry was promoted from, newest first — the READER AF-36 was missing.

    The item was parked deliberately: `promoted_from_hash` was a field with zero readers
    pointing at text that no longer existed, and building a second WRITER would have made that
    worse rather than better. This is the reader; the capture above is what gives it something
    to return.

    Returns rows, not prose. Whether a surface shows the body, its size, or only that a draft
    exists is that surface's decision — and on this project it is a budget decision, because a
    draft body is as long as the entry it became.
    """
    rows = await repo.query(
        f"MATCH (k:KnowledgeEntry {{fqn: $fqn, project_id: $pid}})"
        f"-[:{PROMOTED_FROM_EDGE}]->(d:{DRAFT_LABEL}) "
        "RETURN d.content_hash AS content_hash, d.content AS content, "
        "       d.title AS title, d.captured_at AS captured_at "
        "ORDER BY d.captured_at DESC",
        fqn=qualify_fqn(project_id, fqn), pid=project_id,
    )
    return [
        {
            "content_hash": str(row.get("content_hash") or ""),
            "content": str(row.get("content") or ""),
            "title": str(row.get("title") or ""),
            "captured_at": str(row.get("captured_at") or ""),
        }
        for row in rows
    ]


async def get_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine | None = None,
) -> dict[str, Any]:
    """One knowledge entry by its address, with the text ``line`` sees (BR-4.4b): the entry whatever the line sees,
    the line's revision of it when it has one. ``None`` — no line: the head, as before branches.

    A revision's own address (``<entry>@<n>``, BR-4.6b) reads that revision's text as its entry, only from a line
    that sees it (``GET_REVISION_CYPHER``); the head's own address (``<entry>@head``, BR-4.6b-2b) reads the head's
    text, only from a line that sees one of the entry's anchors (``GET_HEAD_TEXT_CYPHER``). A deletion on the line
    reads as the entry deleted there, with the text the deletion was made over."""
    fqn = qualify_fqn(project_id, fqn)
    scope = await visibility.scope_for_read(
        repo, project_id=project_id, line=line or visibility.NO_LINE, apply_branch_scope=line is not None,
    )
    rows = await _rows_by_address(repo, project_id, fqn, caller_user_id, scope)
    if not rows:
        # `not_found` is what the servicer turns into NOT_FOUND. The domain callers that read an
        # entry before writing it (`update`, `delete`) keep reading the refusal as data.
        return await _not_found(repo, project_id, fqn)
    row = await _with_the_text_a_deletion_was_made_over(repo, project_id, rows[0])
    entry = _entry_from_row(row, include_content=True)
    fqn = entry["fqn"]
    bindings = await resolve_pattern_bindings(
        repo, project_id, fqn, entry.get("affected_patterns", []),
        stored=rows[0].get(PATTERN_BINDINGS),
    )
    entry[PATTERN_BINDINGS] = await with_whereabouts(repo, project_id, bindings)
    await _with_what_stands_beside(repo, project_id, entry, scope)
    # AF-36: the draft bodies this entry was promoted out of. A second read for the same
    # reason `rationale` is one — the texts live on their own nodes, and almost no entry has
    # any, so an unconditional key would say "this grew out of no draft" about every entry
    # ever written.
    #
    # Fetched on EVERY read rather than behind a parameter, deliberately. Three hops would
    # have to carry a flag (proto request, gateway route, MCP tool), and the AF-111 pass
    # measured what that costs: three hop gaps survived every behavioural test in this
    # subsystem. The rows are what a promotion produced — at most a handful, and the
    # surface decides how much of each to show.
    drafts = await draft_history(repo, project_id, fqn)
    if drafts:
        entry["draft_history"] = drafts
    return entry


async def _with_what_stands_beside(
    repo: Neo4jRepository, project_id: str, entry: dict[str, Any], scope: visibility.ReadScope,
) -> None:
    """``entry`` read by its address, with what is read beside it, each key only when there is something: its
    rationale, the texts of it its reader's line sees."""
    fqn = entry["fqn"]
    # AM-9.3: the rationale lives on edges, so it is a second read rather than a column. Added
    # only when present — almost no entry has one, and an unconditional `null` would suggest
    # every decision was recorded without a reason.
    rationale = await read_rationale(repo, fqn)
    if rationale is not None:
        entry["rationale"] = rationale
    texts = await _line_texts(repo, project_id, fqn, scope)
    if texts is not None:
        entry["line_texts"] = texts


async def _line_texts(
    repo: Neo4jRepository, project_id: str, entry_fqn: str, scope: visibility.ReadScope,
) -> list[dict[str, Any]] | None:
    """The texts of ``entry_fqn`` its reader's line sees, the one read first (``LINE_TEXTS_CYPHER``, BR-4.7b); ``None``
    for an entry without revisions — added only when present, as ``rationale`` is, so that no key says "this entry
    has one text" about every entry ever written."""
    rows = await repo.query(LINE_TEXTS_CYPHER, entry=entry_fqn, pid=project_id, **scope.params())
    if not rows or not rows[0]["texts"]:
        # A scope that narrows nothing reads the head and weighs no text: it has no line to list.
        return None
    return [
        {
            "address": str(t.get("address") or ""), "branch": str(t.get("branch") or ""), "hops": int(t["hops"]),
            "title": str(t.get("title") or ""), "content_hash": str(t.get("content_hash") or ""),
            "tombstone": t.get("tombstone") is True, "read_here": t.get("read_here") is True,
        }
        for t in rows[0]["texts"] or []
    ]


async def _rows_by_address(
    repo: Neo4jRepository, project_id: str, fqn: str, caller_user_id: str, scope: visibility.ReadScope,
) -> list[dict[str, Any]]:
    """The row a read by ``fqn`` gets under the reader's ``scope``: an entry's (``GET_KNOWLEDGE_CYPHER``), a revision's
    (``GET_REVISION_CYPHER``) or the head's text (``GET_HEAD_TEXT_CYPHER``) — none when there is nothing to read
    there."""
    if is_head_text_address(fqn):
        cypher = GET_HEAD_TEXT_CYPHER
    else:
        cypher = GET_REVISION_CYPHER if is_revision_address(fqn) else GET_KNOWLEDGE_CYPHER
    return await repo.query(
        cypher, fqn=fqn, entry=entry_of_text_address(fqn), pid=project_id, uid=caller_user_id, **scope.params(),
    )


async def _not_found(repo: Neo4jRepository, project_id: str, fqn: str) -> dict[str, Any]:
    """The refusal of a read by address that found nothing. A text — a revision, or an entry's head — the project
    holds and the reader's line does not see is named as such, without its text: the reader fixes it by reading from
    the branch it was written on."""
    if is_revision_address(fqn):
        known = (await repo.query(REVISION_EXISTS_CYPHER, fqn=fqn, pid=project_id))[0]["known"]
        what = f"Revision {fqn} is a text written on a branch whose edit has not reached your branch's line"
    elif is_head_text_address(fqn):
        known = (await repo.query(HEAD_EXISTS_CYPHER, entry=entry_of_text_address(fqn), pid=project_id))[0]["known"]
        what = f"{fqn} is the text of an entry written on a branch that has not reached your branch's line"
    else:
        known, what = False, ""
    if known:
        return {
            "error": (
                f"{what}, so it is not read from here. Read it from the branch it was written on, or once that "
                "branch is merged."
            ),
            "fqn": fqn, "not_found": True,
        }
    return {"error": "Knowledge entry not found", "fqn": fqn, "not_found": True}


async def _with_the_text_a_deletion_was_made_over(
    repo: Neo4jRepository, project_id: str, row: Mapping[str, Any],
) -> dict[str, Any]:
    """``row`` of a read by address, with the text a deletion on the reader's line was made over in place of the
    tombstone's, which carries none. Any other row is returned as it is."""
    if row.get("tombstone") is not True:
        return dict(row)
    before = await repo.query(TEXT_BEFORE_A_DELETION_CYPHER, tombstone=str(row.get("revision") or ""), pid=project_id)
    return {**row, **before[0]} if before else dict(row)


#: Bodies of several entries at once, under the SAME predicate delivery uses.
#:
#: A caller that reads bodies in order to fold them into another entry must not get a hidden
#: one: the removed curator's own copy of this query carried no predicate at all, so a
#: soft-deleted, archived, provisional or another user's draft entry could have its text
#: concatenated into the surviving entry — resurrecting, in a visible body, exactly the text
#: the knowledge base had been told to hide.
def _knowledge_batch_cypher(scope: visibility.ReadScope) -> str:
    """Bodies of several entries at once, under the SAME predicate delivery uses, with the text ``scope`` gets.

    A caller that reads bodies in order to fold them into another entry must not get a hidden
    one: the removed curator's own copy of this query carried no predicate at all, so a
    soft-deleted, archived, provisional or another user's draft entry could have its text
    concatenated into the surviving entry — resurrecting, in a visible body, exactly the text
    the knowledge base had been told to hide.
    """
    return (
        "MATCH (k:KnowledgeEntry {project_id: $pid}) "
        f"WHERE k.fqn IN $fqns AND {_DELIVERY_FILTER} AND {text_seen(scope)} "
        f"WITH k, {TEXT_BY_ADDRESS} AS text "
        "RETURN k.fqn AS fqn, text.title AS title, text.content AS content, "
        "text.format AS format, k.type AS type, text.content_hash AS content_hash, "
        # Every input to `knowledge_content_hash`, so a reader can re-derive the hash of the
        # body it read (AF-231: a read that omitted the tags once produced a record that could
        # never prove itself against the entry it described).
        "text.tags AS tags, k.affected_patterns AS affected_patterns, "
        "k.author_ids AS author_ids, "
        # Handing over a body without the notice that it was replaced is how a retired claim
        # reads as current — on a read whose caller may be deciding what to keep.
        f"{KNOWLEDGE_CONTRADICTIONS_PROJECTION}"
    )


#: The scope of a batch read with branch scope switched off: every branch, each entry's head.
_UNSCOPED_BATCH = visibility.ReadScope(unfiltered_reason="branch scope not requested")


def _visible_texts_cypher(scope: visibility.ReadScope) -> str:
    """Which of several entries this reader may see, and which text of each it gets — the address alone (``""`` for
    the head, a revision's otherwise), never a body. The readers of the vector index ask it after a search (ADR-126,
    BR-4.5): Qdrant holds a point for every entry and every revision, drafts and retired ones included, and cannot
    evaluate who may see what, nor which text. The text is the one choice every reader makes (``revision_select``),
    read through :func:`revision_select.chosen`: for an entry without revisions no property of the head is read."""
    return (
        "MATCH (k:KnowledgeEntry {project_id: $pid}) "
        f"WHERE k.fqn IN $fqns AND {_DELIVERY_FILTER} AND {text_seen(scope)} "
        # Bound in its own WITH: beside another column in RETURN, Neo4j 5.26 refuses the choice's COLLECT as an
        # implicitly grouped aggregation.
        f"WITH k, {chosen('revision')} AS revision "
        "RETURN k.fqn AS fqn, revision"
    )


async def _batch_ask(
    repo: Neo4jRepository, project_id: str, qualified: list[str], line: visibility.ReaderLine | None,
) -> tuple[list[str], visibility.ReadScope]:
    """The fqns asked about, ``qualified`` by the caller, and the scope they are read under: ``line`` through the one
    rule, the listing's — :data:`visibility.NO_LINE`, a reader that states none, gets the default branch's view
    (BR-4.5b-3); ``None`` — branch scope switched off — every branch (:data:`_UNSCOPED_BATCH`). Reads nothing when
    nothing is asked."""
    wanted = [f.strip() for f in qualified if f and f.strip()]
    if not wanted or line is None:
        return wanted, _UNSCOPED_BATCH
    return wanted, await visibility.scope_for_read(repo, project_id=project_id, line=line, apply_branch_scope=True)


async def visible_texts(
    repo: Neo4jRepository,
    project_id: str,
    fqns: list[str],
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine | None,
) -> dict[str, Any]:
    """Which of ``fqns`` this reader may see on ``line``, without the bodies: each entry is
    ``{"fqn": …, "revision": …}``, the address of the text it gets — ``""`` for the entry's own (BR-4.5, BR-4.5b).

    The same answer as :func:`get_knowledge_batch` gives about visibility, and the same blind spot."""
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    wanted, scope = await _batch_ask(repo, project_id, [qualify_fqn(project_id, f) for f in fqns], line)
    if not wanted:
        return {"entries": []}
    visible = await repo.query(
        _visible_texts_cypher(scope), pid=project_id, fqns=wanted, uid=caller_user_id, **scope.params(),
    )
    return {"entries": [
        {"fqn": str(row["fqn"]), "revision": str(row.get("revision") or "")} for row in visible if row.get("fqn")
    ]}


async def get_knowledge_batch(
    repo: Neo4jRepository,
    project_id: str,
    fqns: list[str],
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine | None,
) -> dict[str, Any]:
    """Entries by FQN, restricted to what this reader may see on ``line`` (BR-4.5b), each with the text it gets.

    An FQN the reader may not see simply does not come back — the same answer as
    an FQN that does not exist, and deliberately so: telling a caller that an
    entry exists but is hidden from them is itself a disclosure. Callers that act
    destructively on the result must therefore check that they got
    back every FQN they asked about before acting.

    ``line`` ``None`` — branch scope switched off — reads every branch and each entry's head; ``NO_LINE`` reads the
    default branch's view, as the listing does.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    wanted, scope = await _batch_ask(repo, project_id, [qualify_fqn(project_id, f) for f in fqns], line)
    if not wanted:
        return {"entries": []}
    rows = await repo.query(
        _knowledge_batch_cypher(scope), pid=project_id, fqns=wanted, uid=caller_user_id, **scope.params(),
    )
    entries: list[dict[str, Any]] = []
    for row in rows:
        # Neo4j stores these as JSON strings; every other read path parses them before
        # the caller sees them, and a raw string here would reach `knowledge_content_hash`
        # as a one-element list containing the whole JSON text.
        entry = dict(row)
        for key in ("tags", "affected_patterns", "author_ids"):
            entry[key] = _parse_tags(entry.get(key))
        entries.append(entry)
    return {"entries": entries}


#: How many anchors a delivered entry explains itself with.
#:
#: One is the common case and the useful one. The cap is here because an entry bound by a
#: dozen anchors would spend its whole title line listing them, and a reason nobody finishes
#: reading is not a reason — the point is recognition at a glance, not an audit trail.
MAX_DELIVERED_ANCHORS = 3


def _matched_by(row: dict[str, Any]) -> list[str]:
    """The anchors that put this entry in front of this reader, as names.

    Flattened because the projection returns one list per matching edge, deduplicated because
    several entities of the same file commonly match the same anchor, and ordered by first
    appearance so the anchor Neo4j matched first — the most specific one, in practice — leads.

    Entries linked before anchors were recorded on the edge return nothing, and that is the
    honest answer: 7 842 of 28 515 live edges predate the property. A delivery with no reason
    renders as it always has rather than inventing one.
    """
    seen: set[str] = set()
    names: list[str] = []
    for group in row.get("matched_by") or []:
        for raw in group or []:
            name = readable_anchor(str(raw))
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names[:MAX_DELIVERED_ANCHORS]


def _entry_summary(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "fqn": row.get("fqn", ""),
        "type": row.get("type", ""),
        "title": row.get("title", ""),
        "content": row.get("content", ""),
        "format": row.get("format", "markdown"),
        # The version of the body handed over (KC-0.1). What a reader holds is keyed by
        # `delivery_key(fqn, content_hash)` on both ends — the hook names what it showed whole,
        # `redelivery.without_held` matches what it is about to send — so an entry edited since
        # the reader saw it arrives again. Every delivery query projects it; left out of this
        # shaper, it reached no reader and both ends keyed every entry over the empty version.
        "content_hash": str(row.get("content_hash") or ""),
        # Which branches the entry lives on (ADR-061). Carried on EVERY read
        # path, not just the listing: an agent decides what to trust and what
        # to merge from these rows, and it cannot weigh an entry written on
        # somebody's feature branch against one on the default unless it is
        # told which it is holding. Empty means anchored to no branch — the
        # pre-branch shape, visible to everyone — not "unknown".
        "branches": sorted({str(b) for b in (row.get("branches") or []) if b}),
        # AF-134. Delivery surfaces read THIS shaper, so a contradiction that reaches
        # `list_knowledge` and not `brief_me_on` would be the same half-wired signal the
        # whole tier exists to remove.
        "contradictions": read_contradictions(row),
        # Why this arrived — see `KNOWLEDGE_MATCHED_BY_PROJECTION`. Shaped here, beside the
        # contradiction signal, for the same reason: every delivery surface reads this
        # function, and an address carried by one of them is an address nobody can rely on.
        "matched_by": _matched_by(row),
        # Whether this entry reached the reader ONLY because the work touched the file — no
        # author ever anchored it here. Shaped beside `matched_by` for the same reason and by
        # the same rule: every delivery surface reads this function, so a signal carried by one
        # of them is a signal nobody can rely on. Absent from the queries that do not compute
        # it (the listing, the briefing), where False is the truth — those rows are reached by
        # an author's anchor or by nothing.
        "touched_only": bool(row.get("touched_only")),
        # AF-232, and a signal that was computed on every delivery and read by nobody.
        #
        # `KNOWLEDGE_ASSEMBLY_PROJECTION` returns these on all three delivery queries, both
        # renderers ask for `assembled_from_count` — mcp-server's file render to print
        # `[ASSEMBLED xN]`, `mcp_server` to build the same badge — and this shaper, which
        # every delivery surface passes through, dropped them. So the badge could not appear
        # on either path, whatever the graph held. Found 2026-08-23 by listing what the
        # delivery queries return and asking which columns anything downstream actually gets;
        # it is the fifth signal of the day computed and discarded one hop before its reader.
        #
        # Latent rather than active on this install: nothing has been assembled here yet. The
        # cost of that is precisely that nobody would have noticed on the day it mattered —
        # the first assembly would have been handed over as though a person wrote
        # it, which is the one thing AF-232 exists to prevent.
        "assembled_at": str(row.get("assembled_at") or ""),
        "assembled_from_count": int(row.get("assembled_from_count") or 0),
        # How many entries were eligible before the limit chose — see
        # `KNOWLEDGE_CANDIDATES_PROJECTION`. A property of the delivery, repeated on each of
        # its rows, so that what the limit discarded is on the record and not merely gone.
        "candidates": int(row.get("candidates") or 0),
        # Another line's text this one conflicts with on the reader's line (ADR-233 BR-D5, BR-4.6c) — present only
        # when there is one, as the marks `claim_delivery.beside_entries` adds: the reader acts on it beside the body.
        **({"revision_conflict": conflict} if (conflict := str(row.get("revision_conflict") or "")) else {}),
    }


#: Columns the ranker reads that `_entry_summary` does not put on the wire.
#:
#: They exist to ORDER the delivery, not to be delivered: `anchor_breadth` is a property of
#: the whole project, and the two timestamps are the field this change exists to stop ranking
#: by. Adding them to the payload would mean declaring three more fields at every hop for
#: nobody to read.
_RANKING_ONLY_COLUMNS = ("created_at", "updated_at", "anchor_breadth")


def _briefing_summary(row: dict[str, Any]) -> dict[str, Any]:
    """`_entry_summary` plus the creation date the brief prints beside each entry.

    The one field the brief carries and context delivery does not, kept as a shaper rather
    than folded into `_entry_summary` so the context payload does not silently grow a
    column nothing on that path renders.
    """
    return {**_entry_summary(row), "created_at": _timestamp(row, "created_at") or ""}


def _ranked_delivery(
    rows: Sequence[Mapping[str, Any]],
    *,
    shape: Callable[[dict[str, Any]], dict[str, Any]] = _entry_summary,
) -> list[dict[str, Any]]:
    """Shape each row, then hand the SHAPED entries back in the ranker's order.

    The ordering used to live in Cypher (`ORDER BY k.updated_at DESC`) and now lives in
    `ai_council_shared.knowledge_ranking`, shared with the brief so the two paths cannot
    answer one question two ways. It has to happen here rather than in the renderer because
    both renderers assign tiers by POSITION: the first entries get bodies, the rest get
    quotes and names, so an unranked list hands the only full-body slot to whatever the
    driver returned first.

    **The ranking view is built BESIDE the payload, never out of it, and never returned.**
    The ranker needs four columns `_entry_summary` deliberately drops, so the obvious
    shortcut — rank the raw rows and shape the winners — would work, and the equally
    obvious one — return what the ranker sorted — would silently strip `matched_by`,
    `branches`, `assembled_at` and `candidates` from every delivery. Four fields have
    already died at this class of seam in this repository, three of them on this very
    payload, which is why the view carries a position and the position is what comes back.
    """
    entries = [shape(dict(r)) for r in rows]
    views = [
        {
            "position": index,
            "type": entry["type"],
            "touched_only": entry["touched_only"],
            "contradictions": entry["contradictions"],
            "content": entry["content"],
            **{column: row.get(column) for column in _RANKING_ONLY_COLUMNS},
        }
        for index, (row, entry) in enumerate(zip(rows, entries, strict=True))
    ]
    # Two tiers, ranked each within: the entries about what the reader asked for, then those only about
    # what holds it (`holder_only`, entity reads — ADR-186 amendment 2026-10-27). A path read never
    # projects the column, and every row stays in the first tier. `sorted` is stable, so the ranker's
    # order holds inside each tier.
    ranked = sorted(
        rank_knowledge_entries(views),
        key=lambda view: rows[int(view["position"])].get("holder_only") is True,
    )
    return [entries[int(view["position"])] for view in ranked]


async def _read_scope(
    repo: Neo4jRepository, project_id: str, line: visibility.ReaderLine, apply_branch_scope: bool,
) -> visibility.ReadScope:
    """One place that decides whether a read is narrowed.

    Off is the default and must stay the default until every reader is switched
    over together: visibility applied to some readers and not others lies
    selectively, which is worse than not applying it at all.
    """
    return await visibility.scope_for_read(
        repo, project_id=project_id, line=line, apply_branch_scope=apply_branch_scope,
    )


def _with_branch_scope(cypher: str, scope: visibility.ReadScope) -> str:
    """Splice the reader's condition into a delivery query: it sees the entry through one of its texts, and the
    text it gets is not a deletion on its line (`revision_select.text_seen`).

    The delivery queries are constants rather than builders, so the condition is appended to their ``WHERE``,
    before the cut to their limit (`queries.DELIVERY_CUT`) — the text is chosen after it. Kept in one helper so the
    delivery reads cannot drift: a filter applied to one path and not the other is exactly the selective lie the
    phase invariant forbids.
    """
    if not scope.filtered:
        return cypher
    head, cut, tail = cypher.partition(DELIVERY_CUT)
    return f"{head} AND {text_seen(scope)}{cut}{tail}"


async def get_knowledge_for_entity(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
) -> list[dict[str, Any]]:
    """Get knowledge entries that document a specific entity.

    ``apply_branch_scope`` narrows the answer to what a reader on ``line`` may
    see (ADR-061 §13); off by default while phase B2 is open, so an unswitched
    caller answers exactly as it does today.

    A file — its ``:File`` node or a module mapped to it — is documented by what is written
    about everything it defines as well (`_entity_speaks_for`, ADR-186); code inside a file, by what
    is written about its file too, after its own entries.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    scope = await _read_scope(repo, project_id, line, apply_branch_scope)
    speaks_for = await _entity_speaks_for(repo, project_id, fqn)
    rows = await repo.query(
        _with_branch_scope(KNOWLEDGE_FOR_ENTITY_CYPHER, scope),
        fqns=speaks_for.fqns, own=list(speaks_for.own),
        pid=project_id, uid=caller_user_id, **scope.params(),
    )
    return _ranked_delivery(rows)


async def _entity_speaks_for(repo: Neo4jRepository, project_id: str, fqn: str) -> EntityScope:
    """What an entity read asks about for ``fqn`` — `file_scope.entity_speaks_for`, on the base.

    The knowledge end is the base graph alone: an entry lives under the base ``project_id`` and
    carries its branch as an ``ANCHORED_IN`` edge, which ``_with_branch_scope`` reads.
    """
    # `file_scope` reads `TEXT_INDEX_HINT` from this module, so it is imported where it is used.
    from graph_service.domain.file_scope import (  # noqa: PLC0415 — avoid cycle at module load
        entity_speaks_for,
    )

    return await entity_speaks_for(repo, fqn, [project_id])


async def get_knowledge_for_briefing(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
) -> list[dict[str, Any]]:
    """Knowledge for ``brief_me_on`` — a broad set, ranked, for the caller to slice.

    Still deliberately NOT the same call as :func:`get_knowledge_for_entity`: the
    brief reads 50 candidates and carries ``created_at`` on every row, where
    context delivery reads 60 and does not. Collapsing the two would cut every
    brief to the context population in a payload missing a field it renders —
    checked before attempting it (2026-08-02).

    What they now share is the ORDER, and that is the change of 2026-09-08: the
    caller used to rank this list at the far end of the RPC, where three of the
    six ranking terms do not exist and therefore scored as constants. How MANY
    entries a brief carries is still the caller's decision; which entry matters
    here is not, and it is answered where the signals live.

    What they have always shared is the part that must never diverge: the
    visibility predicate and the draft filter, both applied here.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    scope = await _read_scope(repo, project_id, line, apply_branch_scope)
    speaks_for = await _entity_speaks_for(repo, project_id, fqn)
    rows = await repo.query(
        _with_branch_scope(KNOWLEDGE_FOR_BRIEFING_CYPHER, scope),
        fqns=speaks_for.fqns, own=list(speaks_for.own),
        pid=project_id, uid=caller_user_id, **scope.params(),
    )
    return _ranked_delivery(rows, shape=_briefing_summary)


async def knowledge_by_address(  # noqa: PLR0913 — the delivery read's own parameters
    repo: Neo4jRepository,
    project_id: str,
    fqns: list[str],
    addresses: Sequence[str],
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
    shape: Callable[[dict[str, Any]], dict[str, Any]] = _entry_summary,
) -> list[dict[str, Any]]:
    """The entries at ``addresses`` a reader of the code ``fqns`` may be delivered, shaped like the
    delivery that found the others (``shape``: `_entry_summary` for the hook, `_briefing_summary` for
    the brief), in the order asked. An address the reader may not see — another user's draft, a
    deleted, archived or provisional entry, one not on the reader's line — is simply absent.

    The read of a replacement that inherits a replaced entry's anchors (R-KR-25, `claim_delivery`).
    """
    wanted = list(dict.fromkeys(qualify_fqn(project_id, a) for a in addresses if a))
    if not wanted:
        return []
    scope = await _read_scope(repo, project_id, line, apply_branch_scope)
    rows = await repo.query(
        _with_branch_scope(INHERITED_KNOWLEDGE_CYPHER, scope),
        inherit=wanted, fqns=[qualify_fqn(project_id, f) for f in fqns], pid=project_id,
        uid=caller_user_id, **scope.params(),
    )
    found = {str(row["fqn"]): shape(dict(row)) for row in rows}
    return [found[fqn] for fqn in wanted if fqn in found]


def briefing_inherited_reader(  # noqa: PLR0913 — the brief read's own parameters
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
) -> Callable[[list[str]], Awaitable[list[dict[str, Any]]]]:
    """The read of the replacements a brief of ``fqn`` inherits (R-KR-25): `knowledge_by_address`
    measured against what the target speaks for, shaped like the brief's own rows."""

    async def read(addresses: list[str]) -> list[dict[str, Any]]:
        return await knowledge_by_address(
            repo, project_id, (await _entity_speaks_for(repo, project_id, qualify_fqn(project_id, fqn))).fqns,
            addresses, caller_user_id, line=line,
            apply_branch_scope=apply_branch_scope, shape=_briefing_summary,
        )

    return read


async def get_knowledge_for_entities(
    repo: Neo4jRepository,
    project_id: str,
    fqns: list[str],
    caller_user_id: str = "",
    *,
    line: visibility.ReaderLine = visibility.NO_LINE,
    apply_branch_scope: bool = False,
) -> list[dict[str, Any]]:
    """Get knowledge documenting ANY of the entities a file path speaks for.

    A path resolves to its code entity (when parsed) and always to its
    ``:File`` node; an entry attached to either one is about this file.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqns = [qualify_fqn(project_id, f) for f in fqns]
    if not fqns:
        return []
    scope = await _read_scope(repo, project_id, line, apply_branch_scope)
    rows = await repo.query(
        _with_branch_scope(KNOWLEDGE_FOR_ENTITIES_CYPHER, scope),
        fqns=fqns, pid=project_id, uid=caller_user_id, **scope.params(),
    )
    return _ranked_delivery(rows)
