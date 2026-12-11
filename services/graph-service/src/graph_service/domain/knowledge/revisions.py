"""A revision of a knowledge entry: one line's text of it (ADR-233, BR-D3, BR-D4).

What records one: the edit road (``update_knowledge`` and the store by title over it), the lifecycle roads — a
deletion from another line, a restore, a merge, a supersession — in ``line_edits``, and the import of a 1.4 bundle.
What reads one: every reader of an entry's text takes the one choice of ``revision_select`` (BR-4.4). The branch
sweep carries a revision's anchors as it carries an entry's (``anchors.holds_a_text``), and a reading of the
writer's tree lands on the revision an edit from another line wrote when the hook names its address
(``uncommitted``, BR-4.3b-2).

The shape. ``(:KnowledgeRevision:Entity {fqn: <entry fqn>@<n>, …})-[:REVISION_OF]->(:KnowledgeEntry)``
plus ``ANCHORED_IN`` edges of the same shape an entry carries, so the one visibility rule
(``graph_service.domain.visibility``) decides who sees a revision exactly as it decides who sees an
entry. Title, body, format and tags are revisioned; the links to code stay on the entry (BR-D4). The
entry node keeps the head of its own line, so the read path of an unedited entry does not move.

Two sources, one writer (:func:`write_revision`), one node shape (``_CREATE_REVISION``):

- :class:`HeadText` — the entry's current text with the entry's own anchors copied, points included,
  the head's own ``based_on``, the reading of the writer's tree that text was written over, and its citation
  with its marks on the entry's ``TOUCHED`` links. An edit on
  the entry's own line records it before the head takes the new text (BR-D3), so a branch cut before the
  edit still has the text of its fork. It copies only
  while the head still carries the hash the caller judged; a head that moved meanwhile is not copied
  (``None``).
- :class:`LineText` — a text written on a line that is not the entry's own: anchored on the branches
  named, with ``based_on`` the hash(es) of the revision(s) it was edited from, or a tombstone when
  the line deletes the entry.

The number ``n`` comes from ``revision_seq`` on the entry, incremented in the statement that creates
the revision: a ``SET`` that reads the property it writes takes the entry's write lock before the
read, so two revisions of one entry written at once get two numbers.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import base_entity_mark

from graph_service.domain.anchors import ANCHORED_IN
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.knowledge.revision_select import HEAD_TEXT_SUFFIX
from graph_service.domain.knowledge.rows import tags_json
from graph_service.domain.provenance import CITATION_PROPERTIES
from graph_service.domain.uncommitted import READING_PROPERTIES

if TYPE_CHECKING:
    from graph_service.repository import GraphTransaction, Neo4jRepository

REVISION_LABEL = "KnowledgeRevision"
REVISION_OF = "REVISION_OF"


@dataclass(frozen=True)
class RevisionAnchor:
    """Where on a line a revision stands: the branch node and the ``ANCHORED_IN`` properties it carries."""

    branch_fqn: str
    properties: Mapping[str, Any]


@dataclass(frozen=True)
class HeadText:
    """The entry's current text, recorded before an edit on its own line replaces it.

    ``expected_hash`` is the head's ``content_hash`` the caller read and judged: nothing is copied
    when the head carries another.
    """

    expected_hash: str


@dataclass(frozen=True)
class LineText:
    """A text written on another line than the entry's own, or a tombstone for that line.

    A tombstone carries no text: ``title``, ``content``, ``fmt``, ``tags`` and ``content_hash`` are
    left empty for it. ``merged_into`` is the entry a tombstone's line says covers this one (the
    ``superseded_by`` of its deletion), kept on the tombstone: the entry's own ``merged_into`` is every line's.
    ``cited_from`` is the text whose citation it keeps (BR-4.3c-2b-3) — the address of the revision the line saw,
    ``""`` for the head — as an edit that cites nothing has never cleared a citation; ``None`` keeps none.
    """

    anchors: tuple[RevisionAnchor, ...]
    based_on: tuple[str, ...]
    title: str = ""
    content: str = ""
    fmt: str = ""
    tags: tuple[str, ...] = ()
    content_hash: str = ""
    author_ids: tuple[str, ...] = ()
    tombstone: bool = False
    merged_into: str = ""
    cited_from: str | None = None


@dataclass(frozen=True)
class RecordedRevision:
    """What the store says it wrote: the revision's address and number, and how many anchors it holds."""

    fqn: str
    revision: int
    anchored: int


class RevisionNotWrittenError(RuntimeError):
    """A revision the store would not write whole: a branch it was to stand on is not in the graph.

    Raised inside the write's transaction, so nothing of it stays: a revision on fewer lines than its
    writer named would be visible where nobody meant it to be, or nowhere.
    """


def revision_fqn(entry_fqn: str, revision: int) -> str:
    """The address of revision ``revision`` of ``entry_fqn`` — what ``_CREATE_REVISION`` writes."""
    return f"{entry_fqn}@{revision}"


def is_revision_address(fqn: str) -> bool:
    """Whether ``fqn`` is spelled as :func:`revision_fqn` spells one — ``<entry>@<n>``. An entry's own address never
    carries ``@``."""
    entry, at, number = fqn.rpartition("@")
    return bool(entry and at and number.isdigit())


def head_text_address(entry_fqn: str) -> str:
    """The address of ``entry_fqn``'s head text — the text on the entry's own node, whichever text a line reads.

    The entry's own address cannot name it: read from a line, it gives the text that line reads. A conflict whose rival
    is the head names it by this address (``revision_select``), so a reader and a review read the other text, not the
    winner a second time. It names whatever the head holds when read: the head is edited in place of its own line, so
    one who must know it is the text they weighed compares its ``content_hash``.
    """
    return f"{entry_fqn}{HEAD_TEXT_SUFFIX}"


def is_head_text_address(fqn: str) -> bool:
    """Whether ``fqn`` is spelled as :func:`head_text_address` spells one."""
    return fqn.endswith(HEAD_TEXT_SUFFIX) and len(fqn) > len(HEAD_TEXT_SUFFIX)


def entry_of_text_address(fqn: str) -> str:
    """The entry a text's address names — a revision's or the head's; ``fqn`` itself when it is neither."""
    return fqn.rpartition("@")[0] if is_revision_address(fqn) or is_head_text_address(fqn) else fqn


#: Takes the entry's write lock before anything of it is read: Neo4j's lost-update idiom ("Concurrent data
#: access", operations manual). The lock is held to the end of the transaction, so the property goes in the
#: same breath and nothing is left on the node when a later clause filters the row out. Without it two
#: revisions written at once deadlock on the entry (measured 2026-12-04, 12 writers: 2 to 6 committed).
_LOCK_ENTRY = "SET entry._LOCK_ = true REMOVE entry._LOCK_ WITH entry "

#: The revision node and its edge to the entry, spelled once for both sources. Expects ``entry`` (the
#: entry, matched in its project and locked) and ``src`` (a map of the text) in scope; leaves ``entry``,
#: ``rev`` and ``n`` in scope.
#: bare-write: a fragment never run alone — spliced into HEAD_REVISION_CYPHER and LINE_REVISION_CYPHER,
#: whose block names REVISION_LABEL
_CREATE_REVISION = (
    "SET entry.revision_seq = coalesce(entry.revision_seq, 0) + 1 "
    "WITH entry, src, entry.revision_seq AS n "
    f"CREATE (rev:{REVISION_LABEL}:Entity {{fqn: entry.fqn + '@' + toString(n)}}) "
    "SET rev.entry_fqn = entry.fqn, rev.project_id = entry.project_id, rev.revision = n, "
    "rev.title = src.title, rev.content = src.content, rev.format = src.format, rev.tags = src.tags, "
    "rev.content_hash = src.content_hash, rev.author_ids = src.author_ids, rev.based_on = src.based_on, "
    "rev.tombstone = src.tombstone, rev.merged_into = src.merged_into, rev.created_at = $now "
    f"{base_entity_mark('rev')}"
    f"CREATE (rev)-[:{REVISION_OF}]->(entry) "
)

#: The reading of the writer's tree the head's text was written over goes with that text: the sweep settles the copied
#: anchors that have no point yet by it (``anchor_points``), and the edit that follows leaves the head without one.
_KEEPS_THE_READING = ", ".join(f"rev.{name} = entry.{name}" for name in READING_PROPERTIES)

#: So does the citation of that text (BR-4.3c-2b-3), and the copy joins the head's marks on the entry's TOUCHED
#: links (``provenance_links.LINK_TOUCHED_CYPHER``): the files the prior text rested on are the copy's too. The head
#: keeps its citation — an edit that cites nothing has never cleared one — so the next citation of either text
#: replaces that text's marks alone.
_KEEPS_THE_CITATION = ", ".join(f"rev.{name} = entry.{name}" for name in CITATION_PROPERTIES)


def _joins_the_marks_of(cited: str) -> str:
    """Cypher: ``rev`` joins the marks of the text bound to ``cited`` on the TOUCHED links of ``entry`` — an edge
    without marks, written before them, is the head's."""
    return (
        f"MATCH (entry)-[touched:TOUCHED]->() WHERE {cited}.fqn IN coalesce(touched.texts, [entry.fqn]) "
        "SET touched.texts = coalesce(touched.texts, [entry.fqn]) + rev.fqn "
    )


_JOINS_THE_HEAD_S_MARKS = f"CALL (entry, rev) {{ {_joins_the_marks_of('entry')}}} "

HEAD_REVISION_CYPHER = (
    "// knowledge-revisions:head\n"
    "MATCH (entry:KnowledgeEntry {fqn: $entry_fqn, project_id: $pid}) "
    f"{_LOCK_ENTRY}"
    "WHERE entry.content_hash = $expected_hash "
    "WITH entry, {title: entry.title, content: entry.content, format: entry.format, tags: entry.tags, "
    "content_hash: entry.content_hash, author_ids: entry.author_ids, based_on: coalesce(entry.based_on, '[]'), "
    "tombstone: 'false', merged_into: entry.merged_into} AS src "
    f"{_CREATE_REVISION}"
    "WITH entry, rev, n "
    "CALL (entry, rev) { "
    f"  MATCH (entry)-[held:{ANCHORED_IN}]->(line:Branch) "
    f"  CREATE (rev)-[copy:{ANCHORED_IN}]->(line) SET copy = properties(held) "
    "  RETURN count(copy) AS anchored "
    "} "
    f"SET {_KEEPS_THE_READING}, {_KEEPS_THE_CITATION} "
    "WITH entry, rev, n, anchored "
    f"{_JOINS_THE_HEAD_S_MARKS}"
    "RETURN rev.fqn AS fqn, n AS revision, anchored"
)

LINE_REVISION_CYPHER = (
    "// knowledge-revisions:line\n"
    "MATCH (entry:KnowledgeEntry {fqn: $entry_fqn, project_id: $pid}) "
    f"{_LOCK_ENTRY}"
    "WITH entry, $text AS src "
    f"{_CREATE_REVISION}"
    "WITH entry, rev, n "
    "CALL (rev) { "
    "  UNWIND $anchors AS wanted "
    "  MATCH (line:Branch {fqn: wanted.branch_fqn}) "
    f"  CREATE (rev)-[placed:{ANCHORED_IN}]->(line) SET placed = wanted.properties "
    "  RETURN count(placed) AS anchored "
    "} "
    # The citation of the text the line saw, when one is named — a revision of this entry, or the head itself —
    # and that text's marks on the entry's TOUCHED links.
    "CALL (entry, rev) { "
    "  OPTIONAL MATCH (seen:KnowledgeRevision {fqn: $cited_from})-[:REVISION_OF]->(entry) "
    "  WITH entry, rev, coalesce(seen, CASE WHEN $cited_from = '' THEN entry END) AS cited "
    "  WHERE cited IS NOT NULL "
    f"  SET {_KEEPS_THE_CITATION.replace('entry.', 'cited.')} "
    "  WITH entry, rev, cited "
    f"  {_joins_the_marks_of('cited')}"
    "} "
    "RETURN rev.fqn AS fqn, n AS revision, anchored"
)


def _line_params(text: LineText) -> dict[str, Any]:
    if not text.anchors:
        msg = (
            "a revision of a line names the branch it stands on: with no anchor the visibility rule "
            "reads it as bound to no branch, which every reader sees"
        )
        raise ValueError(msg)
    if text.tombstone and (text.title or text.content or text.content_hash):
        msg = "a tombstone carries no text"
        raise ValueError(msg)
    if text.merged_into and not text.tombstone:
        msg = "only a deletion names the entry that covers this one"
        raise ValueError(msg)
    if text.tombstone and text.cited_from is not None:
        msg = "a tombstone rests on no files"
        raise ValueError(msg)
    return {
        "cited_from": text.cited_from,
        "text": {
            "title": text.title, "content": text.content, "format": text.fmt,
            "tags": tags_json(list(text.tags)), "content_hash": text.content_hash,
            "author_ids": json.dumps(list(text.author_ids)), "tombstone": json.dumps(text.tombstone),
            "based_on": json.dumps(list(text.based_on)), "merged_into": text.merged_into or None,
        },
        "anchors": [
            {"branch_fqn": anchor.branch_fqn, "properties": dict(anchor.properties)} for anchor in text.anchors
        ],
    }


async def write_revision(
    repo: Neo4jRepository, *, project_id: str, entry_fqn: str, source: HeadText | LineText,
) -> RecordedRevision | None:
    """Record one revision of ``entry_fqn`` in a transaction of its own, whole or not at all.

    Returns what the store wrote, or ``None`` when there was nothing to record it from: no such entry
    in the project, or (``HeadText``) a head that no longer carries the hash the caller judged — a
    race the caller resolves by reading again. Raises :class:`RevisionNotWrittenError` when a branch of a
    ``LineText`` is not in the graph; the transaction then rolls back and the counter with it.
    """
    entry_fqn = qualify_fqn(project_id, entry_fqn)
    async with repo.write_transaction(REVISION_LABEL) as tx:
        return await record_revision(tx, project_id=project_id, entry_fqn=entry_fqn, source=source)


async def record_revision(
    tx: GraphTransaction, *, project_id: str, entry_fqn: str, source: HeadText | LineText,
) -> RecordedRevision | None:
    """:func:`write_revision` inside the caller's transaction ``tx`` — for an edit that must copy the head and
    replace it in one breath (BR-D3): the copy takes the entry's write lock, held until ``tx`` ends.

    Raises :class:`RevisionNotWrittenError` like :func:`write_revision`; the caller lets it end ``tx``.
    """
    entry_fqn = qualify_fqn(project_id, entry_fqn)
    params: dict[str, Any] = {"entry_fqn": entry_fqn, "pid": project_id, "now": datetime.now(UTC).isoformat()}
    if isinstance(source, HeadText):
        rows = await tx.query(HEAD_REVISION_CYPHER, expected_hash=source.expected_hash, **params)
    else:
        rows = await tx.query(LINE_REVISION_CYPHER, **params, **_line_params(source))
    if not rows:
        return None
    row = rows[0]
    anchored = int(row["anchored"])
    if isinstance(source, LineText) and anchored != len(source.anchors):
        named = sorted(anchor.branch_fqn for anchor in source.anchors)
        msg = (
            f"revision {row['fqn']} would stand on {anchored} of the {len(named)} branches named "
            f"({', '.join(named)}): a branch is not in the graph — the sweep that observes it writes it"
        )
        raise RevisionNotWrittenError(msg)
    return RecordedRevision(fqn=str(row["fqn"]), revision=int(row["revision"]), anchored=anchored)
