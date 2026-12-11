"""The cross-journal read of what unattended host jobs could not do (ADR-055).

Three properties, and each is why this is one RPC rather than two listings the caller
interleaves:

* both journals are read, and a row from either arrives with its own vocabulary already
  resolved — `ticket_subject` on one, `file_name` on the other, one `subject` on the wire;
* rows without a refusal are EXAMINED and not returned, so the count and the list mean
  different things on purpose;
* `runs_examined` travels beside the list, because an empty list on an install where
  every job is healthy and one where no job has ever run are the same bytes otherwise —
  and the admin screen renders whichever it is told.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.state.v1 import ListAgentImpedimentsRequest
from state_service.impediment_storage import AgentImpedimentRow
from state_service.models import (
    AgentImpedimentReport,
    DocumentIngestRun,
    TicketIngestRun,
)
from state_service.repository import StateRepository
from state_service.servicer import StateServiceImpl

_NOW = datetime(2026, 9, 9, 12, 0, tzinfo=UTC)


def _row(
    *,
    job: str = "ticket_distill",
    subject: str = "Ticket #10784",
    refused: list[str] | None = None,
) -> AgentImpedimentRow:
    return AgentImpedimentRow(
        job=job,
        source_id="bind-1",
        subject=subject,
        refused_tools=refused if refused is not None else ["WebFetch"],
        started_at=_NOW,
    )


def _servicer(rows: list[AgentImpedimentRow], examined: int) -> StateServiceImpl:
    repo = AsyncMock()
    repo.list_agent_impediments = AsyncMock(return_value=(rows, examined, _NOW))
    return StateServiceImpl(repo)


@pytest.mark.asyncio
async def test_a_row_from_either_journal_arrives_with_one_vocabulary() -> None:
    """The wire carries `subject`; which column it came from is the repository's business."""
    svc = _servicer(
        [
            _row(job="ticket_distill", subject="Ticket #10784: Sentry fork"),
            _row(job="document_ingest", subject="architecture.md", refused=["Bash"]),
        ],
        examined=40,
    )

    resp = await svc.list_agent_impediments(ListAgentImpedimentsRequest(limit=10))

    assert [i.job for i in resp.impediments] == ["ticket_distill", "document_ingest"]
    assert [i.subject for i in resp.impediments] == [
        "Ticket #10784: Sentry fork",
        "architecture.md",
    ]
    assert [list(i.refused_tools) for i in resp.impediments] == [["WebFetch"], ["Bash"]]


@pytest.mark.asyncio
async def test_the_denominator_travels_even_when_nothing_was_refused() -> None:
    """A clean answer must be able to say how much it looked at.

    Without this the screen cannot tell "128 runs, none refused" from "no run at all",
    and the second dressed as the first is exactly the health nobody measured.
    """
    svc = _servicer([], examined=128)

    resp = await svc.list_agent_impediments(ListAgentImpedimentsRequest(limit=10))

    assert list(resp.impediments) == []
    assert resp.runs_examined == 128


@pytest.mark.asyncio
async def test_an_install_with_no_runs_reports_zero_examined() -> None:
    """The negative control for the test above: the two empties are distinguishable."""
    svc = _servicer([], examined=0)

    resp = await svc.list_agent_impediments(ListAgentImpedimentsRequest(limit=10))

    assert list(resp.impediments) == []
    assert resp.runs_examined == 0


@pytest.mark.asyncio
async def test_the_requested_limit_reaches_the_repository() -> None:
    """The page size is the caller's, not a constant buried in the handler."""
    repo = AsyncMock()
    repo.list_agent_impediments = AsyncMock(return_value=([], 0, None))
    svc = StateServiceImpl(repo)

    await svc.list_agent_impediments(ListAgentImpedimentsRequest(limit=25))

    repo.list_agent_impediments.assert_awaited_once_with(25)


# ---------------------------------------------------------------------------
# The horizon the denominator covers (the listing's own fact, not a row's)
# ---------------------------------------------------------------------------


class _Scalars:
    """What `session.execute(select(...))` hands back, as far as this reader cares."""

    def __init__(self, rows: list[object]) -> None:
        self._rows = rows

    def scalars(self) -> _Scalars:
        return self

    def all(self) -> list[object]:
        return self._rows


class _Session:
    """A session that answers the reader's selects in the order it issues them.

    THREE, not two: the two ingest journals (the runner's OBSERVATIONS) and then the
    agents' own REPORTS. The count is asserted rather than assumed — when the reported
    half was added, this double still answered two and every test here died with
    `IndexError: pop from empty list` rather than with an assertion. That is the
    correct failure and a poor message, so `_selects_issued` now lets a test say which
    seam moved.

    The rows it returns are REAL `TicketIngestRun` / `DocumentIngestRun` /
    `AgentImpedimentReport` instances, so a renamed column fails here rather than
    passing against a dict I invented — the boundary being stood in for is the
    database, not the model.
    """

    def __init__(
        self,
        ticket_rows: list[object],
        doc_rows: list[object],
        report_rows: list[object],
    ) -> None:
        self._answers = [ticket_rows, doc_rows, report_rows]
        self.selects_issued = 0

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def execute(self, _stmt: object) -> _Scalars:
        self.selects_issued += 1
        if not self._answers:
            msg = (
                f"the reader issued select #{self.selects_issued}; this double "
                "answers three (ticket runs, document runs, agent reports). A new "
                "read means a new source of rows — teach it here rather than "
                "widening the last answer, or the new source is silently empty."
            )
            raise AssertionError(msg)
        return _Scalars(self._answers.pop(0))


def _repo_over(
    ticket_rows: list[object],
    doc_rows: list[object],
    report_rows: list[object] | None = None,
) -> StateRepository:
    """A repository over one scripted session.

    `report_rows` defaults to empty because most tests here are about the PASSIVE
    half's denominator, and a report is deliberately not part of it: a report is not
    a run, so counting one would inflate `examined` with a row that was never a
    chance for the runner to observe anything.
    """
    session = _Session(ticket_rows, doc_rows, report_rows or [])
    return StateRepository(lambda: session)  # type: ignore[arg-type]


def _ticket(*, started: datetime, refused: list[str] | None) -> TicketIngestRun:
    return TicketIngestRun(
        source_id="bind-1",
        ticket_subject="Ticket #1",
        status="distilled",
        refused_tools=refused,
        started_at=started,
    )


def _doc(*, started: datetime, refused: list[str] | None) -> DocumentIngestRun:
    return DocumentIngestRun(
        source_id="src-1",
        file_name="spec.md",
        status="ingested",
        refused_tools=refused,
        started_at=started,
    )


@pytest.mark.asyncio
async def test_the_horizon_is_the_oldest_run_that_could_have_answered() -> None:
    """Not the oldest row scanned — the oldest row IN the denominator.

    A run written before the column existed carries NULL and is skipped from the
    count; letting it set the horizon would date the measurement to a day nothing was
    measured, which is the same lie the NULL was introduced to stop, moved up one
    level from the cell to the listing.
    """
    old_unmeasured = datetime(2026, 6, 1, tzinfo=UTC)
    oldest_measured = datetime(2026, 9, 8, 10, 0, tzinfo=UTC)
    repo = _repo_over(
        [
            _ticket(started=_NOW, refused=["WebFetch"]),
            _ticket(started=oldest_measured, refused=[]),
            _ticket(started=old_unmeasured, refused=None),
        ],
        [_doc(started=datetime(2026, 9, 8, 12, 0, tzinfo=UTC), refused=[])],
    )

    rows, examined, since = await repo.list_agent_impediments(10)

    assert [r.job for r in rows] == ["ticket_distill"]
    assert examined == 3
    assert since == oldest_measured


@pytest.mark.asyncio
async def test_an_unmeasured_history_has_no_horizon_at_all() -> None:
    """The negative control: nothing could answer, so there is no window to name."""
    repo = _repo_over(
        [_ticket(started=datetime(2026, 6, 1, tzinfo=UTC), refused=None)],
        [_doc(started=datetime(2026, 6, 2, tzinfo=UTC), refused=None)],
    )

    rows, examined, since = await repo.list_agent_impediments(10)

    assert rows == []
    assert examined == 0
    assert since is None


@pytest.mark.asyncio
async def test_the_horizon_crosses_the_servicer_and_absence_stays_absence() -> None:
    """`examined_since` is a fact about the LISTING, so no row assertion can see it.

    Held separately for that reason: every other test here reads `impediments`, and a
    hop that dropped this field would leave all of them green.
    """
    repo = AsyncMock()
    repo.list_agent_impediments = AsyncMock(return_value=([], 128, _NOW))
    resp = await StateServiceImpl(repo).list_agent_impediments(
        ListAgentImpedimentsRequest(limit=10),
    )

    assert resp.examined_since.seconds == int(_NOW.timestamp())

    repo.list_agent_impediments = AsyncMock(return_value=([], 0, None))
    empty = await StateServiceImpl(repo).list_agent_impediments(
        ListAgentImpedimentsRequest(limit=10),
    )

    # Unset, not the epoch: "never measured" and "measured on 1 Jan 1970" are the same
    # bytes on the wire unless the far end reads the zero as the absence it is.
    assert empty.examined_since.seconds == 0


@pytest.mark.asyncio
async def test_a_report_joins_the_listing_without_joining_the_denominator() -> None:
    """The two halves share a list and must not share a count.

    `examined` answers "how many runs COULD have shown a refusal". A report is not a
    run: it is written by an agent's own call, not found by a journal sweep. Counting
    it would put a row into the denominator that was never a chance for the runner to
    observe anything — the exact inflation the NULLABLE column was introduced to end,
    one level up. For the same reason it must not move the horizon.
    """
    report = AgentImpedimentReport(
        reported_by="ticket-distill for AF-345",
        project_id="",
        subject="Ticket #10784",
        could_not="write knowledge on this branch",
        worked_around="wrote a scratch file next door",
        would_unblock="allow a non-default branch",
    )
    # Both stamped by hand because both are applied at FLUSH, not at construction:
    # `id` by a Python-side `default=lambda: str(uuid4())`, `reported_at` by a server
    # default. This double never flushes, so an unset instance carries `None` where a
    # row read back from Postgres always carries a value.
    report.id = "rep-1"
    report.reported_at = _NOW
    measured = datetime(2026, 9, 8, 10, 0, tzinfo=UTC)
    repo = _repo_over(
        [_ticket(started=measured, refused=[])],
        [],
        [report],
    )

    rows, examined, since = await repo.list_agent_impediments(10)

    assert [r.reported_by for r in rows] == ["ticket-distill for AF-345"]
    assert rows[0].could_not == "write knowledge on this branch"
    assert rows[0].report_id, (
        "a report must carry its own id — it is what a dismissal addresses, and an "
        "empty one is how the screen knows a row CANNOT be taken off the page"
    )
    assert examined == 1, (
        f"the report was counted as a run ({examined}); `examined` is the "
        "denominator for observations only"
    )
    assert since == measured, "a report must not move the observations' horizon"


@pytest.mark.asyncio
async def test_an_observation_carries_no_report_id() -> None:
    """The control for the assertion above, and the screen's whole discriminator.

    An observation is derived from a journal row on every read, so dismissing one
    would achieve nothing and it would reappear. The empty id is what stops the page
    offering a button that silently does not take.
    """
    repo = _repo_over([_ticket(started=_NOW, refused=["WebFetch"])], [], [])

    rows, _examined, _since = await repo.list_agent_impediments(10)

    assert [r.job for r in rows] == ["ticket_distill"]
    assert rows[0].report_id == ""
    assert rows[0].reported_by == ""
