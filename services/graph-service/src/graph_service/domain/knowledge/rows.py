"""How a knowledge entry is read off a graph row and found by its title, and how its tags are spelled.

`_entry_from_row` is the one shaper every reader of an entry goes through; `_find_entry_by_title_type`
is the upsert-by-title lookup and its candidates; tags are stored and searched in one spelling
(`tags_json`, `tag_needles`), and the respelling of tags stored before it runs at start
(`normalise_stored_tags`). Nothing here writes an entry — the writers live in
`graph_service.domain.knowledge.entries`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ai_council_shared.content_hash import knowledge_content_hash
from ai_council_shared.knowledge_source_key import source_keys
from ai_council_shared.requirements import REQUIREMENT_TAG, requirement_id_of

from graph_service.diagram_validation import STATE_UNVALIDATED
from graph_service.domain.held import HELD_REASON, held_props
from graph_service.domain.knowledge.defect_tags import StoredEntry
from graph_service.domain.knowledge.queries import _DRAFT_FILTER
from graph_service.domain.knowledge.revision_select import text_seen
from graph_service.domain.provenance import read_provenance
from graph_service.domain.provisional import (
    PROMOTED_AT,
    PROMOTED_FROM_HASH,
    PROVISIONAL_UNTIL,
    is_expired,
    upsert_admits_candidate,
)
from graph_service.domain.visibility import ReadScope, UnseenEntry, WriterLine
from graph_service.rows import integer, text

if TYPE_CHECKING:
    from graph_service.domain.knowledge.write_scope import SeenFrom
    from graph_service.repository import Neo4jRepository


def _knowledge_fqn(project_id: str, entry_type: str) -> str:
    """Build a unique knowledge entry FQN.

    Identity is a random UUID — deliberately NOT derived from the title.
    A title-slug key was the cause of silent data loss: non-ASCII titles
    (e.g. Cyrillic) slugified to an empty string, so every same-type entry
    collided on one FQN and the MERGE-based upsert clobbered the previous
    entry. UUID identity makes each entry independent; the title is just a
    mutable property. Re-store idempotency is handled explicitly by
    ``create_knowledge(upsert_by_title=True)``, not by the FQN.
    """
    return f"{project_id}::knowledge/{entry_type}/{uuid4().hex}"


# Find an existing entry by (title, type) for the upsert-by-title path.
# Prefers an entry the writer's line sees, then an active (non-deleted) one, then the most
# recently updated, so re-storing the same title updates the live entry rather than a stale
# soft-deleted copy.
#
# Returns SEVERAL candidates, not one (AF-147). A title is a key only inside one
# source, so the row to upsert into is the one whose source key matches the
# incoming entry's — and that is not necessarily the most recently updated. The
# cap is small because same-title entries are rare by construction; what matters
# is that "no row for MY source" and "no row at all" stop being the same answer.
#
# `seen` is the read's own condition on the entry (`_seen_through_any_text`) for a writer whose line narrows
# the search (BR-1.3), and `true` for one whose does not — never a second rule.
#
# Deliberate exception: a HELD entry counts as seen from every line. Its anchors are where its unmeasured writer's
# default parked it, not a claim about a line, and a write from an established line is how the system resolves it
# (HK-D25; `entries._write_over_found`). The line's own namesake still comes first (`line_seen`).
def _seen_through_any_text(scope: ReadScope) -> str:
    """Whether the line reads the entry at all — its head, or a revision of it (``revision_select.text_seen``).

    The head's anchors alone are not the answer: a line cut before the head moved reads the entry through a
    revision, and its namesake is ITS namesake — refusing it would write a duplicate beside it (BR-4.8a).
    """
    return text_seen(scope, deleted_too=True)


def _title_candidates_cypher(seen: str) -> str:
    return (
        "MATCH (k:KnowledgeEntry {project_id: $pid, type: $type, title: $title}) "
        f"WHERE {_DRAFT_FILTER} "
        f"WITH k, {seen} AS line_seen "
        f"WITH k, line_seen, (line_seen OR k.{HELD_REASON} IS NOT NULL) AS seen "
        "RETURN k.fqn AS fqn, k.deleted_at AS deleted_at, k.tags AS tags, "
        f"k.provenance_work_ref AS work_ref, seen AS seen, k.{HELD_REASON} AS {HELD_REASON}, "
        "[(k)-[:ANCHORED_IN]->(b:Branch) | b.name] AS branches, "
        # AF-111. The guard below lets an unslotted write onto a PROVISIONAL candidate, so
        # provisionality is now part of the decision and has to be projected. Adding it here
        # rather than re-reading the node keeps the lookup one query.
        f"k.{PROVISIONAL_UNTIL} AS {PROVISIONAL_UNTIL}, "
        # AF-385. Promotion is in place: it clears the stamp above and leaves the slot, so
        # provisionality alone cannot tell "this writer claimed the slot" from "this entry
        # inherited it from a draft". Without this key the guard refuses the reviewer's own
        # next edit and forks a duplicate.
        f"k.{PROMOTED_AT} AS {PROMOTED_AT} "
        "ORDER BY line_seen DESC, seen DESC, (k.deleted_at IS NULL) DESC, k.updated_at DESC "
        "LIMIT 10"
    )


#: The lookup for a writer whose line narrows nothing: every candidate is seen.
_FIND_BY_TITLE_TYPE_CYPHER = _title_candidates_cypher("true")


@dataclass(frozen=True)
class TitleAsk:
    """What an upsert by title looks for: the (title, type) key, who asks, and the write's source."""

    title: str
    entry_type: str
    #: The writer's identity, for the draft filter.
    uid: str = ""
    #: :func:`source_key` of the entry being written.
    incoming_source: str = ""


@dataclass(frozen=True)
class TitleRoad:
    """The terms of a store by title: where its search spans, and what version its caller read (HK-7.31)."""

    #: The term `found_by_title` searches by — `True` (the whole project) or the writer's line
    #: (`SeenFrom`, BR-1.3). A plain `bool` here would collapse the line and widen the search.
    search: bool | SeenFrom = True
    expected: str = ""


@dataclass(frozen=True)
class _TitleLookup:
    """What a (title, type) lookup found, and what it deliberately refused."""

    #: The entry to upsert into — empty when there is none for this source.
    fqn: str = ""
    was_deleted: bool = False
    #: The found entry's stored tags — what it keeps when the upsert sends none.
    tags: tuple[str, ...] = ()
    #: Set when entries with this title exist but belong to ANOTHER source. The
    #: caller creates a fresh entry and reports this, because silently upserting
    #: would destroy the other source's note (the 10599/10622 pair) and silently
    #: creating would leave the writer thinking it updated something.
    blocked_by_source: str = ""
    #: Same-titled entries the writer's line does not see (BR-1.3), left as they were. The
    #: caller creates a fresh entry on its own branch and names these, for the same reason.
    unseen: tuple[UnseenEntry, ...] = ()

    def stored(self, title: str) -> StoredEntry | None:
        """The found entry as the defect check reads it (its title is the one looked up); None when none was found."""
        return StoredEntry(title, self.tags) if self.fqn else None
    #: The line the search was made from, when it was narrowed to one: the write over the entry found is
    #: an edit from that line (BR-4.3).
    writer: WriterLine | None = None
    #: Why the entry found is held (HK-D25), or "": a write from an established line places it and lifts the hold.
    held: str = ""
    #: What version the caller read of this entry — the compare-and-set the write over it carries (HK-7.31).
    #: It rides on the lookup because that is the per-call value the write already holds, and the size ratchet
    #: refuses a sixteenth keyword on `_upsert_existing_entry`.
    expected: str = ""


async def _find_entry_by_title_type(
    repo: Neo4jRepository, project_id: str, ask: TitleAsk, scope: ReadScope | None = None,
) -> _TitleLookup:
    """The (title, type) entry this write owns, if any — see :class:`_TitleLookup`.

    ``scope`` is what the writer's line sees (`visibility.writer_scope`, BR-1.3): a candidate
    outside it is never taken, only named in ``unseen``. ``None`` — or a scope that narrows
    nothing — searches the whole project, as before the rule.

    Which candidates it may take is :func:`upsert_admits_candidate` and nothing here — the
    rule is stated once because AF-377's message reads it too, and two spellings of
    one idea drift while both look right in isolation.

    Since AF-111 an unslotted write also reaches a PROVISIONAL candidate whatever slot
    that draft claims. It is the owner's decision, and the residual is real: a machine
    draft written under one unit of work can now be overwritten by an ordinary note that
    happens to carry the same title and type. That was accepted against the alternative,
    which was a draft layer nothing could ever promote.

    AF-385 extends that to a PROMOTED candidate, and it is one decision rather than two:
    promotion is in place, so the reviewed entry keeps the slot it inherited and would
    otherwise refuse the reviewer's own next edit — forking a duplicate under the same title
    while reporting success. The residual is the same one, unchanged in size: both flags say
    "this candidate's slot did not come from this writer", read before and after the stamp
    that would otherwise imply it is cleared.
    """
    narrowed = scope if scope is not None and scope.filtered else None
    rows = await repo.query(
        _title_candidates_cypher(_seen_through_any_text(narrowed)) if narrowed else _FIND_BY_TITLE_TYPE_CYPHER,
        pid=project_id, title=ask.title, type=ask.entry_type, uid=ask.uid,
        **(narrowed.params() if narrowed else {}),
    )
    others: list[str] = []
    unseen: list[UnseenEntry] = []
    for row in rows:
        if row.get("seen") is False:
            unseen.append(UnseenEntry(str(row.get("fqn", "")), tuple(sorted(map(str, row.get("branches") or [])))))
            continue
        # The candidate's slot SET, not one key: an entry assembled out of
        # several ticket notes occupies all of their slots, and a later distillation of
        # any one of them has to find it rather than build a duplicate beside it.
        # Measured live: 12 entries carry several `ticket_id` tags, one carries 62.
        occupied = source_keys(_parse_tags(row.get("tags")), str(row.get("work_ref") or ""))
        if upsert_admits_candidate(
            ask.incoming_source,
            occupied,
            candidate_is_provisional=bool(row.get(PROVISIONAL_UNTIL)),
            # AF-385: promotion is in place, so a reviewed entry keeps the draft's slot. Without
            # this the reviewer's NEXT edit is refused by a slot they never claimed and forks a
            # duplicate under the same title.
            candidate_was_promoted=bool(row.get(PROMOTED_AT)),
        ):
            return _TitleLookup(
                fqn=str(row.get("fqn", "")),
                was_deleted=row.get("deleted_at") is not None,
                tags=tuple(_parse_tags(row.get("tags"))),
                held=str(row.get(HELD_REASON) or ""),
            )
        others.append(", ".join(sorted(occupied)) or "unslotted")
    return _TitleLookup(blocked_by_source=next(iter(others), ""), unseen=tuple(unseen))


def _parse_tags(val: object) -> list[str]:
    """Parse tags from a Neo4j property into the ``list[str]`` we promise.

    Every item is coerced: the return type says ``list[str]`` and the gateway
    types these fields the same way, so handing back a list of dicts (a shape a
    JSON property can perfectly well hold) fails the whole response instead of
    the one entry.
    """
    if isinstance(val, list):
        return [_item_text(item) for item in val if item is not None]
    if isinstance(val, str) and val:
        try:
            parsed = json.loads(val)
        except (json.JSONDecodeError, TypeError):
            return []
        if not isinstance(parsed, list):
            return []
        return [_item_text(item) for item in parsed if item is not None]
    return []


def _item_text(item: object) -> str:
    return item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)


def tags_json(tags: Iterable[str]) -> str:
    """The one stored form of an entry's tags: JSON, with every character written as itself.

    The node holds its tags as a single JSON string, and that string is SEARCHED AS TEXT — the
    listing's tag filter looks for the JSON-quoted tag inside it, `_word_elsewhere` lowercases it
    and looks for a word. So the stored form has to be the form a reader types. `json.dumps`
    defaults to `ensure_ascii=True`, which stored a Cyrillic tag as `\\u041f\\u041e…`: every tag
    outside ASCII existed, was printed by every reader, and could not be found by the tag filter
    (measured 2026-09-23, 17 of 3 426 live entries on the stand; a production report was the same
    surface). `former_titles`, the other JSON property read as text, was written this way from the
    start, for the same reason. Rows written before this are rewritten by `normalise_stored_tags`.
    """
    return json.dumps(list(tags), ensure_ascii=False)


#: Entries holding a requirement's number, the entry being written left out — live, deleted or a
#: draft, because a number is never reused (KC-2.13, R-KR-45). `STARTS WITH` narrows; the number is
#: decided by `requirement_id_of`, so R-KR-4 does not collide with R-KR-45. `is_draft` is decoded
#: here: the store holds the string 'true'. The project's entries are sought by their index — every
#: writer gives an entry its hash, so the word on `content_hash` cuts nothing; without it the planner
#: read the fqn index of every entry of the installation (76 665 store accesses on the stand, KR-51).
#:
#: Every text of an entry holds its number, not only the head: a revision any line wrote (ADR-233 BR-D4) — on a
#: branch the writer may not read, or one later deleted — so a number a branch gave an entry is not handed to
#: another entry on main and collides when the branch merges. The entry's own revisions are its own (``k.fqn <>
#: $fqn``). A revision's holder is answered with ``revision`` set, and its title is not read back: it is the text of
#: a line the writer may not see. Revisions are looked for under entries that ever recorded one (``revision_seq``,
#: set by the revision's own write): measured on the stand graph, 13 765 store accesses against 13 761 for the heads
#: alone, where a look under every entry cost 71 419.
REQUIREMENT_NUMBER_HOLDERS_CYPHER = """
// knowledge:requirement-number-holders
MATCH (k:KnowledgeEntry {project_id: $pid})
USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)
WHERE k.content_hash IS NOT NULL AND k.fqn <> $fqn AND k.title STARTS WITH $number
  AND any(needle IN $requirement_tag WHERE k.tags CONTAINS needle)
RETURN k.fqn AS fqn, k.title AS title, '' AS revision, k.title AS head_title, k.deleted_at AS deleted_at,
       coalesce(toLower(toString(k.is_draft)), '') = 'true' AS is_draft,
       coalesce(k.draft_owner_id, '') AS draft_owner_id
UNION ALL
MATCH (k:KnowledgeEntry {project_id: $pid})
USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)
WHERE k.content_hash IS NOT NULL AND k.fqn <> $fqn AND k.revision_seq IS NOT NULL
MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(k)
WHERE r.title STARTS WITH $number AND any(needle IN $requirement_tag WHERE r.tags CONTAINS needle)
RETURN k.fqn AS fqn, r.title AS title, r.fqn AS revision, k.title AS head_title, k.deleted_at AS deleted_at,
       coalesce(toLower(toString(k.is_draft)), '') = 'true' AS is_draft,
       coalesce(k.draft_owner_id, '') AS draft_owner_id
"""


async def _requirement_number_refusal(
    repo: Neo4jRepository, project_id: str, *, fqn: str, title: str, tags: Iterable[str], caller_user_id: str,
) -> dict[str, Any] | None:
    """The refusal of a requirement whose number another entry holds; None when it may be written.

    Only an entry tagged `requirement` whose title starts with a number is judged — anything else is
    not a requirement and may say whatever it likes. The holder is named for the writer to go and
    edit, unless it is somebody else's draft: that one is not the writer's to see, so it is said to
    exist and nothing more.
    """
    if REQUIREMENT_TAG not in set(tags):
        return None
    number = requirement_id_of(title)
    if not number:
        return None
    rows = await repo.query(
        REQUIREMENT_NUMBER_HOLDERS_CYPHER, pid=project_id, fqn=fqn, number=number,
        requirement_tag=tag_needles([REQUIREMENT_TAG]),
    )
    holder = next((row for row in rows if requirement_id_of(str(row.get("title") or "")) == number), None)
    if holder is None:
        return None
    hidden = holder.get("is_draft") is True and str(holder.get("draft_owner_id") or "") != caller_user_id
    whom = "an entry you cannot see (somebody's draft)" if hidden else _holder_named(holder)
    gone = " — deleted, and a requirement's number is not reused" if holder.get("deleted_at") else ""
    return {
        "error": (
            f"{number} is already the number of {whom}{gone}. Give this requirement a number no "
            "entry carries, or edit that entry instead."
        ),
        "already_exists": "requirement_number",
        "fqn": fqn,
        "held_by": "" if hidden else str(holder.get("fqn") or ""),
    }


def _holder_named(holder: Mapping[str, Any]) -> str:
    """The entry holding a number, as a refusal names it: a branch's revision by its entry's title, not its own."""
    if holder.get("revision"):
        return f"a branch's revision of «{holder.get('head_title')}» ({holder.get('fqn')})"
    return f"«{holder.get('title')}» ({holder.get('fqn')})"


def tag_needles(tags: Iterable[str]) -> list[str]:
    """What a stored tags string contains when it carries one of ``tags`` — the JSON-quoted tag.

    Both spellings of each: the stored one (`tags_json`), and the escaped one a row written before
    it still holds until `normalise_stored_tags` has rewritten it. An exact tag match that asked
    for one form would answer for part of the base only, and which part would depend on whether a
    startup pass had finished — a fact no reader can see. The quoting is JSON's own, so a tag
    carrying `"` or `\\` is found too; the old `'"' + tag + '"'` could never match one.
    """
    needles: list[str] = []
    for tag in tags:
        for form in (json.dumps(tag, ensure_ascii=False), json.dumps(tag)):
            if form not in needles:
                needles.append(form)
    return needles


def tag_substrings(query: str) -> list[str]:
    """What a stored tags string contains when one of its tags carries ``query`` (ADR-203).

    The Knowledge page's box searches "titles or tags", and a tag is matched by SUBSTRING there —
    `gzi` finds the tag `gzip`. The browser used to answer that half over the whole base it held;
    the base now stays on the server, so the server answers it.

    Lowercased, in both stored spellings like `tag_needles`. A query carrying `"` or `,` yields
    nothing: inside the stored JSON string those characters are the list's own punctuation, so a
    substring holding them would match ACROSS two tags rather than inside one.
    """
    needle = query.strip().lower()
    if not needle or '"' in needle or "," in needle:
        return []
    forms = [needle, json.dumps(needle)[1:-1]]
    return list(dict.fromkeys(forms))


#: Rows still holding a `\\u` escape in their tags — the only rows `normalise_stored_tags` can
#: change. `CONTAINS` on a literal, so the rest of the base is not even read.
LEGACY_TAGS_CYPHER = (
    "MATCH (k:KnowledgeEntry) WHERE k.tags CONTAINS '\\\\u' "
    "RETURN k.fqn AS fqn, k.project_id AS project_id, k.tags AS tags"
)

#: The rewrite. `updated_at` deliberately untouched: a change of spelling is not an edit, and the
#: listing orders by that stamp. `content_hash` is computed over the PARSED list
#: (`knowledge_content_hash`), so it describes the node before and after alike.
NORMALISE_TAGS_CYPHER = (
    "UNWIND $rows AS row "
    "MATCH (k:KnowledgeEntry {fqn: row.fqn, project_id: row.project_id}) "
    "SET k.tags = row.tags "
    "RETURN count(k) AS normalised"
)


async def normalise_stored_tags(repo: Neo4jRepository) -> int:
    """Rewrite tags stored in the escaped form into `tags_json`'s form; return how many changed.

    Lossless and idempotent: a row is written only when the respelled JSON differs, and it parses
    to the same list either way. Run on every start (graph-service's background pass), because a
    restored backup or an old writer can bring the escaped form back.

    What it does NOT do: repair a tags value that is not a JSON list — `_parse_tags` reads that as
    no tags, and a respelling here would turn an unreadable value into a readable empty one.
    """
    rows = await repo.query(LEGACY_TAGS_CYPHER)
    changed = []
    for row in rows:
        stored = row.get("tags")
        if not isinstance(stored, str):
            continue
        try:
            parsed = json.loads(stored)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(parsed, list):
            continue
        respelled = json.dumps(parsed, ensure_ascii=False)
        if respelled != stored:
            changed.append({"fqn": row["fqn"], "project_id": row["project_id"], "tags": respelled})
    if not changed:
        return 0
    result = await repo.query(NORMALISE_TAGS_CYPHER, rows=changed)
    return int(result[0].get("normalised") or 0) if result else 0


def _knowledge_hash_from_row(
    row: dict[str, Any],
    *,
    title: str | None = None,
    content: str | None = None,
    fmt: str | None = None,
    tags: list[str] | None = None,
    affected_patterns: list[str] | None = None,
) -> str:
    """Body hash of a stored entry with a partial update applied on top.

    The partial-update writers (``update_knowledge``, ``merge_knowledge``)
    build their SET clause field by field, so the post-update body exists only
    as *stored row + provided overrides*.  Hash that merged view: hashing the
    overrides alone would drop every field the caller left untouched and
    produce a hash that does not describe the node.
    """
    return knowledge_content_hash(
        entry_type=row.get("type", ""),
        title=title if title is not None else row.get("title", ""),
        content=content if content is not None else row.get("content", ""),
        fmt=fmt if fmt is not None else row.get("format", "markdown"),
        tags=tags if tags is not None else _parse_tags(row.get("tags")),
        affected_patterns=(
            affected_patterns
            if affected_patterns is not None
            else _parse_tags(row.get("affected_patterns"))
        ),
    )


#: Keys one delivered contradiction carries to every reader. Declared once so the row shaper,
#: the response models and the sentinel gate all name the same set.
CONTRADICTION_FIELDS = (
    "fqn", "title", "reason", "source", "since", "direction", "stale_reason",
)


def read_contradictions(row: dict[str, Any]) -> list[dict[str, Any]]:
    """The contradiction rows of a knowledge read, coerced into their declared contract.

    Total by construction, like `_entry_from_row` itself: Neo4j enforces nothing about
    property types, so a link written by an older build — or by hand — must degrade to a
    warning with empty fields rather than take the whole listing down with it. A row that is
    not a mapping is dropped; a row naming no sibling is dropped, because a warning that
    cannot say WHICH other entry disagrees is not actionable; and a row naming no stale end is
    dropped, because the only edge delivered is a declared supersession, which always names
    one — a row without it is a stray, and a notice that cannot say which side was replaced
    would ask the reader to settle what the author already settled.
    """
    out: list[dict[str, Any]] = []
    for raw in row.get("contradictions") or []:
        if not isinstance(raw, dict):
            continue
        fqn = str(raw.get("fqn") or "")
        direction = str(raw.get("direction") or "")
        if not fqn or direction not in ("this_is_stale", "sibling_is_stale"):
            continue
        out.append({
            "fqn": fqn,
            "title": str(raw.get("title") or ""),
            "reason": str(raw.get("reason") or ""),
            "source": str(raw.get("source") or ""),
            "since": str(raw.get("since") or ""),
            "direction": direction,
            "stale_reason": str(raw.get("stale_reason") or ""),
        })
    return out


def _timestamp(row: dict[str, Any], key: str) -> str | None:
    """An ISO timestamp column, kept nullable but never off-contract."""
    value = row.get(key)
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _text_read(row: dict[str, Any]) -> dict[str, Any]:
    """What a read that read the entry's text says about that text — each key present ONLY when the query asked
    for it: an unconditional "" would say "this entry has no hash" about entries that all have one (AF-82).

    ``content_hash`` (AF-82); ``revision`` and ``revision_conflict`` (ADR-233 BR-D5): which text the reader's line
    got — the revision's address, '' for the head — and the text of another line it conflicts with, '' for none.
    """
    fields = {"content_hash": text(row, "content_hash")} if "content_hash" in row else {}
    if "revision_conflict" in row:
        fields |= {"revision": text(row, "revision"), "revision_conflict": text(row, "revision_conflict")}
    return fields


def _entry_from_row(row: dict[str, Any], *, include_content: bool = False) -> dict[str, Any]:
    """Build entry dict from a Cypher result row."""
    entry: dict[str, Any] = {
        "fqn": text(row, "fqn"),
        "type": text(row, "type"),
        "title": text(row, "title"),
        "format": text(row, "format", "markdown"),
        "tags": _parse_tags(row.get("tags")),
        "author_ids": _parse_tags(row.get("author_ids")),
        "linked_count": integer(row, "linked_count"),
        # Nullable on the wire by design — the UI renders "unknown" for these.
        # Still coerced: the field is typed ``str | None``, so a stored value of
        # any other type would fail the whole list rather than itself.
        "created_at": _timestamp(row, "created_at"),
        "updated_at": _timestamp(row, "updated_at"),
        # Absent on every entry written before ADR-054 — those were never looked at,
        # which is exactly what "unvalidated" means. The backfill restamps them.
        "validation_state": text(row, "validation_state", STATE_UNVALIDATED),
        # AM-10.1 provenance. MEASURED MISSING 2026-08-14: the LIST cypher returned both columns
        # and this mapping dropped them, so every caller saw an entry with no provenance at all.
        # Exactly the trap the AM-11.4 comment below names, in AM-10.1's own field.
        **read_provenance(row), **held_props(row),
        # AM-3.3. Absent on a live entry; present means it was archived (reversibly —
        # `unarchive_knowledge`). Deliberately NOT folded into `deleted_at`: two
        # causes, two fields, so a reader can still tell them apart later.
        "archived_at": _timestamp(row, "archived_at"),
        "archived_by": text(row, "archived_by"),
        "archive_reason": text(row, "archive_reason"),
        **_text_read(row),
        # AF-232: what a reader needs to tell an entry somebody WROTE from one a merge
        # ASSEMBLED. Both halves travel, because "assembled" and "assembled out of how many,
        # when" are different amounts of information and the surfaces show different ones.
        # Mapped here and not per reader for the reason the comment above states about
        # provenance: a column the cypher returns and this mapping drops is invisible on
        # every surface at once.
        "assembled_at": text(row, "assembled_at"),
        "assembled_from_count": integer(row, "assembled_from_count"),
        # AM-6.1: empty on trusted knowledge, an ISO instant on a machine-written draft.
        # `provisional_expired` is decided HERE rather than by each reader, because the
        # rule that decides it (a missing or unparseable stamp keeps the entry visible)
        # lives in this service and a second implementation would drift from it — and would
        # drift in the direction of hiding drafts, which is a soft delete under another name.
        "provisional_until": text(row, "provisional_until"),
        "provisional_expired": is_expired(
            text(row, "provisional_until") or None, datetime.now(UTC),
        ),
        # AM-11.4: a procedure's applicability condition. Empty for every other type.
        # The cypher returning the column is not enough — the row-to-dict mapping is a
        # SEPARATE list, and a field missing here reaches the caller as None while the
        # query looks correct. That is the hop the live check caught.
        "applies_when": text(row, "applies_when"),
        # AF-134: entries this one is delivered as contradicting, with the judge's reason
        # and (when derivable) which side to trust less. Empty on a clean entry AND on a read
        # whose query does not collect them — which is why the projection is one spliced
        # constant rather than six hand-copied comprehensions.
        "contradictions": read_contradictions(row),
        # Branch names the entry is anchored on (ADR-061). Empty on a read that
        # does not collect them and on an entry not yet anchored — the screen
        # says "everywhere" for the latter, which is what an unanchored entry
        # effectively is while reads are unfiltered.
        "branches": sorted(
            str(b) for b in (row.get("branches") or []) if b
        ),
        # ``repo_id \t branch`` per anchor — the placement as an identity rather
        # than as a label: a branch name is not one across repositories (D19).
        "branch_keys": sorted(
            str(b) for b in (row.get("branch_keys") or []) if b
        ),
        # How many of those branches are NOT the base — i.e. branches whose code
        # lives in an overlay rather than in the base graph (ADR-061 B5.2).
        # Decided here because only the graph knows which branch is the base;
        # a reader would otherwise have to guess.
        "off_base_anchors": integer(row, "off_base_anchors"),
        # AF-36, and CONDITIONAL for the reason `content_hash` above is: the
        # listing query does not project the stamp, so an unconditional key here would tell
        # every reader of a LISTED entry "this was never promoted" — a claim about the entry,
        # produced by a query that never asked.
        **(
            {PROMOTED_AT: text(row, PROMOTED_AT), PROMOTED_FROM_HASH: text(row, PROMOTED_FROM_HASH)}
            if PROMOTED_AT in row
            else {}
        ),
    }
    if include_content:
        entry["content"] = text(row, "content")
        entry["affected_patterns"] = _parse_tags(row.get("affected_patterns"))
    deleted_at = _timestamp(row, "deleted_at")
    if deleted_at is not None:
        entry["deleted_at"] = deleted_at
        # Where the content went, when anything knows. Written by `_soft_delete_sources`
        # for merges from 2026-08-23; absent on an entry retired for any other reason and
        # on every earlier merge, where the journal recorded the target and the node did
        # not. Absent means "nobody recorded one", never "there is none".
        merged_into = str(row.get("merged_into") or "")
        if merged_into:
            entry["merged_into"] = merged_into
    # Draft fields
    is_draft = row.get("is_draft")
    if is_draft == "true":
        entry["is_draft"] = True
        entry["draft_owner_id"] = text(row, "draft_owner_id")
    return entry
