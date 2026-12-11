"""The completion itself: positions whose check the line left unread, and the check written from git (KR-14).

## What it does not do

- It reads no git. Which files changed between the commit a verdict was checked on (P) and the one
  its line stands on (F) is the orchestrator's finding (it holds the clone), handed in as
  `CheckFinding`; a position whose clone could not be read keeps its unknown code until a pass can.
- It does not complete a position a review holds leased: that review answers on the line's code as it
  is, and a completion between its lease and its answer would refuse that answer as stale.
- It does not complete a position whose line moved again, or that a verdict rewrote, since it was
  listed: the finding is about P→F, and what was listed is no longer what stands — ``stale``.
- It does not complete a position whose entry was edited since its verdict: compare-and-set on the
  entry refuses it (``stale``), and the sweep asks about the new text as it always does.
- It does not decide what is still unknown: a remainder stays `UNKNOWN_FINGERPRINT`, and the sweep
  that runs right after it raises the state, offered to the carry (KR-12) or asked of the model. A
  position of a kind the code does not check (a decision, KR-7) gets no such request: its remainder
  stays ``check_pending`` until the symbol itself moves — the blind spot this leaves, counted on the
  panel as ``checks_pending``.

## What it does

`list_pending_checks` answers the orchestrator what to ask git: each live position on an active line
whose check holds an unknown fingerprint, with the commit it was checked on and the one its line
stands on. `complete_pending_checks` takes what git answered and, per position, fills every unknown
identity whose file did not change (`claim_measure.measured_check`), places the verdict's quotes that
lie in such files (KR-13), and writes one `change` delta of tier `measured` (`claim_measure.plan_measure`)
through `claims.apply_claim_delta` — compare-and-set, journal, read-back (R-KR-24). What the pass
could not read is recorded on the project's review state, so the panel says it (`checks_unreadable`);
beside it, how many of the project's positions still name unknown code once the pass is through —
counted from the project's lines, `checks_pending` — with the pass's time (KR-37). That number is the
pass's, not a live one: a verdict the same pass applies after this step (KR-14, "answer recorded →
applied") is counted by the next pass, and between passes the number can only have grown.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE

from graph_service.domain import described_commit
from graph_service.domain.claim_application import ground_holders
from graph_service.domain.claim_carrying import lines_of
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_measure import (
    UNKNOWN_IN_JSON,
    Measurement,
    measured_check,
    pending_identities,
    plan_measure,
)
from graph_service.domain.claim_reviews import (
    RAISE_STATEMENT_ROWS,
    REQUEST_LEASED,
    STATE_LABEL,
    line_checkout,
    review_state_fqn,
)
from graph_service.domain.claims import (
    ClaimOp,
    LineSymbol,
    StoredClaim,
    apply_claim_delta,
    line_layers,
    stored_claim,
    symbols_on_line,
)
from graph_service.domain.file_scope import anchors_for_paths
from graph_service.domain.search import REPO_SEGMENTS_CYPHER

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: Positions one pass lists for one project — the carry's own bound (`CARRY_CANDIDATES_PER_PASS`).
PENDING_CHECKS_PER_PASS: Final = 2_500

#: Live positions on the project's active lines whose check holds code never compared, oldest first —
#: none a review holds leased. Its lines are sought by `Branch(project_id, name)`, as `STILL_PENDING_CYPHER`'s:
#: from `Entity(project_id)` the listing read every node of the project (KR-38).
PENDING_CYPHER = """
// claim-measuring:pending
MATCH (b:Branch {project_id: $pid})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.status = $active
MATCH (k:KnowledgeEntry)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[on:CLAIMED_ON]->(b)
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1') AND coalesce(c.archived_at, '') = ''
  AND c.verified_fingerprints CONTAINS $unknown
  AND NOT EXISTS {
    MATCH (r:ClaimReviewRequest) WHERE r.entry_fqn = k.fqn AND r.line_fqn = b.fqn AND r.status = $leased
  }
WITH b, c ORDER BY c.updated_at, c.fqn
WITH collect({claim_fqn: c.fqn, line_fqn: b.fqn, from_sha: coalesce(c.verified_commit, '')}) AS rows
RETURN size(rows) AS total, rows[0..$limit] AS rows
"""

#: The request whose verdict each position holds — the newest journal row that names one.
ANSWERED_CYPHER = """
// claim-measuring:answered
UNWIND $claims AS f
OPTIONAL MATCH (d:ClaimDelta {claim_fqn: f})
WHERE coalesce(d.undone_at, '') = '' AND coalesce(d.request_fqn, '') <> ''
WITH f, d ORDER BY d.applied_at DESC
WITH f, head(collect(d.request_fqn)) AS request_fqn
OPTIONAL MATCH (r:ClaimReviewRequest {fqn: request_fqn})
RETURN f AS claim_fqn, coalesce(request_fqn, '') AS request_fqn, coalesce(r.answer, '') AS answer
"""

#: The positions a finding names, each with the line it stands on.
POSITIONS_CYPHER = """
// claim-measuring:positions
UNWIND $fqns AS f
MATCH (c:KnowledgeClaim {fqn: f})-[on:CLAIMED_ON]->(b:Branch)
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1') AND coalesce(c.archived_at, '') = ''
RETURN f AS fqn, b.fqn AS line_fqn, properties(c) AS claim
"""

#: What the quotes of a completed verdict left unplaced, on the request the verdict answered (KR-13).
UNANCHORED_CYPHER = """
// claim-measuring:unanchored
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
SET r.grounds_unanchored = row.unanchored
"""

#: Live positions on the project's active lines whose check still holds code never compared, counted after
#: the pass completed what it could (KR-37) — the predicate of `PENDING_CYPHER` without its two limits: a
#: position a review holds leased, and one past the listing's bound, still name unknown code. Its lines are
#: sought by `Branch(project_id, name)`, as the listing's.
STILL_PENDING_CYPHER = """
// claim-measuring:still-pending
MATCH (b:Branch {project_id: $pid})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.status = $active
MATCH (b)<-[on:CLAIMED_ON]-(c:KnowledgeClaim)
WHERE coalesce(on.incarnation, '1') = coalesce(b.incarnation, '1') AND coalesce(c.archived_at, '') = ''
  AND c.verified_fingerprints CONTAINS $unknown
RETURN count(DISTINCT c) AS pending
"""

#: What the last pass left, on the project's review state: the positions still naming unknown code and
#: what it could not ask git, as of ``checks_listed_at`` — the panel's ``checks_pending`` and
#: ``checks_unreadable`` (KR-14, KR-37).
PASS_CYPHER = """
// claim-measuring:pass
MATCH (s:KnowledgeReviewState {fqn: $fqn})
SET s.checks_pending = $pending, s.checks_unreadable = $count, s.checks_unreadable_why = $why,
    s.checks_listed_at = $now
"""


@dataclass(frozen=True)
class PendingCheck:
    """A position to complete: on which line, checked at which commit, standing at which now."""

    claim_fqn: str
    request_fqn: str
    repo_id: str
    branch: str
    from_sha: str
    to_sha: str


@dataclass(frozen=True)
class CheckFinding:
    """What git answered for one position: the paths that changed between the two commits, as the
    graph spells them — or why the clone could not say."""

    claim_fqn: str
    from_sha: str
    to_sha: str
    changed_paths: tuple[str, ...] = ()
    unreadable: str = ""


@dataclass
class MeasureReport:
    #: Positions given a delta of tier `measured`; positions holding unknown code after the pass
    #: (every file changed, or only some — the sweep asks about them); findings git could not answer;
    #: findings about a position or a line that moved since the listing.
    measured: int = 0
    still_pending: int = 0
    unreadable: int = 0
    stale: int = 0


async def list_pending_checks(
    repo: Neo4jRepository, *, project_id: str, limit: int = PENDING_CHECKS_PER_PASS,
) -> tuple[list[PendingCheck], int]:
    """The project's positions with an unfinished check, oldest first, at most ``limit`` — and how many
    stand past it."""
    answer = await repo.query(
        PENDING_CYPHER, pid=project_id, active=BRANCH_STATUS_ACTIVE, unknown=UNKNOWN_IN_JSON,
        leased=REQUEST_LEASED, limit=limit,
    )
    rows = list(answer[0].get("rows") or []) if answer else []
    lines = await lines_of(repo, {str(row["line_fqn"]) for row in rows})
    answered = await _answered(repo, [str(row["claim_fqn"]) for row in rows])
    pending = [
        PendingCheck(
            claim_fqn=str(row["claim_fqn"]), request_fqn=answered.get(str(row["claim_fqn"]), ("", ""))[0],
            repo_id=str(line.get("repo_id") or ""), branch=str(line.get("name") or ""),
            from_sha=str(row["from_sha"]), to_sha=line_checkout(line)[0],
        )
        for row in rows if (line := lines.get(str(row["line_fqn"]))) is not None
    ]
    return pending, max(0, int(answer[0].get("total") or 0) - len(rows)) if answer else 0


async def _answered(repo: Neo4jRepository, claim_fqns: Sequence[str]) -> dict[str, tuple[str, str]]:
    """Per position, the request its verdict answered and that request's answer ("" when unknown)."""
    if not claim_fqns:
        return {}
    rows = await repo.query(ANSWERED_CYPHER, claims=list(claim_fqns))
    return {str(r["claim_fqn"]): (str(r["request_fqn"] or ""), str(r["answer"] or "")) for r in rows}


@dataclass
class _Line:
    """One line's share of a completion: its record, the positions to complete, and their findings."""

    line: Mapping[str, Any]
    claims: dict[str, StoredClaim] = field(default_factory=dict)
    findings: dict[str, CheckFinding] = field(default_factory=dict)


async def complete_pending_checks(
    repo: Neo4jRepository, *, project_id: str, findings: Sequence[CheckFinding], now: datetime | None = None,
) -> MeasureReport:
    """Complete every listed check git answered for; record what the pass left and could not read (KR-14,
    KR-37)."""
    report = MeasureReport()
    unreadable = [f for f in findings if f.unreadable]
    report.unreadable = len(unreadable)
    by_line = await _still_listed(repo, [f for f in findings if not f.unreadable], report)
    roots = await project_roots(repo, project_id)
    for on_line in by_line.values():
        await _complete_line(repo, project_id, on_line, roots, report)
    await _record_pass(repo, project_id, unreadable, (now or datetime.now(UTC)).isoformat())
    return report


async def _record_pass(
    repo: Neo4jRepository, project_id: str, unreadable: Sequence[CheckFinding], stamp: str,
) -> None:
    """The project's positions still naming unknown code, counted after the completion — 0 included — and
    what the pass could not read, written on its review state with the pass's time. Counted, not summed from
    the report: the report knows only what the listing handed over (KR-37)."""
    async with repo.write_transaction(STATE_LABEL) as tx:
        [counted] = await tx.query(
            STILL_PENDING_CYPHER, pid=project_id, active=BRANCH_STATUS_ACTIVE, unknown=UNKNOWN_IN_JSON,
        )
        await tx.query(
            PASS_CYPHER, fqn=review_state_fqn(project_id), pending=int(counted["pending"]),
            count=len(unreadable), why=unreadable[0].unreadable if unreadable else "", now=stamp,
        )


async def _still_listed(
    repo: Neo4jRepository, findings: Sequence[CheckFinding], report: MeasureReport,
) -> dict[str, _Line]:
    """The findings whose position still stands as listed — checked at ``from_sha``, on a line at
    ``to_sha``, with code unknown — grouped by line; the rest counted ``stale``."""
    rows = await repo.query(POSITIONS_CYPHER, fqns=[f.claim_fqn for f in findings]) if findings else []
    positions = {str(r["fqn"]): stored_claim(r["claim"], str(r["line_fqn"])) for r in rows}
    lines = await lines_of(repo, {claim.line_fqn for claim in positions.values()})
    by_line: dict[str, _Line] = {}
    for finding in findings:
        claim = positions.get(finding.claim_fqn)
        line = lines.get(claim.line_fqn) if claim is not None else None
        if claim is None or line is None or not _as_listed(claim, line, finding):
            report.stale += 1
            continue
        on_line = by_line.setdefault(claim.line_fqn, _Line(line))
        on_line.claims[claim.fqn], on_line.findings[claim.fqn] = claim, finding
    return by_line


def _as_listed(claim: StoredClaim, line: Mapping[str, Any], finding: CheckFinding) -> bool:
    return (
        claim.check.commit == finding.from_sha and line_checkout(line)[0] == finding.to_sha
        and bool(pending_identities(claim.check))
    )


@dataclass(frozen=True)
class _LineCode:
    """What a line holds for the positions of one completion, read once."""

    #: The pending identities' symbols on the line — those the line's commit may be signed for.
    symbols: Mapping[str, LineSymbol]
    changed: Mapping[tuple[str, ...], frozenset[str]]
    #: Per position: the request its verdict came from, and what holds each of its placed quotes.
    requests: Mapping[str, str]
    holders: Mapping[str, list[LineSymbol | None]]
    #: Identities the graph does not vouch for at the line's commit (`described_commit`).
    unsigned: frozenset[str]


async def _line_code(repo: Neo4jRepository, project_id: str, on_line: _Line, roots: Sequence[str]) -> _LineCode:
    repo_id, branch = str(on_line.line.get("repo_id") or ""), str(on_line.line.get("name") or "")
    layers = await line_layers(repo, project_id=project_id, repo_id=repo_id, branch=branch)
    symbols = await symbols_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch, layers=layers,
        identities=sorted({i for claim in on_line.claims.values() for i in pending_identities(claim.check)}),
    )
    changed = await changed_spellings(repo, [f.changed_paths for f in on_line.findings.values()], layers, roots)
    answered = await _answered(repo, sorted(on_line.claims))
    holders = {
        fqn: await ground_holders(repo, project_id, on_line.line, _answer_of(answered.get(fqn, ("", ""))[1]))
        for fqn in on_line.claims
    }
    read = {h.identity: h.fingerprint for held in holders.values() for h in held if h is not None}
    unsigned = await described_commit.not_vouched(
        repo, project_id, on_line.line, line_checkout(on_line.line)[0],
        {**read, **{identity: symbol.fingerprint for identity, symbol in symbols.items()}},
    )
    return _LineCode(
        symbols={i: s for i, s in symbols.items() if i not in unsigned}, changed=changed,
        requests={fqn: answered.get(fqn, ("", ""))[0] for fqn in on_line.claims},
        holders=holders, unsigned=unsigned,
    )


async def _complete_line(
    repo: Neo4jRepository, project_id: str, on_line: _Line, roots: Sequence[str], report: MeasureReport,
) -> None:
    """Measure one line's positions against the line as it stands, and write what was measured."""
    code = await _line_code(repo, project_id, on_line, roots)
    ops: dict[str, ClaimOp] = {}
    placed: list[dict[str, Any]] = []
    for fqn, claim in on_line.claims.items():
        finding, request_fqn, holders = on_line.findings[fqn], code.requests[fqn], code.holders[fqn]
        if code.unsigned.intersection(h.identity for h in holders if h is not None):
            # A quote whose holder cannot be signed yet is placed by a later pass, once the graph
            # describes the line's commit — completing now would count it unplaced for good.
            report.still_pending += 1
            continue
        done = measured_check(claim.check, code.symbols, code.changed[finding.changed_paths], holders)
        report.still_pending += int(bool(done.still_pending))
        planned = plan_measure(claim, done, to_sha=finding.to_sha, request_fqn=request_fqn)
        if not isinstance(planned, str):
            ops[fqn] = planned
            placed += _unanchored_row(request_fqn, done)
    await _write(repo, project_id, on_line, ops, report)
    if placed:
        await repo.query(UNANCHORED_CYPHER, rows=placed)


async def changed_spellings(
    repo: Neo4jRepository, path_lists: Iterable[tuple[str, ...]], layers: Sequence[str], roots: Sequence[str],
) -> dict[tuple[str, ...], frozenset[str]]:
    """Per distinct list of paths git said changed, every spelling the graph stores them under in
    ``layers`` — reached through `file_scope`, the one road from a path to the graph (ADR-186). Shared
    by the completion (KR-14) and the confirmation of raises (`claim_confirming`, KR-17): one answer
    of git, read one way."""
    spellings: dict[tuple[str, ...], frozenset[str]] = {}
    for paths in path_lists:
        if paths not in spellings:
            anchors = await anchors_for_paths(repo, list(paths), layers, roots)
            stored = {a.path for found in anchors.values() for a in found}
            spellings[paths] = frozenset({*paths, *stored})
    return spellings


async def project_roots(repo: Neo4jRepository, project_id: str) -> list[str]:
    """The project's repository segments as the graph names them — the roots `file_scope` tries a path under."""
    return [str(r["name"]) for r in await repo.query(REPO_SEGMENTS_CYPHER, pid=project_id) if r.get("name")]


def _answer_of(answer: str) -> dict[str, Any]:
    try:
        parsed = json.loads(answer) if answer else {}
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _unanchored_row(request_fqn: str, done: Measurement) -> list[dict[str, Any]]:
    """The request's new count of unplaced quotes, when this completion placed any."""
    return [{"fqn": request_fqn, "unanchored": done.grounds_unanchored}] if request_fqn and done.grounds_placed else []


async def _write(
    repo: Neo4jRepository, project_id: str, on_line: _Line, ops: Mapping[str, ClaimOp], report: MeasureReport,
) -> None:
    """One delta per position — each its own compare-and-set — a statement's rows at a time; a refusal
    or a read-back that differs (R-KR-24) is a completion that did not happen (``stale``)."""
    line = ReviewLine.of_branch(project_id, on_line.line)
    planned = list(ops.values())
    for start in range(0, len(planned), RAISE_STATEMENT_ROWS):
        outcome = await apply_claim_delta(repo, line=line, ops=planned[start:start + RAISE_STATEMENT_ROWS])
        mismatched = set(outcome.mismatched)
        report.measured += sum(1 for a in outcome.applied if a.claim_fqn not in mismatched)
        report.stale += len(outcome.refused) + len(mismatched)
        if mismatched:
            logger.warning("claim-measuring: %d completed position(s) read back different: %s",
                           len(mismatched), sorted(mismatched))

