"""Where an anchor's work is on its line: the point (ADR-233, BR-D1).

An anchor's point — ``point_seq`` and ``point_sha`` on ``ANCHORED_IN`` — is the first observation of the
line's journal (``line_journal``, ``:LineTip``) whose tip already holds the work the entry describes. It is
set once, by the first rule that can name it, and never moved by a later pass. The branch sweep runs
:func:`settle_anchor_points` per repository; the landing pass sets the point of an entry whose work has
just arrived (``uncommitted.LANDED_CYPHER``).

The rules, by what the writer's hook said about its tree (``uncommitted``):

- **No reading** (UI, REST, a job, a client without hooks) **or** ``unknown``: the observation current when
  the anchor was written (``written_seq``; 0 — none yet — takes the line's first), once
  :data:`NO_READING_GRACE` has passed and a reading can no longer be on its way. ``unknown`` is the named
  blind spot: the hook could not read the tree, and the work may have been uncommitted.
- **A clean tree** (``read``, none of the entry's files uncommitted): the first observation, in the line's
  current epoch, whose tip IS the tree's HEAD (``uncommitted_over``).
- **Work not committed** (``read`` with files, ``overdue``): no point until the landing pass says
  ``landed``; then the observation current at that pass.
- **Written before the point existed** (no ``written_seq``): observation 0 — visible to every descendant,
  as today — unless the entry still waits for its work.

Every rule reads the anchor's own holder: an entry, or a revision of one (ADR-233, BR-D4). The reading is the
text's own — a revision that keeps a head's text before an edit keeps the reading of that text
(``revisions.HEAD_REVISION_CYPHER``), and the edited head starts with none; a revision written on another line has
none until its writer's reading reaches it (BR-4.3b-2), so it takes the no-reading rule.

A clean-tree HEAD that no observation names (unpushed, pushed under a later tip, or older than the journal)
is placed by git: graph-service holds no clone, so :func:`unplaced_work` lists such anchors with their
line's journal, the branch sweep asks git which observation first contains the HEAD
(``orchestrator_service.anchor_placement``), and :func:`place_anchors` writes what it proved — every field a
compare-and-set condition, as the re-admission of ADR-167.

What it does NOT do:
- It reads no git itself, and it never places an anchor on a guess: a HEAD git could not place stays without
  a point, and is asked about again on the next sweep.
- It decides no visibility: :mod:`graph_service.domain.visibility` compares the point with a reader's fork,
  and ``anchor_state`` keeps its meaning.
- It does not follow an anchor across incarnations: an anchor of an earlier incarnation of its branch is
  left to readmission (ADR-167).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from graph_service.domain.anchors import ANCHOR_ANCHORED, AnchorStore, holds_a_text, text_by_fqn
from graph_service.domain.uncommitted import STATE_LANDED, STATE_OVERDUE, STATE_READ, STATE_UNKNOWN

logger = logging.getLogger(__name__)

__all__ = [
    "NO_READING_GRACE", "UNPLACED_LIMIT", "AnchorPlacement", "LineObservation", "SettledPoints", "UnplacedLine",
    "UnplacedWork", "place_anchors", "settle_anchor_points", "unplaced_work",
]

#: How long after a write a reading of the writer's tree may still arrive. The hook reports a moment
#: after the write (fire-and-forget PostToolUse); ten minutes is the conservative margin (BR-3.1b,
#: 2026-12-02), and a point set earlier would be the observation of the write for an entry whose
#: reading then says it waits for its work.
NO_READING_GRACE = timedelta(minutes=10)

_WAITS = (
    f"(coalesce(k.uncommitted_state, '') IN ['{STATE_READ}', '{STATE_OVERDUE}'] "
    "AND coalesce(k.uncommitted_files, '{}') <> '{}')"
)

# Seeks as `branches.DEFAULT_BRANCHES` says (KR-31).
MIGRATE_CYPHER = f"""
// anchor-points:migrate
MATCH (b:Branch {{project_id: $project_id, repo_id: $repo_id}})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL
MATCH (k)-[a:ANCHORED_IN]->(b)
WHERE a.point_seq IS NULL AND a.written_seq IS NULL AND {holds_a_text("k")} AND NOT {_WAITS}
SET a.point_seq = 0, a.point_sha = ''
RETURN count(a) AS migrated
"""

# Seeks as `branches.DEFAULT_BRANCHES` says (KR-31).
SETTLE_CYPHER = f"""
// anchor-points:settle
MATCH (b:Branch {{project_id: $project_id, repo_id: $repo_id}})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.tip_seq IS NOT NULL
MATCH (k)-[a:ANCHORED_IN]->(b)
WHERE a.point_seq IS NULL AND coalesce(a.incarnation, '1') = coalesce(b.incarnation, '1') AND {holds_a_text("k")}
WITH b, a, coalesce(k.uncommitted_state, '') AS state, coalesce(k.uncommitted_over, '') AS over, {_WAITS} AS waits
WITH b, a, CASE
  WHEN state = '{STATE_LANDED}' THEN b.tip_seq
  WHEN state = '{STATE_READ}' AND NOT waits AND over <> '' THEN reduce(
    first = null, s IN [(b)-[:OBSERVED_TIP]->(t:LineTip) WHERE t.sha = over AND t.epoch = b.tip_epoch | t.seq] |
    CASE WHEN first IS NULL OR s < first THEN s ELSE first END)
  WHEN state IN ['', '{STATE_UNKNOWN}'] AND a.written_seq IS NOT NULL AND a.written_at IS NOT NULL
       AND datetime(a.written_at) <= datetime($cutoff)
    THEN CASE WHEN a.written_seq > 0 THEN a.written_seq ELSE 1 END
END AS seq
WHERE seq IS NOT NULL
MATCH (t:LineTip {{fqn: b.fqn + '@' + toString(seq)}})
SET a.point_seq = seq, a.point_sha = t.sha
SET a.commit_sha = CASE WHEN a.anchor_state = '{ANCHOR_ANCHORED}' THEN t.sha ELSE a.commit_sha END
RETURN count(a) AS settled
"""


@dataclass(frozen=True)
class SettledPoints:
    """What one pass over a repository's anchors did: old anchors put at observation 0, and anchors that
    got their point now. Both counted from the store's answer."""

    migrated: int
    settled: int


async def settle_anchor_points(
    store: AnchorStore, *, project_id: str, repo_id: str, now: datetime | None = None,
) -> SettledPoints:
    """Give every anchor of this repository that has no point the one its rules can now name.

    The migration runs first so that an anchor from before the release is never read by the rules of a
    new one: it has no ``written_seq`` for them to read.
    """
    moment = now or datetime.now(UTC)
    migrated = await store.query(MIGRATE_CYPHER, project_id=project_id, repo_id=repo_id)
    settled = await store.query(
        SETTLE_CYPHER, project_id=project_id, repo_id=repo_id, cutoff=(moment - NO_READING_GRACE).isoformat(),
    )
    result = SettledPoints(
        migrated=int(migrated[0]["migrated"]) if migrated else 0,
        settled=int(settled[0]["settled"]) if settled else 0,
    )
    if result.migrated or result.settled:
        logger.info(
            "anchor points: project=%s repo=%s migrated=%d settled=%d",
            project_id, repo_id, result.migrated, result.settled,
        )
    return result


_CLEAN_TREE = f"(k.uncommitted_state = '{STATE_READ}' AND NOT {_WAITS} AND coalesce(k.uncommitted_over, '') <> '')"

#: The most anchors one listing carries, newest first. A HEAD that is never pushed stays unplaced for good, and
#: one gRPC answer must not grow with them; the newest are the ones the next push is about to place.
UNPLACED_LIMIT = 2000

# Seeks as `branches.DEFAULT_BRANCHES` says (KR-31). One row however many lines: the sweep reads it whole.
UNPLACED_CYPHER = f"""
// anchor-points:unplaced
MATCH (b:Branch {{project_id: $project_id, repo_id: $repo_id}})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.tip_seq IS NOT NULL
MATCH (k)-[a:ANCHORED_IN]->(b)
WHERE a.point_seq IS NULL AND coalesce(a.incarnation, '1') = coalesce(b.incarnation, '1') AND {holds_a_text("k")}
  AND {_CLEAN_TREE}
WITH b, k ORDER BY coalesce(a.written_at, '') DESC LIMIT $limit
WITH b, k.uncommitted_over AS over, collect(k.fqn) AS entries
WITH b, collect({{over: over, entries: entries}}) AS works
RETURN collect({{
  branch: b.name, works: works,
  observations: [(b)-[:OBSERVED_TIP]->(t:LineTip) WHERE t.epoch = b.tip_epoch |
    {{seq: t.seq, sha: t.sha, move: t.move}}]
}}) AS lines
"""

PLACE_CYPHER = f"""
// anchor-points:place
UNWIND $rows AS row
MATCH (b:Branch {{project_id: $project_id, repo_id: $repo_id, name: row.branch}})
MATCH (t:LineTip {{fqn: b.fqn + '@' + toString(row.seq)}})
WHERE t.epoch = b.tip_epoch AND t.sha = row.sha
UNWIND row.entries AS entry_fqn
{text_by_fqn("entry_fqn", "entry_fqn")}
MATCH (k)-[a:ANCHORED_IN]->(b)
WHERE a.point_seq IS NULL AND coalesce(a.incarnation, '1') = coalesce(b.incarnation, '1') AND {_CLEAN_TREE}
  AND k.uncommitted_over = row.over
SET a.point_seq = t.seq, a.point_sha = t.sha
SET a.commit_sha = CASE WHEN a.anchor_state = '{ANCHOR_ANCHORED}' THEN t.sha ELSE a.commit_sha END
RETURN count(a) AS placed
"""


@dataclass(frozen=True)
class LineObservation:
    """One observation of a line's journal, as git is to be asked about it."""

    seq: int
    sha: str
    move: str


@dataclass(frozen=True)
class UnplacedWork:
    """The entries of one line written over one clean tree whose HEAD (``over``) no observation names."""

    over: str
    entries: tuple[str, ...]


@dataclass(frozen=True)
class UnplacedLine:
    """A line with such work, and its journal's current epoch in the order the server observed it."""

    branch: str
    works: tuple[UnplacedWork, ...]
    observations: tuple[LineObservation, ...]


@dataclass(frozen=True)
class AnchorPlacement:
    """The first observation of ``branch`` whose tip git proved contains ``over``. Every field is a
    compare-and-set condition: an anchor that got a point, a tree read again, or a journal that opened a new
    epoch since the listing is left as it is."""

    branch: str
    over: str
    seq: int
    sha: str
    entries: tuple[str, ...]


async def unplaced_work(store: AnchorStore, *, project_id: str, repo_id: str) -> list[UnplacedLine]:
    """Anchors of this repository's lines written over a clean tree whose HEAD the journal does not name.

    Read after :func:`settle_anchor_points`, so an anchor whose HEAD IS an observation already has its point
    and is not listed. Only the current epoch is listed: a point is never an observation of a line's earlier
    history. At most :data:`UNPLACED_LIMIT` anchors, newest first; the rest wait for a later pass.
    """
    if not project_id or not repo_id:
        raise ValueError("listing unplaced anchors needs both the project and the repository")
    rows = await store.query(UNPLACED_CYPHER, project_id=project_id, repo_id=repo_id, limit=UNPLACED_LIMIT)
    lines = rows[0]["lines"] if rows else []
    return [
        UnplacedLine(
            branch=str(line["branch"]),
            works=tuple(
                UnplacedWork(over=str(work["over"]), entries=tuple(str(e) for e in work["entries"]))
                for work in line["works"]
            ),
            observations=tuple(sorted(
                (LineObservation(seq=int(o["seq"]), sha=str(o["sha"]), move=str(o["move"] or ""))
                 for o in line["observations"]),
                key=lambda o: o.seq,
            )),
        )
        for line in lines
    ]


async def place_anchors(
    store: AnchorStore, *, project_id: str, repo_id: str, placements: list[AnchorPlacement],
) -> int:
    """Write the points the caller proved with git; returns how many anchors took one, counted by the store.

    **What this does NOT do.** It decides nothing about git — graph-service holds no clone. It cannot move a
    point already set, and it cannot place an anchor whose tree was read again since the listing.
    """
    if not project_id or not repo_id:
        raise ValueError("placing anchors needs both the project and the repository")
    if not placements:
        return 0
    for placement in placements:
        if placement.seq < 1 or not placement.sha or not placement.over:
            raise ValueError(
                f"placing anchors on {placement.branch} without an observation git proved — "
                "a point is written only because git found the work in that tip",
            )
    rows = await store.query(
        PLACE_CYPHER, project_id=project_id, repo_id=repo_id,
        rows=[
            {"branch": p.branch, "over": p.over, "seq": p.seq, "sha": p.sha, "entries": list(p.entries)}
            for p in placements
        ],
    )
    placed = int(rows[0]["placed"]) if rows else 0
    asked = sum(len(p.entries) for p in placements)
    logger.info(
        "anchor points placed by git: project=%s repo=%s placed=%d changed_since_listed=%d",
        project_id, repo_id, placed, asked - placed,
    )
    return placed
