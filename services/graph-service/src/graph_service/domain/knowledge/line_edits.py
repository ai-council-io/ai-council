"""An edit of an existing entry, recorded on the writer's line (ADR-233 BR-D3, BR-D4; BR-4.3).

What this does NOT do yet:
- Only the edit road asks it — ``update_knowledge``, and the store by title, which writes through it — the
  merge (``merge``), the deletion and restore of an entry from another line (``lifecycle``), and the approval,
  archive and supersession, which are refused from a line the head is not on (:func:`unless_on_the_head_s_line`);
  a machine draft is promoted only by a write its head takes (:func:`head_takes_the_write`). Provenance and import
  still change the head in place (BR-4.3c-2b-3, BR-4.3d).
- A deletion on the entry's own line is the head's ``deleted_at``, as before revisions: every line loses the entry,
  a branch cut before the deletion included (a tombstone at the head's own observation would lose to the head,
  ``revision_select``).
- The links to code (``affected_patterns``, ``DOCUMENTS``) and ``applies_when`` stay the entry's (BR-D4): an edit
  from another line ADDS the patterns it names and never removes one, and its ``applies_when`` is the entry's.
- A writer whose branch the graph does not know reads the default lines (``visibility.read_scope``), so its edit
  is recorded as theirs. An entry anchored on no branch is everyone's, and an edit of it changes its head.

The writer's line decides the shape, by where the head stands for it:

- **The head stands on a line of the writer's own** (distance 0 on its ``BRANCHED_FROM`` chain) **or on none**:
  the head takes the edit (BR-D3). Its text before is kept as a revision first, with every anchor and point the
  head had and the reading of the tree that text was written over (``revisions.HeadText``), in the same
  transaction and under the same lock. The head is left without a reading. Then the head's anchors on
  the writer's own lines are written anew (no point, so the sweep places it at the edit's observation), its
  anchors on OTHER lines are taken off — those lines keep the text they had, through the revision — and the head
  records the hash(es) it was edited from (``based_on``: the text the writer sees, and the text of another line it
  conflicts with, when it does — BR-D5).
- **Otherwise**: a revision of the writer's own lines (``revisions.LineText``), based on the text the writer sees;
  the head is not touched.

Which text the writer sees is the one choice every reader makes (``revision_select.SELECTED_TEXT`` under the
writer's scope), so ``expected_content_hash`` is compared with that text, not with the head.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from graph_service.domain import visibility
from graph_service.domain.anchors import ANCHOR_PENDING, ANCHORED_IN, written_stamp
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.knowledge import revisions
from graph_service.domain.knowledge.project_scope import project_knowledge
from graph_service.domain.knowledge.promotion import (
    DRAFT_LABEL,
    HeadEditNotWrittenError,
    _promote_if_provisional,
)
from graph_service.domain.knowledge.queries import KNOWLEDGE_ASSEMBLY_PROJECTION
from graph_service.domain.knowledge.revision_select import SELECTED_TEXT, text_address
from graph_service.domain.knowledge.rows import _parse_tags
from graph_service.domain.uncommitted import READING_PROPERTIES

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

#: What the writer's line sees of entry ``$fqn``: the text it gets, the hash of the text of another line that one
#: conflicts with (``null`` for none, BR-D5), whether the head stands on one of the writer's own lines (or on none),
#: and those lines as a revision is anchored on them. The rival is named by its address — the head's is ``<entry>@head``
#: (``revision_select.text_address``).
#: Project knowledge takes the head-only edit path shared with writes that carry no writer line.
SEEN_BY_THE_WRITER_CYPHER = (
    "// knowledge-edits:seen-by-the-writer\n"
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    f"WITH k WHERE NOT {project_knowledge()} WITH k, {SELECTED_TEXT} AS text "
    "RETURN text, "
    "head([rival IN [k] + [(other:KnowledgeRevision)-[:REVISION_OF]->(k) | other] "
    f"WHERE text.conflict <> '' AND {text_address('rival')} = text.conflict | rival.content_hash]) AS conflict_hash, "
    "NOT EXISTS { MATCH (k)-[:ANCHORED_IN]->(:Branch) } "
    "OR EXISTS { MATCH (k)-[:ANCHORED_IN]->(mine:Branch) WHERE mine.fqn IN $own_fqns } AS head_on_own_line, "
    "COLLECT { MATCH (mine:Branch) WHERE mine.fqn IN $own_fqns "
    "RETURN {fqn: mine.fqn, incarnation: coalesce(mine.incarnation, '1'), tip_seq: coalesce(mine.tip_seq, 0)} "
    "} AS own_lines"
)

#: The head's anchors after an edit on its own line, spliced after the edit's ``SET`` with ``k`` in scope: on the
#: writer's own lines written anew (the point of the text they now hold is not yet known), on other lines taken off.
HEAD_ANCHORS_AFTER_AN_EDIT = (
    "WITH k CALL (k) { "
    f"MATCH (k)-[a:{ANCHORED_IN}]->(b:Branch) WHERE b.fqn IN $own_fqns "
    "SET a.point_seq = null, a.point_sha = null, a.written_seq = coalesce(b.tip_seq, 0), a.written_at = $now "
    "RETURN count(a) AS renewed } "
    "CALL (k) { "
    f"MATCH (k)-[a:{ANCHORED_IN}]->(b:Branch) WHERE NOT b.fqn IN $own_fqns DELETE a "
    "RETURN count(*) AS left_to_the_revision } "
    "WITH k "
)

#: What an edit of the head reads back of the head it has just written, in the statement that wrote it.
EDITED_HEAD_ROW = (
    "k.fqn AS fqn, k.type AS type, k.title AS title, k.format AS format, k.tags AS tags, "
    # The hash the node holds after this SET — the caller's next guarded write sends it as
    # `expected_content_hash`.
    "k.content_hash AS content_hash, "
    # The SAME constant every READ path splices in. An update echoes the entry's title, so by
    # AF-232 it owes the reader the fact that a merge built it — and a second spelling of the
    # projection here is how the two would drift.
    f"{KNOWLEDGE_ASSEMBLY_PROJECTION}"
)

#: The reading of the writer's tree the head carried described its text before — kept with the revision of it — so
#: the new text starts with none: the sweep places it by the writer's next reading, or as a write without one.
_STARTS_WITHOUT_A_READING = ", ".join(f"k.{name} = null" for name in READING_PROPERTIES)

#: The head takes an edit on its own line, while it still holds the hash it was read with (``$head_hash``) —
#: the text just copied into a revision in the same transaction.
HEAD_EDIT_ON_ITS_OWN_LINE_CYPHER = (
    "// knowledge-edits:head-on-its-own-line\n"
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) WHERE k.content_hash = $head_hash "
    "SET k += $assigned, k.updated_at = datetime(), k.based_on = $based_on "
    f"SET {_STARTS_WITHOUT_A_READING} "
    f"{HEAD_ANCHORS_AFTER_AN_EDIT}"
    f"RETURN {EDITED_HEAD_ROW}"
)

#: One piece of an edit's ``SET`` list, as ``entries._update_assignments`` spells it.
_ASSIGNMENT = re.compile(r"k\.(\w+) = \$(\w+)")
_STAMP = "k.updated_at = datetime()"


@dataclass(frozen=True)
class WriterView:
    """What a writer's line sees of an entry, and where its edit goes."""

    #: The text the writer gets: ``SELECTED_TEXT``'s map (``revision`` '' for the head).
    text: Mapping[str, Any]
    #: The head stands on one of the writer's own lines, or on no line at all: the head takes the edit.
    head_on_own_line: bool
    #: The writer's own lines (distance 0): ``{fqn, incarnation, tip_seq}`` each.
    own_lines: tuple[Mapping[str, Any], ...]
    line: visibility.WriterLine
    #: The hash of the text of another line the one the writer sees conflicts with (BR-D5); '' for none.
    conflict_hash: str = ""

    @property
    def deleted(self) -> bool:
        """The writer's line sees no text of the entry, or sees its deletion (a tombstone of the line's)."""
        return not self.text or self.text.get("tombstone") is True

    @property
    def own_fqns(self) -> list[str]:
        return [str(line["fqn"]) for line in self.own_lines]

    @property
    def seen_hash(self) -> str:
        return str(self.text.get("content_hash") or "")

    @property
    def based_on(self) -> tuple[str, ...]:
        """What an edit from this view is made from: the text the writer sees and, when that text is in conflict
        with another line's (BR-D5), that one too — the writer was told of it, and an edit based on both ends the
        conflict. A deletion is based on the text seen alone (:func:`tombstone`): a restore brings that one back."""
        return tuple(h for h in (self.seen_hash, self.conflict_hash) if h)

    def as_stored(self, head: Mapping[str, Any]) -> dict[str, Any]:
        """``head``'s row with the text the writer sees in place of the head's: what the edit is composed onto."""
        return {
            **head,
            "title": self.text.get("title"), "content": self.text.get("content"), "format": self.text.get("format"),
            "tags": self.text.get("tags"), "content_hash": self.seen_hash,
        }


async def writer_view(
    repo: Neo4jRepository, project_id: str, fqn: str, line: visibility.WriterLine,
) -> WriterView | None:
    """What ``line`` sees of ``fqn``, or ``None`` when the edit has no line to be recorded on.

    ``None``: the writer reads no line (a project with no branch graph, an unfiltered scope), the scope names no line
    of its own, or there is no such entry. The caller then edits the head as before. A view whose ``text`` is empty
    means the writer sees no text of the entry — it is deleted on the writer's line.
    """
    fqn = qualify_fqn(project_id, fqn)
    scope = await visibility.writer_scope(repo, project_id=project_id, line=line)
    own = [chain.fqn for chain in scope.chain if chain.hops == 0]
    if scope.kind != visibility.SCOPE_LINES or not own:
        return None
    rows = await repo.query(SEEN_BY_THE_WRITER_CYPHER, fqn=fqn, pid=project_id, own_fqns=own, **scope.params())
    if not rows:
        return None
    row = rows[0]
    return WriterView(
        text=row.get("text") or {}, head_on_own_line=bool(row.get("head_on_own_line")),
        own_lines=tuple(row.get("own_lines") or ()), line=line, conflict_hash=str(row.get("conflict_hash") or ""),
    )


@dataclass(frozen=True)
class EditBasis:
    """What an edit is made over: the head as read, where the writer's line records the edit, and why it may not."""

    head: Mapping[str, Any]
    #: ``None``: the edit changes the head, as every edit did before revisions.
    view: WriterView | None = None
    refusal: dict[str, Any] | None = None

    @property
    def stored(self) -> dict[str, Any]:
        """The text the edit is composed onto and its hash compared with: the writer's view of it, or the head."""
        return self.view.as_stored(self.head) if self.view is not None else dict(self.head)

    @property
    def head_takes_it(self) -> bool:
        """The edit lands on the head (:func:`head_takes_the_write`), not on a revision of the writer's line."""
        return self.view is None or self.view.head_on_own_line


async def line_view(
    repo: Neo4jRepository, project_id: str, fqn: str, writer: visibility.WriterLine | None,
) -> WriterView | None:
    """:func:`writer_view` for a writer that states its line; ``None`` for a writer that names none (the rule is
    off, or the road has no tree) — with no line to record the write on, it changes the head, as every write did
    before revisions."""
    if writer is None:
        return None
    return await writer_view(repo, project_id, qualify_fqn(project_id, fqn), writer)


#: How long the head's body is: the text an edit with no line to record it on replaces.
_HEAD_LENGTH_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) RETURN size(coalesce(k.content, '')) AS length"
)


async def seen_length(
    repo: Neo4jRepository, project_id: str, fqn: str, writer: visibility.WriterLine | None,
) -> int:
    """How long the body of ``fqn`` is as ``writer``'s line sees it — the text an edit from that line replaces; the
    head's, when the edit has no line to be recorded on (:func:`line_view`). 0 when there is no such entry."""
    fqn = qualify_fqn(project_id, fqn)
    view = await line_view(repo, project_id, fqn, writer)
    if view is not None:
        return len(str(view.text.get("content") or ""))
    rows = await repo.query(_HEAD_LENGTH_CYPHER, fqn=fqn, pid=project_id)
    return int((rows[0].get("length") if rows else 0) or 0)


def draft_of_another_line(fqn: str) -> dict[str, Any]:
    """The refusal of a write to a draft from a line it is not on: a draft keeps no revisions (BR-D4)."""
    return {
        "error": (
            "A draft lives on the branch it was written on and keeps no revisions: edit it from that branch, "
            "or publish it first"
        ),
        "fqn": fqn, "precondition": "draft_of_another_line",
    }


async def head_takes_the_write(
    repo: Neo4jRepository, project_id: str, fqn: str, writer: visibility.WriterLine | None,
) -> bool:
    """Whether a write by ``fqn`` from ``writer``'s line lands on the head: there is no line to record it on
    (:func:`line_view`), or the head stands on one of the writer's own lines (or on none)."""
    view = await line_view(repo, project_id, qualify_fqn(project_id, fqn), writer)
    return view is None or view.head_on_own_line


async def unless_on_the_head_s_line(
    repo: Neo4jRepository, project_id: str, fqn: str, writer: visibility.WriterLine | None,
    refusal: dict[str, Any],
) -> dict[str, Any] | None:
    """``refusal`` when the writer's line is not one the head stands on, while edits are revisions; else ``None``.

    For a write that changes the entry for every line it is on and has no revision to record it on — an approval
    publishes a draft, an archive stops delivery, a supersession marks both entries: made from another line, it would
    reach lines that never made it.
    """
    return None if await head_takes_the_write(repo, project_id, qualify_fqn(project_id, fqn), writer) else refusal


async def edit_basis(
    repo: Neo4jRepository, project_id: str, fqn: str, head: Mapping[str, Any], writer: visibility.WriterLine | None,
) -> EditBasis:
    """Where an edit of ``fqn`` (its head read as ``head``) is recorded, while edits are revisions; else on the head.

    A draft keeps no revisions (BR-D4): edited from its own line its head takes the edit as before, from another
    line the edit is refused. A writer that sees no text of the entry — it is deleted on that line — is refused.
    """
    fqn = qualify_fqn(project_id, fqn)
    view = await line_view(repo, project_id, fqn, writer)
    if view is None:
        return EditBasis(head)
    if view.deleted:
        return EditBasis(head, refusal={
            "error": "This entry is deleted on your branch — restore it there before editing it", "fqn": fqn,
            "precondition": "deleted",
        })
    if str(head.get("is_draft")).lower() == "true":
        return EditBasis(head) if view.head_on_own_line else EditBasis(head, refusal=draft_of_another_line(fqn))
    return EditBasis(head, view)


def kept_patterns(basis: EditBasis, patterns: list[str] | None) -> list[str] | None:
    """The patterns an edit writes: an edit recorded on another line adds to the entry's and removes none (BR-D4)."""
    if basis.view is None or basis.view.head_on_own_line or patterns is None:
        return patterns
    return list(dict.fromkeys([*_parse_tags(basis.head.get("affected_patterns")), *patterns]))


async def write_edit(
    repo: Neo4jRepository, basis: EditBasis, *, assignments: tuple[list[str], dict[str, Any]],
    author_ids: list[str] | None,
) -> dict[str, Any] | None:
    """Write an edit where ``basis.view`` records it: ``assignments`` are the caller's ``SET`` pieces and their
    parameters (``fqn``, ``pid`` and ``content_hash`` among them); the head's row is :data:`EDITED_HEAD_ROW`.

    The row the edit leaves for the caller's answer, or ``None`` when the entry moved since it was read and nothing
    was written.
    """
    view = basis.view
    if view is None:
        msg = "an edit with no line to record it on changes the head, and is written by its caller"
        raise ValueError(msg)
    set_parts, params = assignments
    if view.head_on_own_line:
        try:
            return await _on_own_line(repo, basis, _assigned(set_parts, params), params)
        except HeadEditNotWrittenError:
            return None
    return await _on_writer_line(repo, view, basis.stored, params, author_ids or [])


def _assigned(set_parts: list[str], params: Mapping[str, Any]) -> dict[str, Any]:
    """The edit's ``SET`` pieces as the map of properties they assign, for a statement whose text is fixed.

    Raises ValueError on a piece of another shape: an edit this road cannot carry is not written by halves.
    """
    assigned: dict[str, Any] = {}
    for piece in ", ".join(set_parts).split(", "):
        if piece == _STAMP:
            continue
        match = _ASSIGNMENT.fullmatch(piece)
        if match is None:
            msg = f"an edit's SET piece this road cannot carry: {piece!r}"
            raise ValueError(msg)
        assigned[match[1]] = params[match[2]]
    return assigned


async def _on_own_line(
    repo: Neo4jRepository, basis: EditBasis, assigned: dict[str, Any], params: Mapping[str, Any],
) -> dict[str, Any] | None:
    """The head takes the edit, its text before kept as a revision — in one transaction, while the head still
    carries the hash it was read with. ``None``: the head moved meanwhile, and nothing was written.
    """
    view = basis.view
    assert view is not None
    head_hash = str(basis.head.get("content_hash") or "")
    async with repo.write_transaction(revisions.REVISION_LABEL, DRAFT_LABEL) as tx:
        kept = await revisions.record_revision(
            tx, project_id=str(params["pid"]), entry_fqn=str(params["fqn"]), source=revisions.HeadText(head_hash),
        )
        if kept is None:
            return None
        promoted = bool(params.get("promote_draft")) and await _promote_if_provisional(tx, str(params["fqn"]))
        rows = await tx.query(
            HEAD_EDIT_ON_ITS_OWN_LINE_CYPHER, fqn=params["fqn"], pid=params["pid"], head_hash=head_hash,
            assigned=assigned, own_fqns=view.own_fqns, now=datetime.now(UTC).isoformat(),
            based_on=json.dumps(list(view.based_on)),
        )
        if not rows:
            raise HeadEditNotWrittenError
    return {**rows[0], "revision_kept": kept.fqn, "promoted_from_provisional": promoted}


async def _on_writer_line(
    repo: Neo4jRepository, view: WriterView, stored: Mapping[str, Any], params: Mapping[str, Any],
    author_ids: list[str],
) -> dict[str, Any] | None:
    """The edit as a revision of the writer's own lines: ``stored`` (the text the writer sees) with the fields
    ``params`` sets on it. The row: the entry's address and kind, the revision's text and address. ``None`` when a
    line of the writer's left the graph meanwhile — nothing was written.
    """
    text = {
        "title": params.get("title", stored.get("title")), "content": params.get("content", stored.get("content")),
        "format": params.get("fmt", stored.get("format")), "tags": params.get("tags", stored.get("tags")),
        "content_hash": params["content_hash"],
    }
    try:
        recorded = await revisions.write_revision(
            repo, project_id=str(params["pid"]), entry_fqn=str(params["fqn"]),
            source=line_text(view, text, author_ids),
        )
    except revisions.RevisionNotWrittenError:
        return None
    if recorded is None:
        return None
    return {
        **text, "fqn": params["fqn"], "type": stored.get("type"), "revision": recorded.fqn,
        "assembled_at": stored.get("assembled_at"), "assembled_from_count": stored.get("assembled_from_count"),
    }


def line_text(view: WriterView, text: Mapping[str, Any], author_ids: list[str]) -> revisions.LineText:
    """The revision of the writer's own lines that carries ``text`` (title, content, format, tags, content_hash).

    Its anchors are a write's, made as ``anchors.anchor_entry`` makes them: no commit Council has seen, the writer's
    task, the branch's incarnation, and the observation of the write — no point until the sweep places it.
    """
    return revisions.LineText(
        anchors=_line_anchors(view), based_on=view.based_on,
        title=str(text.get("title") or ""), content=str(text.get("content") or ""),
        fmt=str(text.get("format") or "markdown"), tags=tuple(_parse_tags(text.get("tags"))),
        content_hash=str(text.get("content_hash") or ""), author_ids=tuple(author_ids),
        cited_from=str(view.text.get("revision") or ""),
    )



def _line_anchors(view: WriterView) -> tuple[revisions.RevisionAnchor, ...]:
    """A write's anchors on the writer's own lines, made as ``anchors.anchor_entry`` makes them: no commit Council
    has seen, the writer's task, the branch's incarnation, and the observation of the write — no point until the
    sweep places it."""
    return tuple(
        revisions.RevisionAnchor(
            branch_fqn=str(line["fqn"]),
            properties={
                "commit_sha": "", "anchor_state": ANCHOR_PENDING, "task_id": view.line.task_id,
                "incarnation": str(line["incarnation"]), **written_stamp(int(line["tip_seq"] or 0)),
            },
        )
        for line in view.own_lines
    )


def tombstone(view: WriterView, author_ids: list[str], merged_into: str = "") -> revisions.LineText:
    """The deletion of an entry on the writer's own lines: a tombstone based on the text the line saw (BR-D4), naming
    the entry the line says covers it (``merged_into``)."""
    return revisions.LineText(
        anchors=_line_anchors(view), based_on=(view.seen_hash,) if view.seen_hash else (),
        author_ids=tuple(author_ids), tombstone=True, merged_into=merged_into,
    )


async def write_on_writer_line(
    repo: Neo4jRepository, project_id: str, fqn: str, text: revisions.LineText,
) -> revisions.RecordedRevision | None:
    """Record ``text`` on the writer's lines; the head and every other line keep theirs. ``None`` when there is no
    such entry, or a line of the writer's left the graph meanwhile — nothing was written."""
    try:
        return await revisions.write_revision(
            repo, project_id=project_id, entry_fqn=qualify_fqn(project_id, fqn), source=text,
        )
    except revisions.RevisionNotWrittenError:
        return None


#: The text a deletion on a line was made over (``$tombstone``, its address): a text of the same entry — the head or
#: a live revision — whose hash the tombstone is based on; the newest first. ``based_on`` is a JSON array of hex
#: hashes, so a hash's quoted spelling inside it is exact.
TEXT_BEFORE_A_DELETION_CYPHER = (
    "// knowledge-edits:text-before-a-deletion\n"
    "MATCH (d:KnowledgeRevision {fqn: $tombstone, project_id: $pid})-[:REVISION_OF]->(entry:KnowledgeEntry) "
    "CALL (d, entry) { "
    "MATCH (r:KnowledgeRevision)-[:REVISION_OF]->(entry) "
    "WHERE r.tombstone <> 'true' AND d.based_on CONTAINS ('\"' + r.content_hash + '\"') "
    "RETURN r AS before, r.revision AS made "
    "UNION ALL "
    "MATCH (head:KnowledgeEntry) WHERE head = entry AND d.based_on CONTAINS ('\"' + head.content_hash + '\"') "
    "RETURN head AS before, 0 AS made "
    "} "
    "WITH before ORDER BY made DESC LIMIT 1 "
    "RETURN before.title AS title, before.content AS content, before.format AS format, before.tags AS tags, "
    "before.content_hash AS content_hash"
)


async def restore_on_writer_line(
    repo: Neo4jRepository, view: WriterView, *, project_id: str, fqn: str, author_ids: list[str],
) -> dict[str, Any] | None:
    """Bring ``fqn`` back on the writer's lines, where they see its deletion: a new revision carrying the text the
    deletion was made over (BR-D4), based on it. The head and every other line are not touched.

    The text restored with the revision's address (``revision``), a refusal when the deletion names no text it was
    made over, or ``None`` when a line of the writer's left the graph meanwhile.
    """
    fqn = qualify_fqn(project_id, fqn)
    deletion = str(view.text.get("revision") or "")
    rows = await repo.query(TEXT_BEFORE_A_DELETION_CYPHER, tombstone=deletion, pid=project_id) if deletion else []
    if not rows:
        return {
            "error": (
                "This entry's deletion on your branch records no text it was made over, so there is nothing to "
                "bring back — write the entry again"
            ),
            "fqn": fqn, "precondition": "nothing_to_restore",
        }
    before = dict(rows[0])
    restored = revisions.LineText(
        anchors=_line_anchors(view), based_on=(str(before["content_hash"]),), title=str(before["title"] or ""),
        content=str(before["content"] or ""), fmt=str(before["format"] or "markdown"),
        tags=tuple(_parse_tags(before["tags"])), content_hash=str(before["content_hash"] or ""),
        author_ids=tuple(author_ids),
    )
    recorded = await write_on_writer_line(repo, project_id, fqn, restored)
    return None if recorded is None else {**before, "revision": recorded.fqn}
