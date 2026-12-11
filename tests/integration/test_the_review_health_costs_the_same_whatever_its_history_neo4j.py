"""The knowledge review's health read costs the same whatever history lies behind its window (KR-40).

What it does not see: a statement the read did not run in this world (each count names the statements it ran, and
the two must be the same); history of what the world does not write — `KnowledgeReviewState` is one node a project
and has none, a calibration's probes are written here only as the day's spending reads them; the cost of a read
whose window itself grows (a week of a larger installation is a larger week — the plan gate of KR-22 holds each
window's form); and the time a read takes. One statement is declared, with its reason and its bound:
`claim-review-queue:health` reads the requests a review closed without an answer — could not review, refused,
failed — by their status, all of them, because their end is written on two different properties and there are few
(227 of 29 061 on the stand, 2026-11-12). `claim-review-queue:applications` was declared until KR-45: it counted
every answer to find the few still open, and now finds them by their state.

The health read (`claim_review_queue.knowledge_review_health`) is what panel 07 waits for and what `/metrics`
runs once a minute. Until KR-40 nine of its statements found what they count by status or by project and dropped
everything outside the week with a filter: on the stand 2026-11-12 it read 469 412 store accesses for 50 projects,
the windows holding a fifteenth of what was read. Requests are never deleted, so that cost grew with the
installation's age, not with its work.

The test lays down a week of an installation — its live queue, what it raised, closed and answered, the day's
spending, the journal's deltas and second opinions — and counts the read with the work counter of KR-21
(`tests/neo4j_work.py`). Then it adds the history before that week, ten times the installation's
(`tests/scale_profile.py`), every node as its writer leaves it, and counts again. The answer must not move (the
history is outside every window) and neither may any statement's store accesses, except those declared below.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncGenerator, Callable, Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import (
    KNOWLEDGE_REVIEW_TASK_CODE,
    KNOWLEDGE_REVIEW_TASK_PAIR,
    TIER_AGENT,
    TIER_CARRY,
    TIER_MEASURED,
    TIER_SHORT,
)
from ai_council_shared.work_budget import day_start
from graph_service.domain.claim_carry import CARRY_CARRIED, CARRY_HOLDOUT
from graph_service.domain.claim_confirm import CAUSE_NO_FILE_CHANGED
from graph_service.domain.claim_review_queue import (
    COMPARISON_LABEL,
    HEALTH_WINDOW,
    PROBE_LABEL,
    knowledge_review_health,
)
from graph_service.domain.claim_reviews import (
    APPLICATION_APPLIED,
    APPLICATION_HELD,
    APPLICATION_MISMATCHED,
    CAUSE_LINE_INACTIVE_OPENS,
    REASON_CODE_CHANGED,
    REASON_OLD_BASE,
    REASON_SIMILAR_ENTRY,
    REQUEST_ANSWERED,
    REQUEST_COULD_NOT_REVIEW,
    REQUEST_FAILED,
    REQUEST_LABEL,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    REQUEST_REFUSED,
    STATE_LABEL,
)
from graph_service.domain.claims import DELTA_LABEL
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import Work, WorkCountingRepository
from tests.scale_profile import (
    CLAIM_DELTAS_INSIDE_A_WEEK,
    CLAIM_DELTAS_ON_THE_INSTALLATION,
    HEADROOM,
    REVIEW_COMPARISONS_ON_THE_INSTALLATION,
    REVIEW_PROBES_LARGEST,
    REVIEW_REQUESTS_ANSWERED_IN_A_WEEK,
    REVIEW_REQUESTS_CLOSED_IN_A_WEEK,
    REVIEW_REQUESTS_INSIDE_A_WEEK,
    REVIEW_REQUESTS_ON_THE_INSTALLATION,
    REVIEW_REQUESTS_RAISED_IN_A_WEEK,
    REVIEW_REQUESTS_WAITING,
)

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository
    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-42")]

#: The two projects the week belongs to; every third request of it is the other's.
PID = "aaaaaaaa-4040-4040-4040-000000000001"
OTHER_PID = "aaaaaaaa-4040-4040-4040-000000000002"
#: The moment the health is read at, the start of its window, and the start of its day.
HEALTH_NOW = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)
SINCE = HEALTH_NOW - HEALTH_WINDOW
TODAY = day_start(HEALTH_NOW)
#: The week, by what each request did inside it (`tests/scale_profile.py`): the live queue, the answered, the
#: closed as set aside, and the rest — closed without an answer — which the profile counts only in the sum.
ENDED_OTHERWISE_IN_A_WEEK = (
    REVIEW_REQUESTS_INSIDE_A_WEEK - REVIEW_REQUESTS_WAITING - REVIEW_REQUESTS_ANSWERED_IN_A_WEEK
    - REVIEW_REQUESTS_CLOSED_IN_A_WEEK
)
#: Of the live queue, the leased (4 of 351 on the stand, 2026-11-11).
LEASED_IN_THE_QUEUE = 4
#: Requests taken on the day the health is read — the budget's spending; 172 on the stand 2026-11-10 13:30Z.
TAKEN_TODAY = 172
#: Probes of a calibration taken that day (a set is drawn a few hundred at once), and probes waiting.
PROBES_TAKEN_TODAY = 100
PROBES_WAITING = 20
#: Of the answered, every this-many is a held-out carry the model answered — the carry's agreement reads the
#: newest `CARRY_AGREEMENT_WINDOW` of a project's; this many fills each project's window inside the week alone.
HOLDOUT_EVERY = 5
#: The history before the week: ten times the installation's, by status in the stand's mix of 2026-11-11 (18 130
#: obsolete, 9 987 answered, 170 could not be reviewed, 28 failed — per thousand, 641 / 352 / 6 / 1).
HISTORY_REQUESTS = HEADROOM * (REVIEW_REQUESTS_ON_THE_INSTALLATION - REVIEW_REQUESTS_INSIDE_A_WEEK)
HISTORY_PROBES = HEADROOM * REVIEW_PROBES_LARGEST
HISTORY_DELTAS = HEADROOM * (CLAIM_DELTAS_ON_THE_INSTALLATION - CLAIM_DELTAS_INSIDE_A_WEEK)
HISTORY_COMPARISONS = HEADROOM * REVIEW_COMPARISONS_ON_THE_INSTALLATION
#: Second opinions inside the week (none on the stand 2026-11-12: one whose count is known has to be there).
COMPARISONS_IN_A_WEEK = 30
#: Rows per statement when the world is laid down.
PAGE = 20_000
#: What the closed requests of the history cost the health read at most, per request: the seek, the status and
#: the property its end is read from, and the window's comparison over it.
PER_CLOSED_REQUEST = 4


def _iso(moment: datetime) -> str:
    return moment.isoformat()


def _project(i: int) -> str:
    return OTHER_PID if i % 3 == 2 else PID


def _reason(i: int) -> list[str]:
    return [(REASON_CODE_CHANGED, REASON_OLD_BASE, REASON_SIMILAR_ENTRY)[i % 3]]


def _task(i: int) -> str:
    return KNOWLEDGE_REVIEW_TASK_PAIR if i % 3 == 2 else KNOWLEDGE_REVIEW_TASK_CODE


def _request(fqn: str, i: int, status: str, raised: datetime) -> dict[str, Any]:
    """What every request carries from the statement that raises it."""
    return {
        "fqn": fqn, "project_id": _project(i), "status": status, "raised_at": _iso(raised),
        "event_at": _iso(raised), "reasons": _reason(i), "task": _task(i),
    }


def _answered(row: dict[str, Any], i: int, at: datetime) -> dict[str, Any]:
    """An answer as `ANSWER_CYPHER` leaves it, then what its application did: applied, held, mismatched, or not
    judged yet ("" — what the writer of every answer leaves, KR-45) — and every `HOLDOUT_EVERY`-th a held-out carry
    with the model's agreement."""
    application = (APPLICATION_APPLIED, APPLICATION_APPLIED, APPLICATION_HELD, APPLICATION_MISMATCHED, "")[i % 5]
    row.update(answered_at=_iso(at), taken_at=_iso(at - timedelta(minutes=5)), cause="", application=application)
    if application:
        row["application_at"] = _iso(at + timedelta(minutes=1))
    if i % HOLDOUT_EVERY == 0:
        row.update(carry=CARRY_HOLDOUT, carry_agreed="true" if i % (2 * HOLDOUT_EVERY) == 0 else "false")
    return row


def _set_aside(row: dict[str, Any], i: int, at: datetime) -> dict[str, Any]:
    """A request closed as obsolete: by a newer state (no cause), carried, as a move git did not see, or as a line
    nobody works on."""
    kind = i % 4
    cause = {2: CAUSE_NO_FILE_CHANGED, 3: f"{CAUSE_LINE_INACTIVE_OPENS}30 days"}.get(kind, "")
    row.update(obsoleted_at=_iso(at), cause=cause)
    if kind == 1:
        row["carry"] = CARRY_CARRIED
    return row


def _ended_otherwise(row: dict[str, Any], i: int, at: datetime) -> dict[str, Any]:
    """Closed without an answer: could not review and refused end at `closed_at`, a failure at `cause_at`."""
    status = (REQUEST_COULD_NOT_REVIEW, REQUEST_COULD_NOT_REVIEW, REQUEST_REFUSED, REQUEST_FAILED)[i % 4]
    row.update(status=status, cause="the reviewer could not say", taken_at=_iso(at - timedelta(minutes=5)))
    row["cause_at" if status == REQUEST_FAILED else "closed_at"] = _iso(at)
    return row


def _inside(i: int, count: int) -> datetime:
    """The ``i``-th of ``count`` moments spread over the week, newest last, before the moment of the read."""
    return SINCE + (HEALTH_NOW - SINCE) * (i + 1) / (count + 2)


def week_requests() -> Iterator[dict[str, Any]]:
    """The week of `tests/scale_profile.py`: what waits, what was answered, set aside and closed otherwise inside
    it — the first `REVIEW_REQUESTS_RAISED_IN_A_WEEK` of them raised inside it too, the rest the week before."""
    kinds: list[tuple[str, int]] = [
        ("waiting", REVIEW_REQUESTS_WAITING), ("answered", REVIEW_REQUESTS_ANSWERED_IN_A_WEEK),
        ("set_aside", REVIEW_REQUESTS_CLOSED_IN_A_WEEK), ("otherwise", ENDED_OTHERWISE_IN_A_WEEK),
    ]
    n = 0
    for kind, count in kinds:
        for i in range(count):
            at = _inside(i, count)
            raised = SINCE + (at - SINCE) / 2 if n < REVIEW_REQUESTS_RAISED_IN_A_WEEK else SINCE - timedelta(days=3)
            row = _request(f"{_project(n)}::claim-review/week-{n}", n, REQUEST_PENDING, raised)
            if kind == "waiting":
                if i < LEASED_IN_THE_QUEUE:
                    row.update(status=REQUEST_LEASED, taken_at=_iso(HEALTH_NOW - timedelta(minutes=2)))
            elif kind == "answered":
                row = _answered({**row, "status": REQUEST_ANSWERED}, i, at)
                if i < TAKEN_TODAY:
                    row["taken_at"] = _iso(TODAY + (HEALTH_NOW - TODAY) * (i + 1) / (TAKEN_TODAY + 2))
                    row["answered_at"] = row["taken_at"]
            elif kind == "set_aside":
                row = _set_aside({**row, "status": REQUEST_OBSOLETE}, i, at)
            else:
                row = _ended_otherwise(row, i, at)
            yield row
            n += 1


def history_requests() -> Iterator[dict[str, Any]]:
    """`HISTORY_REQUESTS` before the week, each raised, taken and ended there, in the stand's mix of statuses."""
    for i in range(HISTORY_REQUESTS):
        at = SINCE - timedelta(seconds=60 + i * 7)
        row = _request(f"{_project(i)}::claim-review/history-{i}", i, REQUEST_PENDING, at - timedelta(hours=1))
        share = i % 1000
        if share < 641:
            yield _set_aside({**row, "status": REQUEST_OBSOLETE}, i, at)
        elif share < 993:
            # Applied long ago: an answer held or not judged yet is counted at any age — that count is
            # `applications`' answer, and an installation's history holds the answers judged before its week.
            answered = _answered({**row, "status": REQUEST_ANSWERED}, i, at)
            yield {**answered, "application": APPLICATION_APPLIED, "application_at": _iso(at)}
        else:
            yield _ended_otherwise(row, 0 if share < 999 else 3, at)


def closed_otherwise_in_history() -> int:
    """How many requests of the history were closed without an answer — what the health read still reads."""
    return sum(1 for i in range(HISTORY_REQUESTS) if i % 1000 >= 993)


def week_probes() -> Iterator[dict[str, Any]]:
    """The probes the day's spending counts (taken today, some asked for after the take) and the probes waiting."""
    for i in range(PROBES_TAKEN_TODAY):
        taken = TODAY + (HEALTH_NOW - TODAY) * (i + 1) / (PROBES_TAKEN_TODAY + 2)
        row = {"fqn": f"{_project(i)}::claim-review-probe/today-{i}", "project_id": _project(i),
               "status": REQUEST_ANSWERED, "taken_at": _iso(taken)}
        if i % 5 == 0:
            row["requested_at"] = _iso(taken + timedelta(minutes=1))
        yield row
    for i in range(PROBES_WAITING):
        yield {"fqn": f"{_project(i)}::claim-review-probe/waiting-{i}", "project_id": _project(i),
               "status": REQUEST_PENDING}


def history_probes() -> Iterator[dict[str, Any]]:
    """`HISTORY_PROBES` taken and answered before the day, some asked for."""
    for i in range(HISTORY_PROBES):
        taken = TODAY - timedelta(minutes=10 + i)
        row = {"fqn": f"{_project(i)}::claim-review-probe/history-{i}", "project_id": _project(i),
               "status": (REQUEST_ANSWERED, REQUEST_OBSOLETE, REQUEST_COULD_NOT_REVIEW)[i % 3], "taken_at": _iso(taken)}
        if i % 5 == 0:
            row["requested_at"] = _iso(taken - timedelta(minutes=1))
        yield row


def _delta(fqn: str, i: int, at: datetime) -> dict[str, Any]:
    """A line of the journal: every tier, every fiftieth a completion of a check, some undone."""
    row = {"fqn": fqn, "project_id": _project(i), "applied_at": _iso(at),
           "tier": TIER_MEASURED if i % 50 == 0 else (TIER_SHORT, TIER_AGENT, TIER_CARRY)[i % 3]}
    if i % 100 == 50:
        row["undone_at"] = _iso(at + timedelta(minutes=1))
    return row


def week_deltas() -> Iterator[dict[str, Any]]:
    for i in range(CLAIM_DELTAS_INSIDE_A_WEEK):
        yield _delta(f"{_project(i)}::claim-delta/week-{i}", i, _inside(i, CLAIM_DELTAS_INSIDE_A_WEEK))


def history_deltas() -> Iterator[dict[str, Any]]:
    for i in range(HISTORY_DELTAS):
        yield _delta(f"{_project(i)}::claim-delta/history-{i}", i, SINCE - timedelta(seconds=60 + i * 11))


def _comparison(fqn: str, i: int, at: datetime) -> dict[str, Any]:
    return {"fqn": fqn, "project_id": _project(i), "at": _iso(at), "agreed": i % 4 != 0}


def week_comparisons() -> Iterator[dict[str, Any]]:
    for i in range(COMPARISONS_IN_A_WEEK):
        yield _comparison(f"{_project(i)}::claim-review-comparison/week-{i}", i, _inside(i, COMPARISONS_IN_A_WEEK))


def history_comparisons() -> Iterator[dict[str, Any]]:
    for i in range(HISTORY_COMPARISONS):
        yield _comparison(f"{_project(i)}::claim-review-comparison/history-{i}", i, SINCE - timedelta(hours=1 + i))


def states() -> Iterator[dict[str, Any]]:
    """One review state a project, as the sweep leaves it after a pass."""
    for pid in (PID, OTHER_PID):
        yield {"fqn": f"{pid}::knowledge-review-state", "project_id": pid, "checks_listed_at": _iso(HEALTH_NOW),
               "checks_pending": 3, "lines_worked_on": ["stable"], "lines_inactive": 0}


async def lay_down(repo: Neo4jRepository, label: str, rows: Iterator[dict[str, Any]]) -> int:
    """``rows`` written as nodes of ``label`` with the markers every node carries, a page per transaction —
    each opened through `write_transaction(label)`, so the label's fqn index is the product's."""
    page: list[dict[str, Any]] = []
    written = 0

    async def flush() -> None:
        async with repo.write_transaction(label) as tx:
            await tx.query(f"UNWIND $rows AS row CREATE (n:{label}:Entity:BaseEntity) SET n = row", rows=page)

    for row in rows:
        page.append(row)
        if len(page) == PAGE:
            await flush()
            written += len(page)
            page = []
    if page:
        await flush()
        written += len(page)
    return written


WEEK: tuple[tuple[str, Callable[[], Iterator[dict[str, Any]]]], ...] = (
    (REQUEST_LABEL, week_requests), (PROBE_LABEL, week_probes), (DELTA_LABEL, week_deltas),
    (COMPARISON_LABEL, week_comparisons), (STATE_LABEL, states),
)
HISTORY: tuple[tuple[str, Callable[[], Iterator[dict[str, Any]]]], ...] = (
    (REQUEST_LABEL, history_requests), (PROBE_LABEL, history_probes), (DELTA_LABEL, history_deltas),
    (COMPARISON_LABEL, history_comparisons),
)


async def lay_down_the_week(repo: Neo4jRepository) -> None:
    for label, rows in WEEK:
        await lay_down(repo, label, rows())


async def lay_down_the_history(repo: Neo4jRepository) -> None:
    for label, rows in HISTORY:
        await lay_down(repo, label, rows())


@dataclass(frozen=True)
class Declared:
    """A statement of the health read allowed to cost more with the history beside its window."""

    #: Why — a reader of the declaration must be able to judge it without the code.
    why: str
    #: At most this many more store accesses; None — no bound can be given.
    bound: int | None = None


DECLARED: dict[str, Declared] = {
    "claim-review-queue:health": Declared(
        "reads the requests closed without an answer — could not review, refused, failed — by their status, all "
        "of them: their end is written on two properties (`closed_at`, and `cause_at` for a failure), and there "
        "are few — 227 of 29 061 requests on the stand, 2026-11-12. The live queue and the answers are read by "
        "their own seeks and do not grow with the history",
        bound=PER_CLOSED_REQUEST * closed_otherwise_in_history(),
    ),
}


@pytest_asyncio.fixture
async def repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver: AsyncDriver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    counting = WorkCountingRepository(driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await _wipe(counting)
        try:
            yield counting
        finally:
            await _wipe(counting)
            await counting.close()


async def _wipe(repo: WorkCountingRepository) -> None:
    while (await repo.query("MATCH (n) WITH n LIMIT 100000 DETACH DELETE n RETURN count(*) AS n"))[0]["n"]:
        pass


async def _counted(repo: WorkCountingRepository) -> tuple[Work, list[dict[str, Any]]]:
    async with repo.counting(PID) as work:
        healths = await knowledge_review_health(repo, now=HEALTH_NOW)
    return work, [asdict(health) for health in healths]


def what_grew(week: Work, with_history: Work) -> list[str]:
    """Every way the count with the history beside the week fails the gate, each said with its numbers."""
    wrong: list[str] = []
    if set(week.by_statement) != set(with_history.by_statement):
        wrong.append(
            f"the read ran other statements once the history was there: {sorted(set(week.by_statement))} against "
            f"{sorted(set(with_history.by_statement))}",
        )
    for name in sorted(with_history.hits_by_statement):
        grown = with_history.hits_by_statement[name] - week.hits_by_statement[name]
        declared = DECLARED.get(name)
        if declared is None and grown:
            wrong.append(
                f"{name}: {week.hits_by_statement[name]} store accesses on the week, "
                f"{with_history.hits_by_statement[name]} with {HISTORY_REQUESTS} requests of history behind it — it "
                "reads what lies outside its window",
            )
        elif declared is not None and declared.bound is not None and grown > declared.bound:
            wrong.append(f"{name}: {grown} more store accesses with the history, past the {declared.bound} declared")
    for name, declared in DECLARED.items():
        if not declared.why.strip():
            wrong.append(f"{name} is declared with no reason")
        if name not in week.by_statement:
            wrong.append(f"{name} is declared and the read does not run it")
        elif with_history.hits_by_statement[name] <= week.hits_by_statement[name]:
            wrong.append(f"{name} is declared and costs no more with the history: the declaration is stale")
    return wrong


async def test_the_health_read_costs_the_same_whatever_the_history_behind_its_window(
    repo: WorkCountingRepository,
) -> None:
    await lay_down_the_week(repo)
    week, answer = await _counted(repo)
    await lay_down_the_history(repo)
    with_history, answer_with_history = await _counted(repo)
    print(  # noqa: T201 — the measurement this gate takes, read with -s
        f"\nthe week: {week}\nwith the history: {with_history}\n"
        + "\n".join(
            f"  {name}: {week.hits_by_statement[name]} -> {with_history.hits_by_statement[name]}"
            for name in sorted(with_history.hits_by_statement)
        ),
    )
    assert answer_with_history == answer, "the history behind the window changed what the health read answers"
    wrong = what_grew(week, with_history)
    assert not wrong, "\n".join(wrong)


def test_the_judge_names_a_statement_that_reads_the_history() -> None:
    """The judge on known answers: a statement whose cost grew and is not declared is named; a declared one past its
    bound is named; a declared one that stopped growing is named stale; a declaration without a reason is named."""
    names = ("a", "claim-review-queue:applications", "claim-review-queue:health")

    def work(*hits: int) -> Work:
        return Work(
            by_statement=Counter(dict.fromkeys(names, 1)),
            hits_by_statement=Counter(dict(zip(names, hits, strict=True))),
        )

    week = work(10, 10, 10)
    assert [line.split(": ")[0] for line in what_grew(week, work(11, 99, 11))] == [
        "a", "claim-review-queue:applications",
    ], "a statement that is not declared — `applications` among them since KR-45 — and grew is not named"
    stale = what_grew(week, work(10, 10, 10))
    assert len(stale) == 1 and "stale" in stale[0], stale
    bound = DECLARED["claim-review-queue:health"].bound
    assert bound is not None
    assert [line.split(": ")[0] for line in what_grew(week, work(10, 10, 10 + bound + 1))] == [
        "claim-review-queue:health",
    ]
    grown = work(10, 10, 11)
    with patch.dict(DECLARED, {"claim-review-queue:health": Declared(" ", bound)}):
        assert any("no reason" in line for line in what_grew(week, grown))
