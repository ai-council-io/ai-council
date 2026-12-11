"""A new entry compared with its neighbours (KC-2.20, R-KR-01, R-KR-03): which entries of a line are to be compared
there, and the pair tasks raised for the neighbours the vector index names (ADR-195, KC-2.19, R-KR-50).

The sweep (`claim_reviews`) marks the old base compared once and turns standing pairs; this module lists the
entries written, edited or merged in since they were last compared on a line (an edge ``PAIR_SCANNED`` holds the
text compared) and raises the pair tasks for them, through `claim_reviews.raise_pair_reviews` — the one place a pair
request is spelled. Each line compares the text it reads of an entry (ADR-233, BR-4.4d-2b): an entry with no
revision by its head, across every line at once; one with a revision on each line apart, by that line's own scope.

What it does NOT do: decide which entries resemble one — the orchestrator asks the vector index, which reads the
heads' bodies until BR-4.5 — nor which side of a pair a standing task asks about (`claim_reviews._reoriented_pairs`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_PAIR
from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE

from graph_service.domain import claim_line_text
from graph_service.domain.claim_line_text import (
    LINES_BY_FQN_CYPHER,
    TEXT_WRITTEN_AT,
    ReviewLine,
    line_scope,
    line_text_scope,
)
from graph_service.domain.claim_reviews import (
    _PAIRED,
    ACTIVE_LINES_CYPHER,
    DEFAULT_QUIET_WINDOW,
    HISTORY_TYPES,
    PAIR_ENTRIES_PER_LISTING,
    PAIR_NEIGHBOURS,
    PAIR_SCANNED,
    PAIRS_SINCE_CYPHER,
    REASON_SIMILAR_ENTRY,
    PairSpec,
    Reading,
    RequestSpec,
    _hops,
    _moment,
    _weighed,
    raise_pair_reviews,
    request_fqn,
    review_state_fqn,
)
from graph_service.domain.knowledge.revision_select import REVISED_TEXT

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import Neo4jRepository

#: The entries of the lines bound to `b` not compared with their neighbours there at their current text,
#: quiet for the window — a series of edits is one comparison. Oldest edit first. One text under both
#: listings below, so they differ in the lines they start from and in nothing else.
#: Only entries with no revision, whose text is the head's on every line: an entry with one has a text per line, and
#: is listed on each line by `TO_PAIR_REVISED_CYPHER`, which chooses it (ADR-233, BR-4.4d-2b).
_TO_PAIR_OF_THE_LINES = f"""{line_scope("b")}
WITH b, k WHERE k.revision_seq IS NULL AND NOT coalesce(k.type, '') IN $history AND {_PAIRED}
  AND toString(k.updated_at) <= $quiet_before
  AND NOT EXISTS {{
    MATCH (k)-[s:{PAIR_SCANNED}]->(b)
    WHERE s.entry_hash = k.content_hash AND s.incarnation = coalesce(b.incarnation, '1') }}
WITH DISTINCT k, b
RETURN k.fqn AS entry_fqn, b.fqn AS line_fqn, k.content_hash AS entry_hash,
       toString(k.updated_at) AS updated_at
ORDER BY updated_at, entry_fqn, line_fqn LIMIT $limit
"""

#: The listing on every active line of the project — for one no pass of KR-16 has swept yet. A project's
#: lines are sought by `Branch(project_id, name)`, which the planner takes only once the name is spoken of.
TO_PAIR_CYPHER = f"""
// claim-reviews:to-pair
MATCH (b:Branch {{project_id: $pid}})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.status = $active
{_TO_PAIR_OF_THE_LINES}"""

#: The listing on the lines the last pass served (KR-16), each sought by its fqn; a line named there that
#: is another project's, or no longer active, answers nothing.
TO_PAIR_SERVED_CYPHER = f"""
// claim-reviews:to-pair-served
MATCH (b:Branch)
USING INDEX SEEK b:Branch(fqn)
WHERE b.fqn IN $served AND b.project_id = $pid AND b.status = $active
{_TO_PAIR_OF_THE_LINES}"""

#: The entries of one line with a revision not compared there at the text the line reads (ADR-233, BR-4.4d-2b): the
#: listing `_TO_PAIR_OF_THE_LINES` leaves them out, since which text is the line's takes the line's own scope
#: (`claim_line_text.line_text_scope`'s parameters). An entry is the line's own by its revision's anchor too, and one
#: the line reads as deleted is not listed. Quiet and ordered by when the line's text was written — a branch's edit of
#: an entry written before the project compared anything is news, not the old base (`_admit_the_old_base`).
TO_PAIR_REVISED_CYPHER = f"""
// claim-reviews:to-pair-revised
MATCH (b:Branch {{fqn: $line_fqn}})
{line_scope("b", revisions=True)}
WITH b, k WHERE k.revision_seq IS NOT NULL AND NOT coalesce(k.type, '') IN $history AND {_PAIRED}
WITH DISTINCT k, b
CALL (k) {{ WITH k, {REVISED_TEXT} AS text RETURN text }}
WITH k, b, text WHERE NOT coalesce(text.tombstone, false)
WITH k, b, coalesce(text.content_hash, k.content_hash) AS entry_hash, {TEXT_WRITTEN_AT} AS updated_at
WHERE updated_at <= $quiet_before
  AND NOT EXISTS {{
    MATCH (k)-[s:{PAIR_SCANNED}]->(b)
    WHERE s.entry_hash = entry_hash AND s.incarnation = coalesce(b.incarnation, '1') }}
RETURN k.fqn AS entry_fqn, b.fqn AS line_fqn, entry_hash, updated_at
ORDER BY updated_at, entry_fqn LIMIT $limit
"""

#: What a raise needs of each entry it is asked about: its text now, whether review covers it, and
#: the lines it is anchored on — none: written before branches, visible to every reader. The text is the head's;
#: the rows it marks ``revised`` are read again on the line of the ask (`claim_line_text.pair_states_on_line`).
PAIR_ENTRY_STATES_CYPHER = f"""
// claim-reviews:pair-entry-states
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $entry_fqns
RETURN k.fqn AS entry_fqn, k.content_hash AS content_hash, toString(k.updated_at) AS updated_at,
       k.revision_seq IS NOT NULL AS revised,
       {_PAIRED} AND NOT coalesce(k.type, '') IN $history AS pairable,
       [(k)-[a:ANCHORED_IN]->(h:Branch) WHERE coalesce(a.anchor_state, '') <> 'pending' | h.fqn] AS homes,
       EXISTS {{ MATCH (k)-[a:ANCHORED_IN]->(:Branch) WHERE coalesce(a.anchor_state, '') = 'pending' }} AS pending
"""

REQUESTS_KNOWN_CYPHER = """
// claim-reviews:requests-known
MATCH (r:ClaimReviewRequest) WHERE r.fqn IN $fqns
RETURN r.fqn AS fqn
"""

MARK_PAIR_SCANNED_CYPHER = f"""
// claim-reviews:pair-scanned
UNWIND $rows AS row
MATCH (k:KnowledgeEntry {{fqn: row.entry_fqn}})
MATCH (b:Branch {{fqn: row.line_fqn}})
MERGE (k)-[s:{PAIR_SCANNED}]->(b)
SET s.entry_hash = row.entry_hash, s.incarnation = coalesce(b.incarnation, '1'), s.scanned_at = $now,
    s.silent = $silent
RETURN count(s) AS marked
"""


@dataclass(frozen=True)
class EntryToPair:
    """An entry of a line not compared with its neighbours there at this text."""

    entry_fqn: str
    line_fqn: str
    entry_hash: str


def to_pair_params(project_id: str, quiet_before: str, limit: int) -> dict[str, Any]:
    """What either listing of a project's entries to pair is asked — but for the lines, which only
    `TO_PAIR_SERVED_CYPHER` names (`$served`)."""
    return {
        "pid": project_id, "active": BRANCH_STATUS_ACTIVE, "history": sorted(HISTORY_TYPES),
        "quiet_before": quiet_before, "limit": limit, "uid": "",
    }


async def _listed_to_pair(
    repo: Neo4jRepository, asked: Mapping[str, Any], served: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """The listing on the lines ``served`` names, or on every active line where the project's state names
    none (``None``: no pass of KR-16 has written it). Two statements, chosen here: one statement taking
    either through a parameter cannot seek an index for both."""
    if served is None:
        listed = await repo.query(TO_PAIR_CYPHER, **asked)
    else:
        listed = await repo.query(TO_PAIR_SERVED_CYPHER, **asked, served=list(served))
    revised = await _listed_revised_to_pair(repo, asked, served)
    if not revised:
        return listed
    rows = sorted([*listed, *revised], key=lambda row: (
        str(row.get("updated_at") or ""), str(row["entry_fqn"]), str(row["line_fqn"]),
    ))
    return rows[:int(asked["limit"])]


async def _listed_revised_to_pair(
    repo: Neo4jRepository, asked: Mapping[str, Any], served: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """`TO_PAIR_REVISED_CYPHER` on each line the listing reads, each with its own scope — nothing asked at all of a
    project that holds no revision, whose every text is the head's (`_TO_PAIR_OF_THE_LINES` lists it whole)."""
    project_id = str(asked["pid"])
    if not await claim_line_text.project_has_revisions(repo, project_id):
        return []
    lines = await repo.query(ACTIVE_LINES_CYPHER, pid=project_id, active=asked["active"])
    rows: list[dict[str, Any]] = []
    for line in lines:
        if served is not None and line["fqn"] not in served:
            continue
        scope = await line_text_scope(repo, ReviewLine.of_branch(project_id, line))
        rows.extend(await repo.query(TO_PAIR_REVISED_CYPHER, **asked, line_fqn=line["fqn"], **scope.params()))
    return rows


async def entries_to_pair(
    repo: Neo4jRepository,
    *,
    project_id: str,
    limit: int = PAIR_ENTRIES_PER_LISTING,
    quiet_window: timedelta = DEFAULT_QUIET_WINDOW,
    now: datetime | None = None,
) -> tuple[list[EntryToPair], bool]:
    """The (entry, line) pairs to compare, oldest edit first, and whether more wait — and, a write, the
    old base the listing meets marked compared silently (`_admit_the_old_base`), so the next one skips it.

    Nothing before the first comparing pass has marked the old base (`_initialise_pair_scans`):
    listing then would hand out the whole base as new.

    Only on the lines the project's last pass served (KR-16, `SERVED_LINES_CYPHER`) — the sweep runs
    just before the pairing, in the same activity — so an idle line's entries wait, uncompared and not
    lost, until work on it resumes. Filtered here, not by the caller: the listing hands out the oldest
    edits first, and entries of an idle line dropped after it would head every listing.
    """
    since = await repo.query(PAIRS_SINCE_CYPHER, fqn=review_state_fqn(project_id))
    if not since or not since[0]["pairs_since"]:
        return [], False
    at = now or datetime.now(UTC)
    asked = to_pair_params(project_id, (at - quiet_window).isoformat(), limit + 1)
    rows = await _listed_to_pair(repo, asked, since[0]["served"])
    news = await _admit_the_old_base(repo, rows[:limit], str(since[0]["pairs_since"]), at)
    items = [EntryToPair(str(row["entry_fqn"]), str(row["line_fqn"]), str(row["entry_hash"] or "")) for row in news]
    return items, len(rows) > limit


async def _admit_the_old_base(
    repo: Neo4jRepository, rows: Sequence[Mapping[str, Any]], pairs_since: str, at: datetime,
) -> list[Mapping[str, Any]]:
    """``rows`` without the old base, which is marked compared silently on its line (KR-23).

    An entry whose text predates the project's first comparing pass is the old base wherever it shows
    up — the world before the first sweep is not news (KC-2.20). The first pass marks the base it finds;
    an entry that reaches a line only later (its anchor waited for its writer's commit, R-KR-54) is
    marked here, the same way. An entry edited since is news and compared aloud. 2026-10-28 on the
    stand: a commit landed the anchors of 239 entries written before October, and the next pass
    compared them aloud — 636 pairs, most between two entries of August.
    """
    since = _moment(pairs_since)
    old = [row for row in rows if _predates(row, since)]
    if old:
        scanned = [
            {"entry_fqn": row["entry_fqn"], "line_fqn": row["line_fqn"], "entry_hash": row["entry_hash"]}
            for row in old
        ]
        async with repo.write_transaction() as tx:
            await tx.query(MARK_PAIR_SCANNED_CYPHER, rows=scanned, now=at.isoformat(), silent=True)
    return [row for row in rows if not _predates(row, since)]


def _predates(row: Mapping[str, Any], since: datetime | None) -> bool:
    """Whether a listed entry was last edited before ``since`` — False when either time is unknown."""
    written = _moment(str(row.get("updated_at") or ""))
    return written is not None and since is not None and written < since


@dataclass(frozen=True)
class PairAsk:
    """An entry to compare on a line, with the nearest neighbours the vector index named for it."""

    entry_fqn: str
    line_fqn: str
    entry_hash: str
    candidates: tuple[tuple[str, float], ...] = ()
    #: What the sweep read (KR-9): the pair task this ask raises carries the weight of the entry it
    #: asks about. None — no reading, and no weight is written.
    reading: Reading | None = None


@dataclass
class PairOutcome:
    compared: int = 0
    raised: int = 0
    already: int = 0
    obsoleted: int = 0
    #: Entries whose text changed since they were listed, or that review stopped covering.
    moved: int = 0


async def raise_pair_candidates(
    repo: Neo4jRepository,
    *,
    project_id: str,
    asks: Sequence[PairAsk],
    quiet_window: timedelta = DEFAULT_QUIET_WINDOW,
    now: datetime | None = None,
) -> PairOutcome:
    """Raise a pair task for the `PAIR_NEIGHBOURS` closest neighbours each line can see, and record
    each entry compared at the text it was asked about (KC-2.20).

    A neighbour counts when review covers it, it is not history, and a reader of the line sees it —
    anchored on a line the reader draws from, or on none at all. Each task asks about the newer of
    its two entries, which may be the neighbour (`PairSpec.newer_first`); a pair asked the other way
    round at the same two texts — before that rule — is not asked again. An entry whose text moved
    since it was listed is neither asked about nor recorded: the next listing hands it out at its
    new text. The record is written after the requests are, so a raise that failed records nothing.
    """
    outcome = PairOutcome()
    if not asks:
        return outcome
    at = now or datetime.now(UTC)
    wanted = sorted({a.entry_fqn for a in asks} | {f for a in asks for f, _ in a.candidates})
    states = {
        str(row["entry_fqn"]): row for row in await repo.query(
            PAIR_ENTRY_STATES_CYPHER, entry_fqns=wanted, history=sorted(HISTORY_TYPES), uid="",
        )
    }
    lines, on_lines = await _pair_states_by_line(repo, project_id, asks, states)
    chosen: dict[str, list[PairSpec]] = {}
    scanned: list[dict[str, str]] = []
    asked: set[frozenset[str]] = set()
    for ask in asks:
        states = on_lines.get(ask.line_fqn, {})
        state = states.get(ask.entry_fqn)
        line = lines.get(ask.line_fqn)
        if (
            state is None or line is None or not state.get("pairable")
            or str(state.get("content_hash") or "") != ask.entry_hash
        ):
            outcome.moved += 1
            continue
        hops = set(await _hops(repo, project_id, line))
        neighbours = []
        for fqn, _score in sorted(ask.candidates, key=lambda c: (-c[1], c[0])):
            other = states.get(fqn)
            if fqn == ask.entry_fqn or other is None or not other.get("pairable") or other.get("pending"):
                continue
            homes = {str(h) for h in other.get("homes") or ()}
            if homes and not homes & hops:
                continue
            pair = frozenset((ask.entry_fqn, fqn))
            if pair in asked:
                continue
            # Asked about the newer of the two — of two entries new in one pass, the older is listed
            # first, and it is not the one the task is about.
            neighbours.append(_weighed(ask.reading, PairSpec(
                entry_fqn=ask.entry_fqn, entry_hash=ask.entry_hash,
                other_entry_fqn=fqn, other_entry_hash=str(other.get("content_hash") or ""),
                written_at=str(state.get("updated_at") or ""),
                other_written_at=str(other.get("updated_at") or ""),
            ).newer_first()))
            if len(neighbours) == PAIR_NEIGHBOURS:
                break
        kept = await _not_asked_the_other_way(repo, project_id, line, neighbours)
        asked.update(frozenset((p.entry_fqn, p.other_entry_fqn)) for p in kept)
        chosen.setdefault(ask.line_fqn, []).extend(kept)
        scanned.append({"entry_fqn": ask.entry_fqn, "line_fqn": ask.line_fqn, "entry_hash": ask.entry_hash})
    for line_fqn, pairs in chosen.items():
        raised, already, obsoleted = await raise_pair_reviews(
            repo, project_id=project_id, line=lines[line_fqn], pairs=pairs,
            quiet_window=quiet_window, now=at,
        )
        outcome.raised += raised
        outcome.already += already
        outcome.obsoleted += obsoleted
    if scanned:
        async with repo.write_transaction() as tx:
            rows = await tx.query(MARK_PAIR_SCANNED_CYPHER, rows=scanned, now=at.isoformat(), silent=False)
        outcome.compared = int(rows[0]["marked"] or 0) if rows else 0
    return outcome


async def _pair_states_by_line(
    repo: Neo4jRepository, project_id: str, asks: Sequence[PairAsk], heads: Mapping[str, Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any]], dict[str, dict[str, Mapping[str, Any]]]]:
    """The lines asked on, by FQN, and for each the states of its asks' entries and their neighbours as that line
    reads them (`claim_line_text.pair_states_on_line`); a line the graph no longer holds reads none."""
    lines: dict[str, Mapping[str, Any]] = {
        str(row["fqn"]): row
        for row in await repo.query(LINES_BY_FQN_CYPHER, line_fqns=sorted({a.line_fqn for a in asks}))
    }
    on_lines: dict[str, dict[str, Mapping[str, Any]]] = {}
    for line_fqn in sorted({a.line_fqn for a in asks} & set(lines)):
        wanted = {f for a in asks if a.line_fqn == line_fqn for f in (a.entry_fqn, *(c for c, _ in a.candidates))}
        on_lines[line_fqn] = await claim_line_text.pair_states_on_line(
            repo, ReviewLine.of_branch(project_id, lines[line_fqn]), heads, wanted,
        )
    return lines, on_lines


async def _not_asked_the_other_way(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], pairs: Sequence[PairSpec],
) -> list[PairSpec]:
    """The pairs not already asked with the two entries the other way round, at the same two texts."""
    if not pairs:
        return []
    reverse = {
        request_fqn(project_id, RequestSpec(
            entry_fqn=p.other_entry_fqn, line_fqn=str(line["fqn"]),
            incarnation=str(line.get("incarnation") or "1"), entry_hash=p.other_entry_hash,
            code_signature="", reasons=(REASON_SIMILAR_ENTRY,), not_before="",
            task=KNOWLEDGE_REVIEW_TASK_PAIR, other_entry_fqn=p.entry_fqn, other_entry_hash=p.entry_hash,
        )): p
        for p in pairs
    }
    known = {
        str(row["fqn"]) for row in await repo.query(REQUESTS_KNOWN_CYPHER, fqns=sorted(reverse))
    }
    return [p for fqn, p in reverse.items() if fqn not in known]
