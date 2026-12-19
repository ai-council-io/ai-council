"""Where a reader's base stands on a line's journal (ADR-233 BR-D2; BR-3.2b).

A reader with a working tree measures ``merge-base(HEAD, default branch)`` and sends it; the cutoff it reads
the default line by is the first observation of that line whose tip holds the base — the same number a branch's
fork with the line is (``line_cutoffs``), so a reader not in the graph yet (an unpushed branch, a task's stand)
gets the view of the commit it stands on.

:func:`reader_base` answers in three states:

- ``known`` — the base IS a tip the journal names (``is_tip``), or the branch sweep placed it with git;
- ``pending`` — neither: the question is left beside the line as a ``:LineBase`` for the sweep, which asks
  git in its clone (``orchestrator_service.line_cutoffs``) and records what it proved through
  :func:`record_bases`, compare-and-set;
- ``unknown`` — git could not place it at the line's current journal (shallow history, or no observation
  holds it yet), the reason said; asked again when the line moves. A line the graph holds no journal for is
  unknown too, and leaves no question.

What it does NOT do:
- It decides no visibility: ``visibility.read_scope`` asks it for a reader that sent its base, and cuts by
  the number (BR-3.3b).
- It reads no answer across epochs: a number from a history a force-push ended is asked about again.
- A base is not cached with the reachable lines (BR-D9): it is the reader's own parameter, resolved on every
  read; only the lines cut by the number it resolved to are kept, under that number. So the question is
  written WITHOUT dropping the cache — nothing cached reads ``:LineBase``. Two readers asking the same new base
  at once may leave two questions; both are answered by the same record, and readers take either.
- Questions are not pruned: one per distinct base a reader sent, until the line itself goes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ai_council_shared.graph_labels import base_entity_mark

from graph_service.domain.branches import branch_fqn

if TYPE_CHECKING:
    from graph_service.domain.branches import BranchStore, CypherRunner

__all__ = [
    "BASES_LIMIT", "BASE_KNOWN", "BASE_PENDING", "BASE_UNKNOWN", "FULL_SHA", "LINE_BASE_LABEL", "BaseAnswer",
    "BaseQuestion", "ReaderBase", "check_bases", "reader_base", "record_bases", "unsettled_bases",
]

BASE_KNOWN = "known"
BASE_PENDING = "pending"
BASE_UNKNOWN = "unknown"

#: A reader's question about one base on one line, written only by :func:`reader_base`.
LINE_BASE_LABEL = "LineBase"

#: The most questions one listing carries, newest first; the rest wait for the next pass.
BASES_LIMIT = 500

#: A base as git prints it: a full commit sha.
FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

RESOLVE_CYPHER = """
// reader-bases:resolve
MATCH (b:Branch {fqn: $line_fqn})
RETURN b.tip_seq AS tip_seq, b.tip_epoch AS tip_epoch,
       reduce(first = null, s IN [(b)-[:OBSERVED_TIP]->(t:LineTip) WHERE t.sha = $sha AND t.epoch = b.tip_epoch |
         t.seq] | CASE WHEN first IS NULL OR s < first THEN s ELSE first END) AS observed,
       [(b)-[:ASKED_BASE]->(q:LineBase) WHERE q.sha = $sha |
         {seq: q.seq, is_tip: q.is_tip, epoch: q.epoch, unknown: q.unknown, asked_seq: q.asked_seq}] AS asked
"""

#: Run in a plain ``write_transaction``, not ``branches._writing_branch_graph``: nothing cached reads it.
ASK_CYPHER = """
// reader-bases:ask
MATCH (b:Branch {fqn: $line_fqn})
WHERE b.tip_seq IS NOT NULL
MERGE (q:LineBase {fqn: $base_fqn})
ON CREATE SET q.project_id = b.project_id, q.branch_fqn = b.fqn, q.sha = $sha, q.asked_at = datetime()
SET q:Entity
""" + base_entity_mark("q") + """
MERGE (b)-[:ASKED_BASE]->(q)
RETURN count(q) AS asked
"""

# Seeks as `branches.DEFAULT_BRANCHES` says (KR-31).
UNSETTLED_CYPHER = """
// reader-bases:unsettled
MATCH (b:Branch {project_id: $project_id, repo_id: $repo_id})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.tip_seq IS NOT NULL
MATCH (b)-[:ASKED_BASE]->(q:LineBase)
WHERE q.seq IS NULL
   OR (q.seq IS NOT NULL AND q.epoch <> b.tip_epoch)
WITH b.name AS line, q.sha AS sha, b.tip_seq AS line_seq, max(q.asked_at) AS asked_at,
     max(q.answered_at) AS answered_at
RETURN line, sha, line_seq
ORDER BY coalesce(answered_at, datetime({epochSeconds: 0})), asked_at DESC, line, sha
LIMIT $limit
"""

#: A number is never moved within its epoch; an unknown is written only against the journal it was asked at.
RECORD_CYPHER = """
// reader-bases:record
UNWIND $rows AS row
MATCH (b:Branch {fqn: row.line_fqn})-[:ASKED_BASE]->(q:LineBase)
WHERE q.sha = row.base_sha AND (q.seq IS NULL OR q.epoch <> b.tip_epoch)
OPTIONAL MATCH (t:LineTip {fqn: b.fqn + '@' + toString(row.seq)})
WITH b, q, row, t
WHERE (row.seq = 0 AND b.tip_seq = row.line_seq)
   OR (row.seq > 0 AND t IS NOT NULL AND t.sha = row.sha AND t.epoch = b.tip_epoch)
SET q.seq = CASE WHEN row.seq = 0 THEN null ELSE t.seq END,
    q.is_tip = CASE WHEN row.seq = 0 THEN null ELSE t.sha = q.sha END,
    q.epoch = CASE WHEN row.seq = 0 THEN null ELSE t.epoch END,
    q.unknown = CASE WHEN row.seq = 0 THEN row.unknown ELSE null END,
    q.asked_seq = row.line_seq, q.answered_at = datetime()
RETURN count(DISTINCT row.line_fqn + '#' + row.base_sha) AS recorded
"""


@dataclass(frozen=True)
class ReaderBase:
    """A reader's base on a line: ``seq``/``is_tip``/``epoch`` when ``known``, ``reason`` when ``unknown``."""

    state: str
    seq: int = 0
    is_tip: bool = False
    epoch: int = 0
    reason: str = ""


@dataclass(frozen=True)
class BaseQuestion:
    """A base the sweep is to place: the first observation of ``line`` holding ``sha``."""

    line: str
    sha: str
    line_seq: int


@dataclass(frozen=True)
class BaseAnswer:
    """What git found for a :class:`BaseQuestion`: ``seq``/``sha`` the observation holding ``base_sha``, or
    ``seq`` 0 and ``unknown`` the reason none can be named."""

    line: str
    base_sha: str
    line_seq: int
    seq: int = 0
    sha: str = ""
    unknown: str = ""


def _base_fqn(line_fqn: str, sha: str) -> str:
    return f"{line_fqn}#base@{sha}"


def _answered(row: dict[str, Any], sha: str) -> ReaderBase | None:
    """What the journal or an answered question says, or None when the sweep is still to be asked."""
    tip_seq, epoch = row["tip_seq"], row["tip_epoch"]
    if row["observed"] is not None:
        return ReaderBase(state=BASE_KNOWN, seq=int(row["observed"]), is_tip=True, epoch=int(epoch))
    for asked in row["asked"]:
        if asked["seq"] is not None and asked["epoch"] == epoch:
            return ReaderBase(
                state=BASE_KNOWN, seq=int(asked["seq"]), is_tip=bool(asked["is_tip"]), epoch=int(epoch),
            )
    for asked in row["asked"]:
        if asked["seq"] is None and asked["unknown"] and asked["asked_seq"] == tip_seq:
            return ReaderBase(state=BASE_UNKNOWN, reason=str(asked["unknown"]))
    if row["asked"]:
        return ReaderBase(state=BASE_PENDING, reason=f"the branch sweep has not placed {sha[:12]} yet")
    return None


async def reader_base(store: BranchStore, *, project_id: str, repo_id: str, line: str, sha: str) -> ReaderBase:
    """The observation of ``line`` that first holds the reader's base ``sha``, or why there is none yet.

    Writes only when the base is neither named by the journal nor asked about before: the question for the sweep.
    """
    if not FULL_SHA.fullmatch(sha):
        raise ValueError(f"a reader's base is a full commit sha as git prints it, not {sha[:80]!r}")
    line_fqn = branch_fqn(project_id, repo_id, line)
    rows = await store.query(RESOLVE_CYPHER, line_fqn=line_fqn, sha=sha)
    if not rows or rows[0]["tip_seq"] is None:
        return ReaderBase(state=BASE_UNKNOWN, reason=f"the graph holds no journal of {line} in this repository")
    answered = _answered(rows[0], sha)
    if answered is not None:
        return answered
    async with store.write_transaction(LINE_BASE_LABEL) as tx:
        await tx.query(ASK_CYPHER, line_fqn=line_fqn, base_fqn=_base_fqn(line_fqn, sha), sha=sha)
    return ReaderBase(state=BASE_PENDING, reason=f"the branch sweep has not placed {sha[:12]} yet")


async def unsettled_bases(store: BranchStore, *, project_id: str, repo_id: str) -> tuple[BaseQuestion, ...]:
    """The bases of this repository's lines git is to be asked about: never answered and not found unplaceable at
    the line's current journal, or answered in an epoch that has ended. At most :data:`BASES_LIMIT`."""
    rows = await store.query(UNSETTLED_CYPHER, project_id=project_id, repo_id=repo_id, limit=BASES_LIMIT)
    return tuple(BaseQuestion(line=str(r["line"]), sha=str(r["sha"]), line_seq=int(r["line_seq"])) for r in rows)


def check_bases(bases: list[BaseAnswer]) -> None:
    """Refuse a number without the commit git found in it, and an unknown without its reason."""
    for answer in bases:
        if answer.seq > 0 and not answer.sha:
            raise ValueError(
                "a reader's base names an observation without the commit git found in it — a number is written "
                "only for what git proved",
            )
        if answer.seq <= 0 and not answer.unknown:
            raise ValueError(
                "a reader's base without an observation must say why git could not name one — an unknown is "
                "recorded with its reason, never as a silent zero",
            )


async def record_bases(tx: CypherRunner, *, project_id: str, repo_id: str, bases: list[BaseAnswer]) -> int:
    """Write what the caller found with git, inside the caller's transaction; the number of bases the store took."""
    if not bases:
        return 0
    rows = await tx.query(RECORD_CYPHER, rows=[
        {
            "line_fqn": branch_fqn(project_id, repo_id, a.line), "base_sha": a.base_sha, "line_seq": a.line_seq,
            "seq": a.seq, "sha": a.sha, "unknown": a.unknown,
        }
        for a in bases
    ])
    return int(rows[0]["recorded"]) if rows else 0
