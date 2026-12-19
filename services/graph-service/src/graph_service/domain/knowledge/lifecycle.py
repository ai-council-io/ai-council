"""Deleting a knowledge entry, bringing it back, and moving it to another branch.

`delete_knowledge` soft-deletes: the entry keeps its node and its anchors and reads as gone; a
second delete is the no-op it is (`already_deleted`). `restore_knowledge` takes the stamp off, and
says `already_live` for an entry that was never deleted. Made from a line the head does not stand on, while
edits are revisions (ADR-233 BR-D4), a deletion is a tombstone of that line and a restore a new revision of it
(`line_edits`); the head and the other lines keep their text. `move_knowledge` re-anchors an entry on
another branch and refuses, with a named reason (`KnowledgeMoveRefused`), what it cannot move.
Writing an entry lives in `graph_service.domain.knowledge.entries`, which imports nothing from here.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from graph_service.domain import visibility
from graph_service.domain.anchors import BranchAnchor, MoveResult, move_entry_anchors
from graph_service.domain.fqn import qualify_fqn
from graph_service.domain.held import RELEASE_HELD_CYPHER, held_lines
from graph_service.domain.knowledge import line_edits
from graph_service.domain.knowledge.anchoring import _anchor_failures
from graph_service.domain.knowledge.project_scope import RESTRICT_TO_BRANCHES
from graph_service.domain.knowledge.queries import RESTORE_KNOWLEDGE_CYPHER, SOFT_DELETE_KNOWLEDGE_CYPHER
from graph_service.domain.knowledge.revision_select import text_of
from graph_service.domain.knowledge.rows import _parse_tags

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)


#: The head's own state a deletion or a restore judges: who may touch it, and whether every line has lost it.
_HEAD_STATE_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "RETURN k.is_draft AS is_draft, k.draft_owner_id AS draft_owner_id, "
    "k.title AS title, k.type AS type, k.deleted_at AS deleted_at"
)


async def _head_state(
    repo: Neo4jRepository, project_id: str, fqn: str, caller_user_id: str, verb: str,
) -> dict[str, Any]:
    """The head's state, or the refusal of ``verb`` ("delete", "restore"): no such entry, another user's draft."""
    rows = await repo.query(_HEAD_STATE_CYPHER, fqn=fqn, pid=project_id)
    if not rows:
        return {"error": "Knowledge entry not found", "fqn": fqn, "not_found": True}
    row = dict(rows[0])
    if row.get("is_draft") == "true" and caller_user_id and row.get("draft_owner_id") != caller_user_id:
        return {
            "error": f"Cannot {verb} another user's draft — only its author can", "fqn": fqn,
            "forbidden": True,
        }
    return row


#: The successor a deletion names, by the text the deleting line sees of it (BR-4.4b-2).
_SUCCESSOR_CYPHER = (
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) WHERE k.deleted_at IS NULL "
    f"{text_of('k', 'text')}"
    "RETURN text.title AS title"
)

#: A deletion of the head is every line's: it names its successor by the successor's head.
_EVERY_LINE = visibility.ReadScope(unfiltered_reason="a deletion of the head is every line's")


async def _successor(
    repo: Neo4jRepository, project_id: str, superseded_by: str, scope: visibility.ReadScope = _EVERY_LINE,
) -> tuple[str, str]:
    """The live entry ``superseded_by`` names, qualified, and its title as ``scope`` reads it; ``("", "")`` when
    nothing live has it there — no such entry, or one the deleting line does not see or deleted.

    The successor has to EXIST before it is written down. A pointer that resolves to nothing reads as "go and find
    it", which is worse than the honest "no successor was recorded". Checked against the graph, not against the
    caller's confidence.
    """
    if not superseded_by:
        return "", ""
    successor = qualify_fqn(project_id, superseded_by)
    found = await repo.query(_SUCCESSOR_CYPHER, fqn=successor, pid=project_id, **scope.params())
    return (successor, str(found[0].get("title") or "")) if found else ("", "")


@dataclass(frozen=True)
class _Deleting:
    """What a deletion was asked for: of which entry, by whom, and what covers it."""

    project_id: str
    fqn: str
    caller_user_id: str
    superseded_by: str


def _deletion(asked: _Deleting, title: str, deleted_at: str, successor: tuple[str, str]) -> dict[str, Any]:
    """The receipt of a deletion made. ``title`` says WHAT was deleted: the one field that can tell a caller who
    aimed at the wrong entry that they hit it (2026-08-23, a peer handed the successor's fqn in the target slot)."""
    return {
        "fqn": asked.fqn, "deleted": True, "deleted_at": deleted_at, "title": title,
        "merged_into": successor[0], "merged_into_title": successor[1],
        # Asked for and NOT written, because nothing live goes by that name here.
        "superseded_by_unresolved": (
            qualify_fqn(asked.project_id, asked.superseded_by) if asked.superseded_by and not successor[0] else ""
        ),
    }


async def delete_knowledge(  # noqa: PLR0913 — the RPC's fields, and the writer's line
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    superseded_by: str = "",
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Soft-delete a knowledge entry: for every line (the head's ``deleted_at``), or — made from a line the head
    does not stand on, while edits are revisions — for the writer's line only, as a tombstone (``line_edits``).

    Draft entries can only be deleted by their owner, and from their own line.

    ``superseded_by`` records the entry that covers this one better. A merge already stamps
    `merged_into` on the sources it absorbs, but merging explains only **13 of 568** deletions
    on this base: the ordinary case is a plain delete because something else says it better,
    and that had nowhere to be recorded. A reader arriving on the old fqn was told "no
    successor was recorded" while the author knew exactly which one it was — reported by
    session f2 within an hour of the retirement marker shipping, on a duplicate they had just
    retired in favour of a fuller entry. A line's deletion keeps it on its tombstone.

    Optional, and empty stays empty: an invented successor is worse than an admitted absence,
    because a pointer that resolves to nothing reads as "go and find it".
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    head = await _head_state(repo, project_id, fqn, caller_user_id, "delete")
    if "error" in head:
        return head
    view = None if head.get("deleted_at") else await line_edits.line_view(repo, project_id, fqn, writer)
    if head.get("deleted_at") or (view is not None and view.deleted):
        # A no-op says it is one: the entry was already in the trash (or deleted on the writer's line), and its
        # deletion time is the one it already had — a second delete used to re-stamp it and answer "deleted".
        return {
            "fqn": fqn, "deleted": False, "already_deleted": True,
            "deleted_at": str(head.get("deleted_at") or ""), "title": str(head.get("title") or ""),
            "merged_into": "", "merged_into_title": "", "superseded_by_unresolved": "",
            **({"revision": str(view.text.get("revision") or "")} if view is not None else {}),
        }
    if view is not None and not view.head_on_own_line:
        return await _delete_on_the_writer_s_line(
            repo, view, head, _Deleting(project_id, fqn, caller_user_id, superseded_by),
        )
    return await _delete_the_head(
        repo, _Deleting(project_id, fqn, caller_user_id, superseded_by), str(head.get("title") or ""),
    )


async def _delete_the_head(repo: Neo4jRepository, asked: _Deleting, title: str) -> dict[str, Any]:
    project_id, fqn = asked.project_id, asked.fqn
    now = datetime.now(UTC).isoformat()
    rows = await repo.query(SOFT_DELETE_KNOWLEDGE_CYPHER, fqn=fqn, pid=project_id, now=now)
    if not rows or not rows[0].get("fqn"):
        return {
            "error": "The entry was deleted or removed while this call ran — read it again",
            "fqn": fqn, "race": True,
        }
    # Stamped on the same property `merge_knowledge` writes, so ONE reader serves both: the
    # renderer does not care whether an entry was absorbed or superseded, only whether
    # anything knows where its content went.
    successor = await _successor(repo, project_id, asked.superseded_by)
    if successor[0]:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) SET k.merged_into = $to",
            fqn=fqn, pid=project_id, to=successor[0],
        )
    return _deletion(asked, title, now, successor)


async def _delete_on_the_writer_s_line(
    repo: Neo4jRepository, view: line_edits.WriterView, head: dict[str, Any], asked: _Deleting,
) -> dict[str, Any]:
    if head.get("is_draft") == "true":
        return line_edits.draft_of_another_line(asked.fqn)
    scope = await visibility.writer_scope(repo, project_id=asked.project_id, line=view.line)
    successor = await _successor(repo, asked.project_id, asked.superseded_by, scope)
    recorded = await line_edits.write_on_writer_line(
        repo, asked.project_id, asked.fqn,
        line_edits.tombstone(view, [asked.caller_user_id] if asked.caller_user_id else [], successor[0]),
    )
    if recorded is None:
        return {
            "error": "A branch of yours left the graph while this call ran — read the entry again",
            "fqn": asked.fqn, "race": True,
        }
    deleted = _deletion(
        asked, str(view.text.get("title") or head.get("title") or ""), datetime.now(UTC).isoformat(), successor,
    )
    return {**deleted, "revision": recorded.fqn}


async def restore_knowledge(
    repo: Neo4jRepository,
    project_id: str,
    fqn: str,
    caller_user_id: str = "",
    writer: visibility.WriterLine | None = None,
) -> dict[str, Any]:
    """Restore a soft-deleted knowledge entry: the head's deletion for every line, or — when the writer's line sees
    a deletion of its own, while edits are revisions — a new revision of that line carrying the text it deleted.

    Draft entries can only be restored by their owner.
    """
    # Accept the short fqn every surface prints — see `qualify_fqn`.
    fqn = qualify_fqn(project_id, fqn)
    head = await _head_state(repo, project_id, fqn, caller_user_id, "restore")
    if "error" in head:
        return head
    if head.get("deleted_at"):
        return await _restore_the_head(repo, project_id, fqn)
    view = await line_edits.line_view(repo, project_id, fqn, writer)
    if view is None or not view.deleted:
        # Nothing to restore — it is live. Said as an outcome, not as an error: "not found or not
        # deleted" used to fold this and an absent address into one sentence.
        return {"fqn": fqn, "restored": False, "already_live": True, "title": str(head.get("title") or "")}
    restored = await line_edits.restore_on_writer_line(
        repo, view, project_id=project_id, fqn=fqn, author_ids=[caller_user_id] if caller_user_id else [],
    )
    if restored is None:
        return {
            "error": "A branch of yours left the graph while this call ran — read the entry again",
            "fqn": fqn, "race": True,
        }
    if "error" in restored:
        return restored
    return {
        "fqn": fqn, "restored": True, "title": restored.get("title", ""), "type": head.get("type", ""),
        "content": restored.get("content", ""), "revision": restored["revision"],
    }


async def _restore_the_head(repo: Neo4jRepository, project_id: str, fqn: str) -> dict[str, Any]:
    rows = await repo.query(RESTORE_KNOWLEDGE_CYPHER, fqn=fqn, pid=project_id)
    if not rows or not rows[0].get("fqn"):
        return {
            "error": "The entry was restored or removed while this call ran — read it again",
            "fqn": fqn, "race": True,
        }
    row = rows[0]
    logger.info("Restored knowledge entry: %s", fqn)
    return {
        "fqn": fqn,
        "restored": True,
        "title": row.get("title", ""),
        "type": row.get("type", ""),
        "content": row.get("content", ""),
    }


#: Why a move was not made — each names who can fix it, and the servicer maps each to the
#: gRPC status that says so (ADR-116).
MOVE_REFUSED_NOT_FOUND = "not_found"
MOVE_REFUSED_DELETED = "deleted"
MOVE_REFUSED_NOT_AUTHOR = "not_author"
MOVE_REFUSED_NO_TARGET = "no_target"
#: A line was chosen for an entry that offers none: it is not held between lines (HK-D25).
MOVE_REFUSED_NOT_HELD = "not_held"
#: The chosen line, or the anchors sent for it, is not one of the lines the entry offers.
MOVE_REFUSED_LINE_NOT_OFFERED = "line_not_offered"


class KnowledgeMoveRefused(Exception):  # noqa: N818 — a refusal, not a malfunction
    """A move this domain will not make; ``reason`` is one of ``MOVE_REFUSED_*``."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


_MOVE_SUBJECT_CYPHER = (
    "// knowledge:move-subject\n"
    "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) "
    "RETURN k.title AS title, k.deleted_at AS deleted_at, k.author_ids AS author_ids, "
    "k.is_draft AS is_draft, k.draft_owner_id AS draft_owner_id, "
    "k.held_reason AS held_reason, k.held_lines AS held_lines, "
    "k.line_unmeasured IS NOT NULL AND k.held_reason IS NULL AS may_have_project_scope"
)


def _judge_choice(row: dict[str, Any], chosen_line: str, anchors: list[BranchAnchor]) -> None:
    """Refuse a choice the entry does not offer — judged by the lines stored on it, never by the caller's word."""
    offered = held_lines(row.get("held_lines")) if row.get("held_reason") else []
    if not offered:
        raise KnowledgeMoveRefused(
            MOVE_REFUSED_NOT_HELD,
            "This entry is not held between lines, so there is no line to choose. A line is chosen only for an "
            "entry whose session read knowledge of branches that do not see each other; to move any other entry, "
            "move it from the working tree of its branch (update_knowledge(move_to_current_branch=True)).",
        )
    if chosen_line not in offered or any(a.branch != chosen_line for a in anchors):
        raise KnowledgeMoveRefused(
            MOVE_REFUSED_LINE_NOT_OFFERED,
            f"{chosen_line!r} is not a line this entry offers. Choose one of: {', '.join(offered)} — the branches "
            "of the knowledge its session read. No other branch can be named.",
        )


@dataclass(frozen=True)
class MoveAsk:
    """What a move is asked to do, and by whom (ADR-116; HK-D25 for ``chosen_line``)."""

    #: Where the entry goes — MEASURED from the caller's tree, never a name the caller typed.
    anchors: list[BranchAnchor]
    caller_user_id: str
    #: The admin half of "author or admin", decided upstream where the caller's roles are.
    caller_may_move_any: bool
    #: The line an agent chose for an entry held between lines; "" for an ordinary move.
    chosen_line: str = ""


async def move_knowledge(repo: Neo4jRepository, project_id: str, fqn: str, ask: MoveAsk) -> dict[str, Any]:
    """Move one entry onto the branches its caller's working tree is on (ADR-116).

    What it does NOT take is a branch NAME. The anchors arrive already MEASURED — mcp-server
    resolves them from the caller's tree exactly as it does for ``store_knowledge`` — because
    a branch stated from memory was wrong nine times in ten (AF-345), and a move made on a
    guess would be a second misfiling wearing the look of a repair.

    With ``ask.chosen_line`` the move is an agent's choice for an entry held between lines (HK-D25): refused unless
    the entry offers that line and every anchor is on it; when the move lands whole, the hold is lifted. An ordinary
    move never lifts a hold — a held entry's line is established by its writer's choice or by the system.

    Moving an entry takes it out of view for everyone reading the branches it is on now, so it
    is the entry's AUTHOR's call, or a project admin's. The admin half is decided upstream,
    where the caller's roles are (``caller_may_move_any``); the author half here, because this
    service owns ``author_ids`` as it owns ``draft_owner_id``. A foreign draft does not exist
    for this door any more than for a read by identity (AF-310).

    Refusals raise :class:`KnowledgeMoveRefused` and are decided BEFORE anything is written.
    A target that does not take the entry is not a refusal: the old anchors stay, and the
    result says which branch declined (``anchor_failures``) — see ``move_entry_anchors``.
    """
    fqn = qualify_fqn(project_id, fqn)
    if not ask.anchors:
        raise KnowledgeMoveRefused(
            MOVE_REFUSED_NO_TARGET,
            "No branch to move the entry to: the target is measured from the caller's "
            "working tree, and nothing was measured.",
        )
    rows = await repo.query(_MOVE_SUBJECT_CYPHER, fqn=fqn, pid=project_id)
    row = _movable(rows[0] if rows else None, fqn, ask)
    if ask.chosen_line:
        _judge_choice(row, ask.chosen_line, ask.anchors)
    moved = await move_entry_anchors(
        repo, project_id=project_id, entry_fqn=fqn, anchors=ask.anchors,
    )
    released = bool(ask.chosen_line) and moved.complete
    if released:
        await repo.query(RELEASE_HELD_CYPHER, fqn=fqn)
    scope_changed = await repo.query(RESTRICT_TO_BRANCHES, fqn=fqn) if (
        moved.complete and row.get("may_have_project_scope")
    ) else []
    _log_move(fqn, moved)
    return {
        "fqn": fqn,
        "title": row.get("title", ""),
        "moved": moved.complete and (not moved.unchanged or bool(scope_changed)),
        "unchanged": moved.unchanged and not scope_changed,
        "anchored_before": moved.before,
        "anchored_branches": moved.after,
        "detached_branches": moved.detached,
        "anchor_failures": _anchor_failures(moved.added),
        "hold_released": released,
    }


def _movable(row: dict[str, Any] | None, fqn: str, ask: MoveAsk) -> dict[str, Any]:
    """``row`` when its caller may move it; otherwise the refusal that says who can fix it."""
    foreign_draft = bool(
        row
        and row.get("is_draft") == "true"
        and row.get("draft_owner_id") != ask.caller_user_id,
    )
    if row is None or foreign_draft:
        raise KnowledgeMoveRefused(
            MOVE_REFUSED_NOT_FOUND, f"Knowledge entry not found: {fqn}",
        )
    if row.get("deleted_at"):
        raise KnowledgeMoveRefused(
            MOVE_REFUSED_DELETED,
            f"{fqn} is deleted, and a deleted entry is not moved. Store it again under the "
            "same title from the working tree whose branch it belongs on — a write that "
            "revives a deleted entry measures its placement afresh — or restore it first "
            "and then move it.",
        )
    authors = [a for a in _parse_tags(row.get("author_ids")) if a]
    if not ask.caller_may_move_any and (not ask.caller_user_id or ask.caller_user_id not in authors):
        raise KnowledgeMoveRefused(
            MOVE_REFUSED_NOT_AUTHOR,
            "Only the entry's author or a project admin (the project owner, a company "
            "manager, a platform admin) may move it to another branch: moving it takes it "
            "out of view for everyone reading the branches it is on now, and you are not "
            "among its authors.",
        )
    return row


def _log_move(fqn: str, moved: MoveResult) -> None:
    # Said by outcome, because the audit row is written only for a real move and a log line
    # claiming one the audit does not have sends a reader after a move that never happened.
    # An incomplete move was already warned about, with the refused target, by the anchor layer.
    if moved.unchanged:
        logger.info(
            "Knowledge entry %s is already on %s; nothing moved",
            fqn, ", ".join(moved.after) or "nothing",
        )
    elif moved.complete:
        logger.info(
            "Moved knowledge entry %s: %s -> %s", fqn,
            ", ".join(moved.before) or "nothing", ", ".join(moved.after) or "nothing",
        )
