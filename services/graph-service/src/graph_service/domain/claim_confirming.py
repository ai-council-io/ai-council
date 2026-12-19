"""The confirmation itself: the code tasks git has not judged yet, and what its answer does to them (KR-17).

## What it does not do

- It reads no git. Which files changed between the commit a verdict was checked on (P) and the one its
  line stands on (F) is the orchestrator's finding (it holds the clone), handed in as `RaiseFinding`;
  a raise whose clone could not be read keeps standing, unjudged, and is asked about again next pass.
- It judges only a task raised for a MOVE OF CODE — every reason `code_changed` or
  `borrowed_code_differs`. A task with a reason of its own (the line caught up with a divergence, work
  that has not landed, the old base, a pair) asks a question git's answer does not settle.
- It closes no task a person asked for (R-KR-53): such a task not confirmed is counted and stands, as
  `claim_reviews._close_as_checked` leaves it.
- It does not hold the window between the raise and its confirmation. Both run in one activity,
  seconds apart, but a task on a commit older than the code window (KR-6, six hours) is due the moment
  it is raised, and a dispatcher run that leases it in those seconds hands it to the model, as before
  KR-17. The queue is not changed to close that window.
- It does not see the GRAPH being wrong in a file git says changed: such a raise is confirmed and the
  model is asked — git answers by file (`claim_confirm`).
- A task whose code shows no move at all any more (the graph returned to the checked code between the
  raise and the answer) is closed too, but git was asked about no file: it closes with KR-14's
  `CAUSE_CODE_AS_CHECKED`, not with `CAUSE_NO_FILE_CHANGED`, and the panel's `raises_closed` does not
  count it.

## What it does

`list_unconfirmed_raises` answers the orchestrator what to ask git: each standing code task git has
not judged, a person's first, with the commit its position was checked on and the one its line stands
on — the position found as the detections find it, the entry's nearest among the line's reader lines
(own for `code_changed`, borrowed for `borrowed_code_differs`). `confirm_raises` takes git's answers
and, per task still standing as listed, reads the line's code for the position's identities and
judges (`claim_confirm.judge_raise`): confirmed — kept, with the identities git settled for the carry
(`git_settled`); not confirmed — closed with `CAUSE_NO_FILE_CHANGED`; unreadable — left for the next
pass. What the pass judged is recorded on the project's review state, so the panel says it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE

from graph_service.domain import visibility
from graph_service.domain.claim_carrying import lines_of
from graph_service.domain.claim_confirm import CAUSE_NO_FILE_CHANGED, CONFIRMED, UNCONFIRMED, UNREADABLE, judge_raise
from graph_service.domain.claim_measuring import changed_spellings, project_roots
from graph_service.domain.claim_reviews import (
    CAUSE_CODE_AS_CHECKED,
    REASON_BORROWED,
    REASON_CODE_CHANGED,
    REQUEST_LABEL,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    STATE_LABEL,
    line_checkout,
    review_state_fqn,
)
from graph_service.domain.claims import entry_positions, line_layers, symbols_on_line

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.domain.claim_confirm import RaiseVerdict
    from graph_service.domain.claims import StoredClaim
    from graph_service.repository import Neo4jRepository

#: Raises one pass judges for one project — the carry's own bound (`CARRY_CANDIDATES_PER_PASS`).
UNCONFIRMED_RAISES_PER_PASS: Final = 2_500

#: The reasons of a task raised for a move of code — the only tasks git's answer can settle.
CODE_MOVE_REASONS: Final = (REASON_CODE_CHANGED, REASON_BORROWED)

#: The project's standing code tasks raised only by a move of code that git has not judged, a person's
#: request first, then the newest.
UNJUDGED_CYPHER = """
// claim-confirming:unjudged
MATCH (r:ClaimReviewRequest)
WHERE r.project_id = $pid AND r.status = $pending AND coalesce(r.task, $code) = $code
  AND size(coalesce(r.reasons, [])) > 0 AND all(why IN r.reasons WHERE why IN $moves)
  AND r.git_judged_at IS NULL
WITH r ORDER BY r.requested_at IS NULL, r.raised_at DESC, r.fqn
WITH collect({fqn: r.fqn, entry_fqn: r.entry_fqn, line_fqn: r.line_fqn}) AS rows
RETURN size(rows) AS total, rows[0..$limit] AS rows
"""

#: The tasks a finding names, as they stand now.
REQUESTS_CYPHER = """
// claim-confirming:requests
UNWIND $fqns AS f
MATCH (r:ClaimReviewRequest {fqn: f})
WHERE r.project_id = $pid AND r.status = $pending AND r.git_judged_at IS NULL
RETURN r.fqn AS fqn, r.entry_fqn AS entry_fqn, r.line_fqn AS line_fqn, r.requested_at IS NOT NULL AS asked
"""

#: Git's verdict on each task: kept with what it settled, or closed with its cause. Only a task still
#: pending and unjudged — one a run leased since the read is in its hands.
JUDGE_CYPHER = """
// claim-confirming:judge
UNWIND $rows AS row
MATCH (r:ClaimReviewRequest {fqn: row.fqn})
WHERE r.project_id = $pid AND r.status = $pending AND r.git_judged_at IS NULL
SET r.git_judged_at = $now, r.git_verdict = row.verdict, r.git_settled = row.settled
FOREACH (_ IN CASE WHEN row.close THEN [1] ELSE [] END |
  SET r.status = $obsolete, r.waiting_for = null, r.cause = row.cause, r.cause_at = $now, r.obsoleted_at = $now)
RETURN count(CASE WHEN row.verdict = $confirmed THEN 1 END) AS confirmed,
       count(CASE WHEN row.verdict <> $confirmed THEN 1 END) AS unconfirmed,
       count(CASE WHEN row.close THEN 1 END) AS closed
"""

#: What the last pass judged, on the project's review state — the panel's ``raises_*``.
STATE_CYPHER = """
// claim-confirming:state
MATCH (s:KnowledgeReviewState {fqn: $fqn})
SET s.raises_confirmed = $confirmed, s.raises_unconfirmed = $unconfirmed, s.raises_unreadable = $unreadable,
    s.raises_unreadable_why = $why, s.raises_judged_at = $now
"""


@dataclass(frozen=True)
class UnconfirmedRaise:
    """A task to judge: where its position was checked, and where its line stands now."""

    request_fqn: str
    claim_fqn: str
    repo_id: str
    from_sha: str
    to_sha: str


@dataclass(frozen=True)
class RaiseFinding:
    """What git answered for one task: the paths changed between its two commits, as the graph spells
    them — or why the clone could not say."""

    request_fqn: str
    from_sha: str
    to_sha: str
    changed_paths: tuple[str, ...] = ()
    unreadable: str = ""


@dataclass
class ConfirmReport:
    #: Tasks git confirmed (kept); did not confirm (judged so — closed, or kept for a person); could not
    #: judge (clone unreadable, or a moved symbol with no file); stood otherwise than listed (leased,
    #: closed, or its line or position moved); and how many of the unconfirmed were closed.
    confirmed: int = 0
    unconfirmed: int = 0
    unreadable: int = 0
    stale: int = 0
    closed: int = 0
    unreadable_why: str = ""


async def list_unconfirmed_raises(
    repo: Neo4jRepository, *, project_id: str, limit: int = UNCONFIRMED_RAISES_PER_PASS,
) -> tuple[list[UnconfirmedRaise], int]:
    """The project's standing code-move tasks git has not judged, at most ``limit`` — and how many stand
    past it. A task whose entry holds no position its line can read is not listed: there is nothing to
    compare, and the model answers it."""
    answer = await repo.query(
        UNJUDGED_CYPHER, pid=project_id, pending=REQUEST_PENDING, code=KNOWLEDGE_REVIEW_TASK_CODE,
        moves=list(CODE_MOVE_REASONS), limit=limit,
    )
    rows = list(answer[0].get("rows") or []) if answer else []
    about = await _about(repo, project_id, rows)
    raises = [
        UnconfirmedRaise(
            request_fqn=fqn, claim_fqn=claim.fqn, repo_id=str(line.get("repo_id") or ""),
            from_sha=claim.check.commit, to_sha=line_checkout(line)[0],
        )
        for row in rows if (fqn := str(row["fqn"])) in about for line, claim in [about[fqn]]
    ]
    return raises, max(0, int(answer[0].get("total") or 0) - len(rows)) if answer else 0


async def _about(
    repo: Neo4jRepository, project_id: str, rows: Sequence[Mapping[str, Any]],
) -> dict[str, tuple[dict[str, Any], StoredClaim]]:
    """Per task, its line and the position it is about — the entry's nearest among the line's readers."""
    lines = await lines_of(repo, {str(row["line_fqn"]) for row in rows})
    about: dict[str, tuple[dict[str, Any], StoredClaim]] = {}
    for line_fqn, line in lines.items():
        on_line = [row for row in rows if str(row["line_fqn"]) == line_fqn]
        hops = await visibility.reader_lines(
            repo, project_id=project_id, repo_id=str(line["repo_id"]), branch=str(line["name"]),
        )
        positions = await entry_positions(repo, sorted({str(r["entry_fqn"]) for r in on_line}), hops)
        about.update({
            str(row["fqn"]): (line, positions[str(row["entry_fqn"])][0])
            for row in on_line if str(row["entry_fqn"]) in positions
        })
    return about


@dataclass
class _Judged:
    """One pass's verdicts, as rows to write."""

    rows: list[dict[str, Any]] = field(default_factory=list)


async def confirm_raises(
    repo: Neo4jRepository, *, project_id: str, findings: Sequence[RaiseFinding], now: datetime | None = None,
) -> ConfirmReport:
    """Judge every listed task git answered for; close what it did not confirm; record the pass (KR-17)."""
    report = ConfirmReport()
    stamp = (now or datetime.now(UTC)).isoformat()
    unreadable = [f for f in findings if f.unreadable]
    report.unreadable, report.unreadable_why = len(unreadable), unreadable[0].unreadable if unreadable else ""
    judged = await _judged(repo, project_id, [f for f in findings if not f.unreadable], report)
    await _write(repo, project_id, judged, stamp, report)
    async with repo.write_transaction(STATE_LABEL) as tx:
        await tx.query(
            STATE_CYPHER, fqn=review_state_fqn(project_id), confirmed=report.confirmed,
            unconfirmed=report.unconfirmed, unreadable=report.unreadable, why=report.unreadable_why, now=stamp,
        )
    return report


async def _judged(
    repo: Neo4jRepository, project_id: str, findings: Sequence[RaiseFinding], report: ConfirmReport,
) -> _Judged:
    """Each finding about a task still standing as listed, judged against its line's code now."""
    asked = {f.request_fqn: f for f in findings}
    rows = (
        await repo.query(REQUESTS_CYPHER, fqns=sorted(asked), pid=project_id, pending=REQUEST_PENDING) if asked else []
    )
    by_person = {str(r["fqn"]): bool(r["asked"]) for r in rows}
    about = await _about(repo, project_id, rows)
    roots = await project_roots(repo, project_id)
    judged = _Judged()
    report.stale += len(asked) - len(about)
    for line_fqn in sorted({str(line["fqn"]) for line, _ in about.values()}):
        on_line = {fqn: pair for fqn, pair in about.items() if str(pair[0]["fqn"]) == line_fqn}
        for fqn, verdict in (await _line_verdicts(repo, project_id, on_line, asked, roots)).items():
            _count(judged, report, fqn, verdict, asked=by_person[fqn])
    return judged


async def _line_verdicts(
    repo: Neo4jRepository,
    project_id: str,
    on_line: Mapping[str, tuple[dict[str, Any], StoredClaim]],
    findings: Mapping[str, RaiseFinding],
    roots: Sequence[str],
) -> dict[str, RaiseVerdict | None]:
    """Git's verdict on each of one line's tasks — None for one whose position or line moved since it was
    listed (the finding is about two commits no longer the ones standing)."""
    line = next(iter(on_line.values()))[0]
    repo_id, branch = str(line.get("repo_id") or ""), str(line.get("name") or "")
    layers = await line_layers(repo, project_id=project_id, repo_id=repo_id, branch=branch)
    symbols = await symbols_on_line(
        repo, project_id=project_id, repo_id=repo_id, branch=branch, layers=layers,
        identities=sorted({i for _, claim in on_line.values() for i in claim.check.fingerprints}),
    )
    changed = await changed_spellings(repo, [findings[fqn].changed_paths for fqn in on_line], layers, roots)
    checkout = line_checkout(line)[0]
    return {
        fqn: judge_raise(claim.check, symbols, changed[findings[fqn].changed_paths])
        if (claim.check.commit, checkout) == (findings[fqn].from_sha, findings[fqn].to_sha) else None
        for fqn, (_, claim) in on_line.items()
    }


def _count(judged: _Judged, report: ConfirmReport, fqn: str, verdict: RaiseVerdict | None, *, asked: bool) -> None:
    if verdict is None:
        report.stale += 1
    elif verdict.verdict == UNREADABLE:
        report.unreadable += 1
        report.unreadable_why = report.unreadable_why or verdict.why
    else:
        judged.rows.append({
            "fqn": fqn, "verdict": verdict.verdict, "settled": list(verdict.settled),
            "close": verdict.verdict == UNCONFIRMED and not asked, "cause": _closing_cause(verdict),
        })


def _closing_cause(verdict: RaiseVerdict) -> str:
    """Why a task git did not confirm is closed: git found no change to the files of the code that moved
    — or nothing differs from the checked code any more, and git was asked about no file (live, 2026-10-23:
    the graph returned between the raise and the answer)."""
    return CAUSE_NO_FILE_CHANGED if verdict.settled else CAUSE_CODE_AS_CHECKED


async def _write(repo: Neo4jRepository, project_id: str, judged: _Judged, stamp: str, report: ConfirmReport) -> None:
    """The verdicts, in one write, counted as written: a task taken by a run since the read keeps standing
    and is counted ``stale``, not as judged."""
    if not judged.rows:
        return
    async with repo.write_transaction(REQUEST_LABEL) as tx:
        result = await tx.query(
            JUDGE_CYPHER, rows=judged.rows, pid=project_id, pending=REQUEST_PENDING, obsolete=REQUEST_OBSOLETE,
            confirmed=CONFIRMED, now=stamp,
        )
    written = result[0] if result else {}
    report.confirmed, report.unconfirmed = int(written.get("confirmed") or 0), int(written.get("unconfirmed") or 0)
    report.closed = int(written.get("closed") or 0)
    report.stale += len(judged.rows) - report.confirmed - report.unconfirmed
