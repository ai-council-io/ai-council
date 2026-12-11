"""What a code verdict does to a HELD entry (HK-D25, second amendment; HK-7.43 parts 4d-2a and 4d-2b).

A held entry (`held`) was saved by a session whose line nobody measured, tied to code, by a person who codes
elsewhere: no one can say on which line it is true, so it is kept and not delivered. HK-D25 gives its resolution to
the system: the knowledge review checks it against the code, the default line first — the old base asks about it on
its base line (`claim_reviews`) — then, if it does not hold there, each line its author's working trees reported on
(`claim_author_lines`). Once the verdict's position is written, the applier settles the hold here:

- on a base line, the claim holds → the hold is lifted: the entry is the default line's knowledge, where it is
  already parked; it does not → it stays held, and its reason becomes the review's: the commit it was checked at and
  what the reviewer found;
- on one of its author's lines, the claim holds → the entry is placed on that line (`anchors.move_entry_anchors`)
  and its hold is lifted; it does not → it stays held, its reason naming the lines checked and the ones still to
  check — or, none left, that it holds on no line.

The «not measured» mark stays through every release here: its words are still true, and they keep the entry findable.

WHAT IT DOES NOT DO: settle a verdict the run held (no second opinion) — it is not applied; settle a verdict on a line
its author did not report on; in a project of several repositories, tell them apart — the entry parked on every
repository's default branch is judged by the code of one, and a branch name is every repository's branch of it.
A rewrite by title from an established line (`entries._write_over_found`) landing between the applier's read and the
move here would be moved onto the author's line: the hold is re-read right before the move, which narrows that window
to the move itself, not to nothing.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.knowledge_review import HOLDS

from graph_service.domain.anchors import BranchAnchor, move_entry_anchors
from graph_service.domain.held import HELD_AUTHOR_LINES, held_lines

if TYPE_CHECKING:
    from graph_service.domain.claim_application import ReviewedVerdict
    from graph_service.domain.claim_line_text import Bound, EntryNow
    from graph_service.domain.claims import DeltaOutcome
    from graph_service.repository import Neo4jRepository

__all__ = [
    "AUTHOR_LINES_OF_CYPHER", "KEEP_BY_REVIEW_CYPHER", "KNOWN_LINES_CYPHER", "RELEASE_BY_REVIEW_CYPHER",
    "author_lines_reason", "held_code_task", "kept_reason", "resolve_hold", "settle_hold",
]

logger = logging.getLogger(__name__)

#: Lifts the hold of an entry that is still held — only the hold: the «not measured» mark stays. No row: a write from
#: an established line lifted it meanwhile (`held.RELEASE_BY_LINE_CYPHER`), and there is nothing left to lift.
RELEASE_BY_REVIEW_CYPHER = """
// claim-hold:release
MATCH (k:KnowledgeEntry {fqn: $fqn}) WHERE k.held_reason IS NOT NULL
REMOVE k.held_reason, k.held_at, k.held_lines, k.held_author_lines
RETURN k.fqn AS fqn
"""

#: Gives a still held entry the review's reason. No row: it was lifted meanwhile, and stays lifted.
KEEP_BY_REVIEW_CYPHER = """
// claim-hold:keep
MATCH (k:KnowledgeEntry {fqn: $fqn}) WHERE k.held_reason IS NOT NULL
SET k.held_reason = $reason
RETURN k.fqn AS fqn
"""

#: A held entry's author's lines, its project, and the lines other than a base line where a code verdict on it stands
#: (the current incarnation's, not archived) — read right before the outcome is written, so a hold lifted meanwhile
#: is seen as lifted.
AUTHOR_LINES_OF_CYPHER = f"""
// claim-hold:author-lines
MATCH (k:KnowledgeEntry {{fqn: $fqn}})
RETURN k.project_id AS project_id, k.held_reason AS held_reason, k.{HELD_AUTHOR_LINES} AS author_lines,
       [(k)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(b:Branch)
        WHERE coalesce(c.kind, '') <> '' AND coalesce(c.archived_at, '') = ''
          AND coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1')
          AND NOT toLower(toString(coalesce(b.is_base, ''))) = 'true' | b.name] AS answered
"""

#: Which of the names are live lines of the project other than a base line — the author's lines the review can ask.
KNOWN_LINES_CYPHER = """
// claim-hold:known-lines
MATCH (b:Branch) WHERE b.project_id = $pid AND b.name IN $names AND b.status = $active
  AND NOT toLower(toString(coalesce(b.is_base, ''))) = 'true'
RETURN DISTINCT b.name AS name
"""

_LIFTED_MEANWHILE = "the entry was held (HK-D25); its hold had been released meanwhile"


def kept_reason(checked_sha: str, what: str) -> str:
    """The reason a held entry keeps after the review found it does not hold on the default line."""
    found = what.strip() or "the code does not do what it says"
    commit = checked_sha or "an unknown commit"
    return f"the knowledge review found it does not hold on the default line (checked at {commit}): {found}"


async def settle_hold(
    repo: Neo4jRepository, verdict: ReviewedVerdict, entries: Mapping[str, tuple[EntryNow, Bound]],
    line: Mapping[str, Any], outcome: DeltaOutcome,
) -> str:
    """What the delta of ``verdict`` on ``line`` did to a held entry — the words its request records; ``""`` for any
    verdict that is not a code task about a held entry, or whose delta did not land whole."""
    entry = entries.get(verdict.entry_fqn)
    if entry is None or not held_code_task(verdict.task, entry[0].held_reason):
        return ""
    landed = any(a.entry_fqn == verdict.entry_fqn for a in outcome.applied)
    if not landed or outcome.refused or outcome.mismatched:
        return ""
    return await resolve_hold(
        repo, entry_fqn=verdict.entry_fqn, answer=verdict.answer, checked_sha=verdict.checked_sha, line=line,
    )


async def resolve_hold(
    repo: Neo4jRepository, *, entry_fqn: str, answer: Mapping[str, Any], checked_sha: str, line: Mapping[str, Any],
) -> str:
    """Settle the hold of a held entry an APPLIED code verdict on ``line`` was about; the words its request records.

    ``""`` when ``line`` is neither a base line nor one of the entry's author's lines: an answer there establishes
    nothing. The words say what the store confirmed, not what was asked: a hold lifted meanwhile by a rewrite from an
    established line is named as such.
    """
    if line.get("is_base") is not True:
        return await _resolve_on_author_line(
            repo, entry_fqn=entry_fqn, answer=answer, checked_sha=checked_sha, line=line,
        )
    if _holds(answer):
        rows = await repo.query(RELEASE_BY_REVIEW_CYPHER, fqn=entry_fqn)
        return "the entry was held (HK-D25): it holds on the default line, so its hold is released" if rows \
            else _LIFTED_MEANWHILE
    rows = await repo.query(KEEP_BY_REVIEW_CYPHER, fqn=entry_fqn, reason=kept_reason(checked_sha, _what(answer)))
    return "the entry was held (HK-D25): it does not hold on the default line, so it stays held" if rows \
        else _LIFTED_MEANWHILE


def _holds(answer: Mapping[str, Any]) -> bool:
    return str(answer.get("still_holds") or "").strip() == HOLDS


def _what(answer: Mapping[str, Any]) -> str:
    return str(answer.get("what") or answer.get("divergence") or "")


async def _resolve_on_author_line(
    repo: Neo4jRepository, *, entry_fqn: str, answer: Mapping[str, Any], checked_sha: str, line: Mapping[str, Any],
) -> str:
    """:func:`resolve_hold` on a line other than a base line: settled only on one of the entry's author's lines."""
    rows = await repo.query(AUTHOR_LINES_OF_CYPHER, fqn=entry_fqn)
    name = str(line.get("name") or "")
    authors = held_lines(rows[0]["author_lines"]) if rows else []
    if not rows or name not in authors:
        return ""
    if not rows[0]["held_reason"]:
        return _LIFTED_MEANWHILE
    if _holds(answer):
        return await _place_on(repo, str(rows[0]["project_id"]), entry_fqn, line, checked_sha)
    known = await repo.query(
        KNOWN_LINES_CYPHER, pid=str(rows[0]["project_id"]), names=authors, active=BRANCH_STATUS_ACTIVE,
    )
    checked = sorted({*(str(n) for n in rows[0]["answered"]), name})
    left = sorted({str(row["name"]) for row in known} - set(checked))
    reason = author_lines_reason(checked, left, name, checked_sha, _what(answer))
    kept = await repo.query(KEEP_BY_REVIEW_CYPHER, fqn=entry_fqn, reason=reason)
    return f"the entry was held (HK-D25): it does not hold on {name} either, so it stays held" if kept \
        else _LIFTED_MEANWHILE


async def _place_on(repo: Neo4jRepository, project_id: str, entry_fqn: str, line: Mapping[str, Any], sha: str) -> str:
    """Place a held entry on the author's line it holds on, then lift its hold — only once the placement is whole: an
    entry released where it was parked would be served on the default line, where the review found it does not hold.
    """
    name = str(line.get("name") or "")
    anchor = BranchAnchor(repo_id=str(line.get("repo_id") or ""), branch=name, commit_sha=sha)
    try:
        moved = await move_entry_anchors(
            repo, project_id=project_id, entry_fqn=entry_fqn, anchors=[anchor], create_missing=False,
        )
    except Exception:
        logger.exception("could not place held knowledge entry %s on %s, where the review found it holds", entry_fqn,
                         name)
        moved = None
    if moved is None or not moved.complete:
        return (f"the entry was held (HK-D25): it holds on {name}, but placing it there did not complete, so it "
                "stays held")
    rows = await repo.query(RELEASE_BY_REVIEW_CYPHER, fqn=entry_fqn)
    return f"the entry was held (HK-D25): it holds on {name}, so it is placed on that line and its hold is released" \
        if rows else _LIFTED_MEANWHILE


def author_lines_reason(checked: list[str], left: list[str], name: str, sha: str, what: str) -> str:
    """The reason a held entry keeps after the review found it does not hold on ``name``, one of its author's lines:
    the lines checked, and those still to check — or, none left, that it holds on no line (HK-D25)."""
    found = what.strip() or "the code does not do what it says"
    where = f"last checked on {name} at {sha or 'an unknown commit'}"
    lines = ", ".join(checked)
    if left:
        return (f"the knowledge review found it does not hold on the default line, nor on {lines} ({where}): {found}; "
                f"still to be checked on {', '.join(left)}")
    return (f"the knowledge review found it holds on no line — not on the default line, nor on {lines} ({where}): "
            f"{found}")


def held_code_task(task: str, held_reason: str) -> bool:
    """Whether an applied verdict of ``task`` about an entry with ``held_reason`` has a hold to settle."""
    return bool(held_reason) and task == KNOWLEDGE_REVIEW_TASK_CODE
