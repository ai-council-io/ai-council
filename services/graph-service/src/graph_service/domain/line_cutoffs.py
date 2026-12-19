"""Where a branch left each of its ancestors, and when a merge reached its target (ADR-233, BR-D2; BR-3.2).

Both are numbers of a line's journal (``line_journal``, ``:LineTip``), never clocks:

- ``(X)-[:FORKED_AT {sha, seq, is_tip, epoch}]->(L)`` for a live branch X and every line L on its
  ``BRANCHED_FROM`` chain: ``sha`` is ``merge-base(X, L)``, ``seq`` the first observation of L whose tip holds
  it, ``is_tip`` whether it IS that tip, ``epoch`` the journal's epoch the number belongs to. Each ancestor
  directly, never through the chain.
- ``merge_seq``/``merge_epoch`` on ``MERGED_INTO``: the first observation of the target holding the merge.

graph-service holds no clone. :func:`unsettled_cutoffs` lists what moved since an answer was recorded — a fork
whose branch tip or line journal moved, a merge never placed, a reader's base no answer holds
(``reader_bases``) — with the journals; the branch sweep asks git
(``orchestrator_service.line_cutoffs``) and :func:`record_cutoffs` writes what it found, every field a
compare-and-set condition. A fork git could not name is recorded UNKNOWN (``seq`` NULL, ``unknown`` the
reason) against the tips it was asked at, so it is asked again only when one of them moves. A merge is placed
once and never moved; one git could not place is marked with the target's journal at the time
(``merge_asked_seq``) and asked again when the target moves.

What it does NOT do:
- It decides no visibility: :mod:`graph_service.domain.visibility` reads these numbers and compares a point
  or a merge with a fork.
- It keeps no fork of a branch that is no longer live: a merged or deleted branch's edges stay as they were,
  and a line that left the chain loses its edge on the next record.
"""

from __future__ import annotations

import logging
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE, SHALLOW_HISTORY_REASON

from graph_service.domain.anchor_points import LineObservation
from graph_service.domain.branches import _writing_branch_graph, branch_fqn
from graph_service.domain.reader_bases import BaseAnswer, BaseQuestion, check_bases, record_bases, unsettled_bases

if TYPE_CHECKING:
    from graph_service.domain.branches import BranchStore, CypherRunner

logger = logging.getLogger(__name__)

__all__ = [
    "CUTOFFS_LIMIT", "CutoffAnswers", "ForkAnswer", "ForkQuestion", "LineJournal", "MergeAnswer", "MergeQuestion",
    "RecordedCutoffs", "UnsettledCutoffs", "record_cutoffs", "unsettled_cutoffs",
]

#: The most forks, and separately the most merges, one listing carries. One gRPC answer must not grow with a
#: repository's branches; the rest are listed on the next pass, after these are recorded.
CUTOFFS_LIMIT = 2000

# Seeks as `branches.DEFAULT_BRANCHES` says (KR-31).
FORKS_CYPHER = f"""
// line-cutoffs:forks
MATCH (x:Branch {{project_id: $project_id, repo_id: $repo_id}})
USING INDEX SEEK x:Branch(project_id, name)
WHERE x.name IS NOT NULL AND x.status = '{BRANCH_STATUS_ACTIVE}' AND coalesce(x.tip_sha, '') <> ''
MATCH (x)-[:BRANCHED_FROM*1..]->(l:Branch)
WHERE l <> x AND l.tip_seq IS NOT NULL AND coalesce(l.tip_sha, '') <> ''
WITH DISTINCT x, l
OPTIONAL MATCH (x)-[f:FORKED_AT]->(l)
WITH x, l, f
WHERE f IS NULL OR f.branch_tip <> x.tip_sha OR f.line_seq <> l.tip_seq
   OR f.seq IS NULL OR f.retry IS NOT NULL OR f.branch_seq IS NULL OR f.branch_seq <> x.tip_seq
RETURN x.name AS branch, x.tip_sha AS branch_tip, l.name AS line, l.tip_seq AS line_seq
ORDER BY coalesce(f.updated_at, datetime({{epochSeconds: 0}})), coalesce(x.reader_seen_at, '') DESC, branch, line
LIMIT $limit
"""

MERGES_CYPHER = """
// line-cutoffs:merges
MATCH (t:Branch {project_id: $project_id, repo_id: $repo_id})
USING INDEX SEEK t:Branch(project_id, name)
WHERE t.name IS NOT NULL AND t.tip_seq IS NOT NULL
MATCH (s:Branch)-[m:MERGED_INTO]->(t)
WHERE m.merge_seq IS NULL AND coalesce(m.merge_asked_seq, -1) <> t.tip_seq
WITH s, t, CASE WHEN coalesce(m.merge_commit_sha, '') <> '' THEN m.merge_commit_sha
                ELSE coalesce(s.tip_sha, '') END AS work
WHERE work <> ''
RETURN s.fqn AS source_fqn, t.name AS target, work, t.tip_seq AS target_seq
ORDER BY target, source_fqn
LIMIT $limit
"""

JOURNALS_CYPHER = """
// line-cutoffs:journals
UNWIND $lines AS line_fqn
MATCH (b:Branch {fqn: line_fqn})
WHERE b.tip_seq IS NOT NULL
RETURN b.name AS line, b.tip_seq AS tip_seq, coalesce(b.tip_sha, '') AS tip_sha,
       [(b)-[:OBSERVED_TIP]->(t:LineTip) WHERE t.epoch = b.tip_epoch | {seq: t.seq, sha: t.sha, move: t.move}]
       AS observations
"""

#: A line that left a branch's chain is no fork of it any more: its edge goes in the statement that records.
RECORD_FORKS_CYPHER = """
// line-cutoffs:record-forks
CALL {
  MATCH (x:Branch {project_id: $project_id, repo_id: $repo_id})-[old:FORKED_AT]->(o:Branch)
  WHERE NOT EXISTS { MATCH (x)-[:BRANCHED_FROM*1..]->(o) }
  DELETE old
  RETURN count(old) AS pruned
}
UNWIND $rows AS row
MATCH (x:Branch {fqn: row.branch_fqn})
MATCH (l:Branch {fqn: row.line_fqn})
WHERE x.status = $active AND x.tip_sha = row.branch_tip AND l.tip_seq = row.line_seq
  AND EXISTS { MATCH (x)-[:BRANCHED_FROM*1..]->(l) }
OPTIONAL MATCH (t:LineTip {fqn: l.fqn + '@' + toString(row.seq)})
WITH x, l, row, t
WHERE row.seq = 0 OR (t IS NOT NULL AND t.sha = row.sha AND t.epoch = l.tip_epoch)
MERGE (x)-[f:FORKED_AT]->(l)
WITH x, l, f, row, t,
     row.seq = 0 AND row.unknown STARTS WITH $shallow_reason
       AND f.seq IS NOT NULL AND f.epoch = l.tip_epoch
       AND (f.branch_epoch IS NULL OR f.branch_epoch = x.tip_epoch)
       AND (f.branch_tip = x.tip_sha OR (f.branch_seq IS NOT NULL AND NOT EXISTS {
         MATCH (x)-[:OBSERVED_TIP]->(moved:LineTip)
         WHERE moved.seq > f.branch_seq AND moved.move <> 'forward'
       }))
       AND NOT EXISTS {
         MATCH (l)-[:OBSERVED_TIP]->(moved:LineTip)
         WHERE moved.seq > f.line_seq AND moved.move <> 'forward'
       } AS keep
SET f.sha = CASE WHEN keep THEN f.sha ELSE row.fork_sha END,
    f.seq = CASE WHEN keep THEN f.seq WHEN row.seq = 0 THEN null ELSE t.seq END,
    f.is_tip = CASE WHEN keep THEN f.is_tip WHEN row.seq = 0 THEN null ELSE t.sha = row.fork_sha END,
    f.epoch = CASE WHEN keep THEN f.epoch WHEN row.seq = 0 THEN null ELSE t.epoch END,
    f.unknown = CASE WHEN row.seq = 0 AND NOT coalesce(keep, false) THEN row.unknown ELSE null END,
    f.retry = CASE WHEN keep THEN row.unknown ELSE null END,
    f.branch_epoch = x.tip_epoch, f.branch_seq = x.tip_seq,
    f.branch_tip = row.branch_tip, f.line_seq = row.line_seq, f.updated_at = datetime()
RETURN count(f) AS recorded
"""

RECORD_MERGES_CYPHER = """
// line-cutoffs:record-merges
UNWIND $rows AS row
MATCH (t:Branch {fqn: row.target_fqn})
MATCH (s:Branch {fqn: row.source_fqn})-[m:MERGED_INTO]->(t)
WHERE m.merge_seq IS NULL
OPTIONAL MATCH (o:LineTip {fqn: t.fqn + '@' + toString(row.seq)})
WITH t, m, row, o
WHERE (row.seq = 0 AND t.tip_seq = row.target_seq)
   OR (row.seq > 0 AND o IS NOT NULL AND o.sha = row.sha AND o.epoch = t.tip_epoch)
SET m.merge_seq = CASE WHEN row.seq = 0 THEN null ELSE o.seq END,
    m.merge_epoch = CASE WHEN row.seq = 0 THEN null ELSE o.epoch END,
    m.merge_asked_seq = row.target_seq,
    m.merge_unknown = CASE WHEN row.seq = 0 THEN row.unknown ELSE null END
RETURN count(m) AS recorded
"""


@dataclass(frozen=True)
class ForkQuestion:
    """A live branch and a line on its chain whose fork was not recorded against their current tips."""

    branch: str
    branch_tip: str
    line: str
    line_seq: int


@dataclass(frozen=True)
class MergeQuestion:
    """A merge not placed on its target's journal: ``work`` is the commit to look for."""

    source_fqn: str
    target: str
    work: str
    target_seq: int


@dataclass(frozen=True)
class LineJournal:
    """A line's journal, current epoch only, ascending by ``seq``."""

    line: str
    tip_seq: int
    tip_sha: str
    observations: tuple[LineObservation, ...]


@dataclass(frozen=True)
class UnsettledCutoffs:
    forks: tuple[ForkQuestion, ...] = ()
    merges: tuple[MergeQuestion, ...] = ()
    journals: tuple[LineJournal, ...] = ()
    bases: tuple[BaseQuestion, ...] = ()


@dataclass(frozen=True)
class ForkAnswer:
    """What git found for a :class:`ForkQuestion`: ``seq``/``sha`` the observation holding ``fork_sha``, or
    ``seq`` 0 and ``unknown`` the reason none can be named."""

    branch: str
    branch_tip: str
    line: str
    line_seq: int
    fork_sha: str = ""
    seq: int = 0
    sha: str = ""
    unknown: str = ""


@dataclass(frozen=True)
class MergeAnswer:
    """What git found for a :class:`MergeQuestion`, in the same two shapes as :class:`ForkAnswer`."""

    source_fqn: str
    target: str
    target_seq: int
    seq: int = 0
    sha: str = ""
    unknown: str = ""


@dataclass(frozen=True)
class RecordedCutoffs:
    """Answers the graph took, counted by the store; the rest moved since the listing."""

    forks: int = 0
    merges: int = 0
    changed_since_listed: int = 0
    bases: int = 0


def _journal(row: dict[str, Any]) -> LineJournal:
    return LineJournal(
        line=str(row["line"]), tip_seq=int(row["tip_seq"]), tip_sha=str(row["tip_sha"]),
        observations=tuple(sorted(
            (LineObservation(seq=int(o["seq"]), sha=str(o["sha"]), move=str(o["move"] or ""))
             for o in row["observations"]),
            key=lambda o: o.seq,
        )),
    )


async def unsettled_cutoffs(store: BranchStore, *, project_id: str, repo_id: str) -> UnsettledCutoffs:
    """The forks and merges of this repository git is to be asked about, with the journals of their lines.

    A fork is listed when it was never recorded, or recorded against a branch tip or a line journal that has
    moved since; a merge when it was never placed, and was not found unplaceable at the target's current
    journal. At most :data:`CUTOFFS_LIMIT` of each, never-recorded forks first.
    """
    if not project_id or not repo_id:
        raise ValueError("listing line cutoffs needs both the project and the repository")
    params = {"project_id": project_id, "repo_id": repo_id, "limit": CUTOFFS_LIMIT}
    fork_rows = await store.query(FORKS_CYPHER, **params)
    merge_rows = await store.query(MERGES_CYPHER, **params)
    forks = tuple(
        ForkQuestion(branch=str(r["branch"]), branch_tip=str(r["branch_tip"]), line=str(r["line"]),
                     line_seq=int(r["line_seq"]))
        for r in fork_rows
    )
    merges = tuple(
        MergeQuestion(source_fqn=str(r["source_fqn"]), target=str(r["target"]), work=str(r["work"]),
                      target_seq=int(r["target_seq"]))
        for r in merge_rows
    )
    bases = await unsettled_bases(store, project_id=project_id, repo_id=repo_id)
    lines = sorted({f.line for f in forks} | {m.target for m in merges} | {b.line for b in bases})
    journal_rows = await store.query(
        JOURNALS_CYPHER, lines=[branch_fqn(project_id, repo_id, line) for line in lines],
    ) if lines else []
    return UnsettledCutoffs(
        forks=forks, merges=merges, journals=tuple(_journal(r) for r in journal_rows), bases=bases,
    )


@dataclass(frozen=True)
class CutoffAnswers:
    """Everything the sweep found with git for one repository, sent in one record."""

    forks: tuple[ForkAnswer, ...] = ()
    merges: tuple[MergeAnswer, ...] = ()
    bases: tuple[BaseAnswer, ...] = ()


def _checked(answers: CutoffAnswers) -> None:
    for answer in [*answers.forks, *answers.merges]:
        found = answer.fork_sha if isinstance(answer, ForkAnswer) else answer.sha
        if answer.seq > 0 and not (answer.sha and found):
            raise ValueError(
                "a cutoff names an observation without the commit git found in it — a number is written only "
                "for what git proved",
            )
        if answer.seq <= 0 and not answer.unknown:
            raise ValueError(
                "a cutoff without an observation must say why git could not name one — an unknown is recorded "
                "with its reason, never as a silent zero",
            )
    check_bases(list(answers.bases))


async def _write_answers(
    tx: CypherRunner, *, project_id: str, repo_id: str, answers: CutoffAnswers,
) -> RecordedCutoffs:
    fork_rows = await tx.query(
        RECORD_FORKS_CYPHER, project_id=project_id, repo_id=repo_id, active=BRANCH_STATUS_ACTIVE,
        shallow_reason=SHALLOW_HISTORY_REASON,
        rows=[
            {**asdict(a), "branch_fqn": branch_fqn(project_id, repo_id, a.branch),
             "line_fqn": branch_fqn(project_id, repo_id, a.line)}
            for a in answers.forks
        ],
    )
    merge_rows = await tx.query(RECORD_MERGES_CYPHER, rows=[
        {**asdict(a), "target_fqn": branch_fqn(project_id, repo_id, a.target)} for a in answers.merges
    ]) if answers.merges else []
    took_bases = await record_bases(tx, project_id=project_id, repo_id=repo_id, bases=list(answers.bases))
    took_forks = int(fork_rows[0]["recorded"]) if fork_rows else 0
    took_merges = int(merge_rows[0]["recorded"]) if merge_rows else 0
    sent = len(answers.forks) + len(answers.merges) + len(answers.bases)
    return RecordedCutoffs(
        forks=took_forks, merges=took_merges, bases=took_bases,
        changed_since_listed=sent - took_forks - took_merges - took_bases,
    )


async def record_cutoffs(
    store: BranchStore, *, project_id: str, repo_id: str, answers: CutoffAnswers,
) -> RecordedCutoffs:
    """Write what the caller found with git, compare-and-set; returns what the store took.

    **What this does NOT do.** It decides nothing about git — graph-service holds no clone. It does not move a
    merge already placed, and it does not record a fork against tips that moved since the listing.
    """
    if not project_id or not repo_id:
        raise ValueError("recording line cutoffs needs both the project and the repository")
    _checked(answers)
    async with _writing_branch_graph(store, project_id) as tx:
        recorded = await _write_answers(tx, project_id=project_id, repo_id=repo_id, answers=answers)
    logger.info(
        "line cutoffs recorded: project=%s repo=%s forks=%d merges=%d bases=%d changed_since_listed=%d",
        project_id, repo_id, recorded.forks, recorded.merges, recorded.bases, recorded.changed_since_listed,
    )
    return recorded
