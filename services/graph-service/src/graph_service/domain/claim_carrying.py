"""The carry itself: the requests a sweep offered, and the verdicts it writes on a new commit (KR-12).

## What it does not do

- It reads no file. Whether a candidate's quotes are still in the code is the orchestrator's finding
  (it holds the clone), handed in as `CarryFinding`; a candidate it found nothing for stays offered
  until it does, and after the code task's quiet window (KR-6) the model takes it like any other.
- It judges nothing about the verdict: the rule is `claim_carry`'s, and the write is
  `claims.apply_claim_delta`'s — compare-and-set on the entry's text and on the position, a journal
  row, the read-back (R-KR-24). A carry refused by either stays a request the model answers.
- It does not race a run cleanly: a candidate a run leased between the listing and the carry is
  answered by the model, and one leased between the delta and the closing keeps the carried
  position — the model's verdict then reads a position that moved and is not applied (`superseded`).
  The six-hour wait of a code task (KR-6) is what keeps that window empty in practice.

## What it does

`list_carry_candidates` answers what the orchestrator needs to read: each offered request's line, the
commit the carry would stand on, the verdict's ``code``/``diff`` quotes and the files of the symbols
it read (where a diff quote naming no file is looked for). `carry_claim_reviews` takes what the
orchestrator found and, per request still offered on a line still at that commit, writes the verdict
on the new commit (`claim_carry.plan_carry`) and closes the request with `CAUSE_CARRIED`; a quote not
found, a position that moved, an entry edited since — the request stays, marked ``refused`` with the
cause, and the model answers it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE

from graph_service.domain import described_commit
from graph_service.domain.claim_carry import (
    CARRY_CANDIDATE,
    CARRY_CANDIDATES_PER_PASS,
    CARRY_CARRIED,
    CARRY_REFUSED,
    CAUSE_CARRIED,
    code_grounds,
    moved_identities,
    plan_carry,
)
from graph_service.domain.claim_confirm import CONFIRMED, git_trusted_code
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_reviews import (
    RAISE_STATEMENT_ROWS,
    REQUEST_LABEL,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    line_checkout,
)
from graph_service.domain.claims import (
    ClaimOp,
    Ground,
    StoredClaim,
    apply_claim_delta,
    claim_fqn_for,
    fingerprints_on_line,
    stored_claim,
    symbols_on_line,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from graph_service.repository import Neo4jRepository

logger = logging.getLogger(__name__)

#: Why a candidate git confirmed has nothing left to carry: every identity the graph says moved sits in a
#: file git says did not change (KR-17) — the shift was the graph's.
CARRY_NOTHING_MOVED = "the graph moved what git did not"

#: The project's offered requests git confirmed (KR-17), oldest first, and how many there are.
CANDIDATES_CYPHER = """
// claim-carrying:candidates
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status = $pending AND r.carry = $candidate AND coalesce(r.task, $code) = $code
  AND r.git_verdict = $confirmed
WITH r ORDER BY r.raised_at, r.fqn
WITH collect(r) AS offered
RETURN size(offered) AS total,
       [r IN offered[0..$limit] | {fqn: r.fqn, entry_fqn: r.entry_fqn, line_fqn: r.line_fqn,
        incarnation: coalesce(r.incarnation, '1'), sha: coalesce(r.carry_sha, '')}] AS rows
"""

#: The requests a finding names, as they stand now.
REQUESTS_CYPHER = """
// claim-carrying:requests
UNWIND $fqns AS f
MATCH (r:ClaimReviewRequest {fqn: f}) WHERE r.project_id = $pid
RETURN r.fqn AS fqn, r.status AS status, coalesce(r.carry, '') AS carry, r.entry_fqn AS entry_fqn,
       r.line_fqn AS line_fqn, coalesce(r.incarnation, '1') AS incarnation, coalesce(r.carry_sha, '') AS sha,
       coalesce(r.git_verdict, '') AS git_verdict, coalesce(r.git_settled, []) AS settled
"""

#: The lines of the candidates, as `line_checkout` reads a line.
LINES_CYPHER = """
// claim-carrying:lines
MATCH (b:Branch) WHERE b.fqn IN $fqns
RETURN b.fqn AS fqn, b.repo_id AS repo_id, b.name AS name, coalesce(b.incarnation, '1') AS incarnation,
       coalesce(b.tip_sha, '') AS tip_sha, coalesce(b.overlay_sha, '') AS overlay_sha,
       coalesce(b.tip_committed_at, '') AS tip_committed_at,
       coalesce(b.overlay_computed_at, '') <> '' AS has_overlay,
       toLower(toString(coalesce(b.is_base, ''))) = 'true' AS is_base
"""

POSITIONS_CYPHER = """
// claim-carrying:positions
UNWIND $fqns AS f
MATCH (c:KnowledgeClaim {fqn: f})
RETURN f AS fqn, properties(c) AS claim
"""

#: A request whose verdict was carried: closed, as a request is closed without review, with its cause.
CLOSE_CARRIED_CYPHER = """
// claim-carrying:close-carried
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $pending AND r.carry = $candidate
SET r.status = $obsolete, r.cause = $cause, r.carry = $carried, r.carry_delta = row.delta, r.obsoleted_at = $now
REMOVE r.waiting_for
RETURN count(r) AS closed
"""

#: A carry refused: the request stays for the model, and says why it was not carried.
REFUSE_CARRY_CYPHER = """
// claim-carrying:refuse
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $pending AND r.carry = $candidate
SET r.carry = $refused, r.carry_refused = row.why
RETURN count(r) AS refused
"""


@dataclass(frozen=True)
class Candidate:
    """An offered request as the orchestrator reads it: where, at which commit, which quotes."""

    request_fqn: str
    entry_fqn: str
    repo_id: str
    branch: str
    sha: str
    grounds: tuple[Ground, ...]
    #: The files of the symbols the verdict read, as the graph names them (from the project's root).
    files: tuple[str, ...]


@dataclass(frozen=True)
class CarryFinding:
    """What the orchestrator found for one candidate: every quote at its commit — or why not."""

    request_fqn: str
    found: bool
    why: str = ""


@dataclass
class CarryReport:
    #: Verdicts written on the new commit; carries refused (the model answers); candidates no longer
    #: to carry — taken by a run, closed, or on a line that moved on since they were offered.
    carried: int = 0
    refused: int = 0
    stale: int = 0


async def list_carry_candidates(
    repo: Neo4jRepository, *, project_id: str, limit: int = CARRY_CANDIDATES_PER_PASS,
) -> tuple[list[Candidate], int]:
    """The project's offered requests, oldest first, at most ``limit`` — and how many stand past it."""
    answer = await repo.query(
        CANDIDATES_CYPHER, pid=project_id, pending=REQUEST_PENDING, candidate=CARRY_CANDIDATE,
        code=KNOWLEDGE_REVIEW_TASK_CODE, confirmed=CONFIRMED, limit=limit,
    )
    if not answer:
        return [], 0
    rows = list(answer[0].get("rows") or [])
    lines = await lines_of(repo, {str(row["line_fqn"]) for row in rows})
    positions = await _positions(repo, project_id, rows)
    files = await _files_read(repo, project_id, lines, rows, positions)
    candidates = [
        _candidate(row, lines.get(str(row["line_fqn"]), {}), positions.get(str(row["fqn"])), files)
        for row in rows
    ]
    return candidates, max(0, int(answer[0].get("total") or 0) - len(rows))


def _candidate(
    row: Mapping[str, Any], line: Mapping[str, Any], claim: StoredClaim | None, files: Mapping[str, str],
) -> Candidate:
    """A candidate whose position is gone carries no quote: the orchestrator finds nothing, and the
    carry is refused with the cause."""
    read = claim.checked_symbols if claim is not None else ()
    return Candidate(
        request_fqn=str(row["fqn"]), entry_fqn=str(row["entry_fqn"]),
        repo_id=str(line.get("repo_id") or ""), branch=str(line.get("name") or ""), sha=str(row["sha"]),
        grounds=code_grounds(claim) if claim is not None else (),
        files=tuple(sorted({files[i] for i in read if files.get(i)})),
    )


async def lines_of(repo: Neo4jRepository, line_fqns: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The lines named, as `claim_reviews.line_checkout` reads a line — keyed by FQN."""
    wanted = sorted(set(line_fqns))
    return {str(row["fqn"]): dict(row) for row in await repo.query(LINES_CYPHER, fqns=wanted)} if wanted else {}


async def _positions(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> dict[str, StoredClaim]:
    """Each request's position on its line — keyed by the request."""
    by_claim = {
        claim_fqn_for(project_id, str(r["entry_fqn"]), str(r["line_fqn"]), str(r["incarnation"])): r for r in rows
    }
    if not by_claim:
        return {}
    found = await repo.query(POSITIONS_CYPHER, fqns=sorted(by_claim))
    return {
        str(by_claim[str(p["fqn"])]["fqn"]): stored_claim(p["claim"], str(by_claim[str(p["fqn"])]["line_fqn"]))
        for p in found
    }


async def _files_read(
    repo: Neo4jRepository,
    project_id: str,
    lines: Mapping[str, Mapping[str, Any]],
    rows: Sequence[Mapping[str, Any]],
    positions: Mapping[str, StoredClaim],
) -> dict[str, str]:
    """The file of every symbol a candidate's verdict read, as each line has it — one read per line."""
    by_line: dict[str, set[str]] = {}
    for row in rows:
        claim = positions.get(str(row["fqn"]))
        if claim is not None:
            by_line.setdefault(str(row["line_fqn"]), set()).update(claim.checked_symbols)
    files: dict[str, str] = {}
    for line_fqn, identities in by_line.items():
        line = lines.get(line_fqn)
        if line is None:
            continue
        symbols = await symbols_on_line(
            repo, project_id=project_id, repo_id=str(line["repo_id"]), branch=str(line["name"]),
            identities=sorted(identities),
        )
        files.update({identity: symbol.file_path for identity, symbol in symbols.items() if symbol.file_path})
    return files


async def carry_claim_reviews(
    repo: Neo4jRepository, *, project_id: str, findings: Sequence[CarryFinding], now: datetime | None = None,
) -> CarryReport:
    """Carry every offered request the orchestrator found its quotes for; refuse the rest, with why.

    A finding about a request no longer offered — leased, answered, closed — or about a line that
    moved on from the commit it was offered at is ``stale`` and changes nothing: the next pass
    raises the new state.
    """
    report = CarryReport()
    asked = [f.request_fqn for f in findings]
    requests = {str(r["fqn"]): r for r in await repo.query(REQUESTS_CYPHER, fqns=asked, pid=project_id)}
    lines = await lines_of(repo, {str(r["line_fqn"]) for r in requests.values()})
    live = [f for f in findings if _still_offered(requests.get(f.request_fqn), lines)]
    report.stale = len(findings) - len(live)
    refused = [(f.request_fqn, f.why or "the orchestrator found no quote to read") for f in live if not f.found]
    carried, also_refused = await _carry(repo, project_id, [requests[f.request_fqn] for f in live if f.found], lines)
    stamp = (now or datetime.now(UTC)).isoformat()
    report.carried = await _close(repo, project_id, carried, stamp)
    report.refused = await _refuse(repo, project_id, [*refused, *also_refused])
    return report


def _still_offered(request: Mapping[str, Any] | None, lines: Mapping[str, Mapping[str, Any]]) -> bool:
    if request is None or request.get("status") != REQUEST_PENDING or request.get("carry") != CARRY_CANDIDATE:
        return False
    if request.get("git_verdict") != CONFIRMED:
        return False
    line = lines.get(str(request["line_fqn"]))
    return line is not None and line_checkout(line)[0] == str(request["sha"])


async def _carry(
    repo: Neo4jRepository,
    project_id: str,
    requests: Sequence[Mapping[str, Any]],
    lines: Mapping[str, Mapping[str, Any]],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Write each request's verdict on its line's commit — ``(carried (request, delta), refused
    (request, why))``. One delta per request; a line's operations in one call per statement's rows."""
    positions = await _positions(repo, project_id, requests)
    carried: list[tuple[str, str]] = []
    refused: list[tuple[str, str]] = [
        (str(r["fqn"]), "the position the verdict stood on is gone") for r in requests if str(r["fqn"]) not in positions
    ]
    by_line: dict[str, list[Mapping[str, Any]]] = {}
    for request in requests:
        if str(request["fqn"]) in positions:
            by_line.setdefault(str(request["line_fqn"]), []).append(request)
    for line_fqn, on_line in by_line.items():
        ops = await _plans(repo, project_id, lines[line_fqn], on_line, positions)
        refused += [(fqn, why) for fqn, why in ops.items() if isinstance(why, str)]
        planned = {fqn: op for fqn, op in ops.items() if not isinstance(op, str)}
        for start in range(0, len(planned), RAISE_STATEMENT_ROWS):
            chunk = dict(list(planned.items())[start:start + RAISE_STATEMENT_ROWS])
            done, not_done = await _apply(repo, project_id, lines[line_fqn], chunk)
            carried += done
            refused += not_done
    return carried, refused


async def _plans(
    repo: Neo4jRepository,
    project_id: str,
    line: Mapping[str, Any],
    requests: Sequence[Mapping[str, Any]],
    positions: Mapping[str, StoredClaim],
) -> dict[str, ClaimOp | str]:
    """Each request's carry on one line, planned against the line's code now as git vouches for it —
    or why it is not. An identity git settled (its file did not change between the two commits, KR-17)
    is taken at its checked fingerprint: what the graph says there is the graph's, not the code's."""
    claims = {str(r["fqn"]): positions[str(r["fqn"])] for r in requests}
    settled = {str(r["fqn"]): tuple(r.get("settled") or ()) for r in requests}
    checkout, committed_at = line_checkout(line)
    now_code = await described_commit.signable(repo, project_id, line, checkout, await fingerprints_on_line(
        repo, project_id=project_id, repo_id=str(line["repo_id"]), branch=str(line["name"]),
        identities=sorted({i for claim in claims.values() for i in claim.check.fingerprints}),
    ))
    plans: dict[str, ClaimOp | str] = {}
    for fqn, claim in claims.items():
        trusted = git_trusted_code(claim.check, now_code, settled[fqn])
        plans[fqn] = plan_carry(claim, fqn, trusted, checkout, committed_at) if moved_identities(
            claim.check, trusted,
        ) else CARRY_NOTHING_MOVED
    return plans


async def _apply(
    repo: Neo4jRepository, project_id: str, line: Mapping[str, Any], ops: Mapping[str, ClaimOp],
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Apply the carries of one line; a read-back that differs (R-KR-24) is no carry the request can be
    closed on — the model is asked."""
    request_of = {op.entry_fqn: fqn for fqn, op in ops.items()}
    outcome = await apply_claim_delta(repo, line=ReviewLine.of_branch(project_id, line), ops=list(ops.values()))
    mismatched = set(outcome.mismatched)
    done = [(request_of[a.entry_fqn], a.delta_fqn) for a in outcome.applied if a.claim_fqn not in mismatched]
    not_done = [
        (request_of[r.entry_fqn], f"the carry was refused: {r.reason}{f' — {r.detail}' if r.detail else ''}")
        for r in outcome.refused
    ] + [
        (request_of[a.entry_fqn], "the carried position read back different from what was written (R-KR-24)")
        for a in outcome.applied if a.claim_fqn in mismatched
    ]
    if mismatched:
        logger.warning(
            "claim-carrying: %d carried position(s) read back different: %s", len(mismatched), sorted(mismatched),
        )
    return done, not_done


async def _close(repo: Neo4jRepository, project_id: str, carried: Sequence[tuple[str, str]], stamp: str) -> int:
    closed = 0
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        for start in range(0, len(carried), RAISE_STATEMENT_ROWS):
            rows = [{"fqn": fqn, "delta": delta} for fqn, delta in carried[start:start + RAISE_STATEMENT_ROWS]]
            result = await tx.query(
                CLOSE_CARRIED_CYPHER, rows=rows, pid=project_id, pending=REQUEST_PENDING, candidate=CARRY_CANDIDATE,
                obsolete=REQUEST_OBSOLETE, cause=CAUSE_CARRIED, carried=CARRY_CARRIED, now=stamp,
            )
            closed += int(result[0]["closed"]) if result else 0
    return closed


async def _refuse(repo: Neo4jRepository, project_id: str, refused: Sequence[tuple[str, str]]) -> int:
    marked = 0
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        for start in range(0, len(refused), RAISE_STATEMENT_ROWS):
            rows = [{"fqn": fqn, "why": why} for fqn, why in refused[start:start + RAISE_STATEMENT_ROWS]]
            result = await tx.query(
                REFUSE_CARRY_CYPHER, rows=rows, pid=project_id, pending=REQUEST_PENDING,
                candidate=CARRY_CANDIDATE, refused=CARRY_REFUSED,
            )
            marked += int(result[0]["refused"]) if result else 0
    return marked
