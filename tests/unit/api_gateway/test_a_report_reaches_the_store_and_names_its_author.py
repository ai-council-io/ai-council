"""The write half of the impediments page: an agent's own account of a wall it hit.

The sibling gate (`test_the_impediment_horizon_survives_the_gateway`) covers the READ.
This one covers the WRITE, and the three properties it pins are the three ways this
route could look fine and collect nothing:

* it is not admin-gated — the agent least likely to hold an admin token is the one
  most likely to be stuck, so gating the complaint filters out the reports the
  feature exists for;
* an empty body is stored rather than refused — an agent too stuck to describe its
  situation must still be heard, and 400 on a blank field would drop exactly that
  report;
* the author is never blank when the gateway could work it out — a page of anonymous
  complaints is a page nobody can act on.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_proto.ai_council.state.v1 import (
    DismissAgentImpedimentRequest,
    DismissAgentImpedimentResponse,
    ReportAgentImpedimentRequest,
    ReportAgentImpedimentResponse,
)
from api_gateway.routes import agent_impediment_reports as route
from api_gateway.routes import agent_impediments as read_route
from api_gateway.schemas.agent_impediment_reports import ReportImpedimentRequest
from fastapi import HTTPException
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus


class _Recorder:
    """Stands in for state-service, and remembers what the gateway actually sent."""

    def __init__(self, *, raises: BaseException | None = None) -> None:
        self.seen: ReportAgentImpedimentRequest | None = None
        self._raises = raises

    async def report_agent_impediment(
        self, request: ReportAgentImpedimentRequest,
    ) -> ReportAgentImpedimentResponse:
        self.seen = request
        if self._raises is not None:
            raise self._raises
        return ReportAgentImpedimentResponse(id="report-1")


def _request(recorder: _Recorder, **principal: str) -> Any:
    pool = SimpleNamespace(state=recorder)
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(grpc_pool=pool)),
        state=SimpleNamespace(**principal),
    )


@pytest.mark.asyncio
async def test_a_blank_report_is_stored_rather_than_refused() -> None:
    """Every field empty is a legal report, and the id comes back.

    Not a tolerance for sloppiness: the report worth the most is from an agent that
    could not work out its project or describe its problem, and any validation here
    would reject that one first.
    """
    recorder = _Recorder()

    answer = await route.report_impediment(
        _request(recorder, user_email="agent@example.test"),
        ReportImpedimentRequest(),
    )

    assert answer.id == "report-1"
    assert recorder.seen is not None
    assert recorder.seen.project_id == "", (
        "an empty project must travel as empty rather than being filled in — an "
        "agent that cannot resolve its project is reporting exactly that"
    )


@pytest.mark.asyncio
async def test_the_agents_own_name_wins_over_the_credential() -> None:
    """One VM token runs many jobs; the job name is the half that locates the run."""
    recorder = _Recorder()

    await route.report_impediment(
        _request(recorder, user_email="vm-agent@example.test"),
        ReportImpedimentRequest(reported_by="ticket-distill for AF-345"),
    )

    assert recorder.seen is not None
    assert recorder.seen.reported_by == "ticket-distill for AF-345"


@pytest.mark.asyncio
async def test_an_unnamed_agent_is_attributed_to_its_credential() -> None:
    """The fallback exists so a nameless report is still actionable.

    Without it the page fills with complaints from nobody, and an operator reading
    one cannot tell which deployment, VM or key it came from.
    """
    recorder = _Recorder()

    await route.report_impediment(
        _request(recorder, user_email="vm-agent@example.test"),
        ReportImpedimentRequest(could_not="write knowledge on this branch"),
    )

    assert recorder.seen is not None
    assert recorder.seen.reported_by == "vm-agent@example.test"


@pytest.mark.asyncio
async def test_a_credential_with_no_email_falls_back_to_the_user_id() -> None:
    """An `aic_` key resolves to a user id and sometimes to no email at all."""
    recorder = _Recorder()

    await route.report_impediment(
        _request(recorder, user_email="", user_id="u-42"),
        ReportImpedimentRequest(),
    )

    assert recorder.seen is not None
    assert recorder.seen.reported_by == "u-42"


@pytest.mark.asyncio
async def test_a_caller_fixable_refusal_is_not_dressed_as_a_server_fault() -> None:
    """INVALID_ARGUMENT must not fall through to 503.

    A 503 reads as "the server is broken, retry" and invites a loop; a stuck agent
    retrying a complaint it can never place is worse than one that is told why.
    """
    recorder = _Recorder(
        raises=GRPCError(GRPCStatus.INVALID_ARGUMENT, "subject is too long"),
    )

    with pytest.raises(HTTPException) as caught:
        await route.report_impediment(
            _request(recorder, user_email="a@example.test"),
            ReportImpedimentRequest(subject="x" * 10),
        )

    assert caught.value.status_code == 400
    assert "subject is too long" in str(caught.value.detail)


def test_the_write_route_is_not_admin_gated() -> None:
    """Derived from the router, not from memory of how it was written.

    The READ of this page is platform-admin only. If this write ever inherits that
    dependency, every agent without an admin token is silently dropped from the
    population the feature is for — and the page keeps showing the refusals the
    runner observed, so it still looks alive.
    """
    admin_deps = [
        dep
        for r in route.router.routes
        for dep in getattr(r, "dependencies", ())
        if "admin" in repr(dep).lower()
    ]

    assert not admin_deps, (
        f"the reporting route carries an admin dependency ({admin_deps}); the agents "
        "that most need to complain are the ones least likely to hold an admin token"
    )


class _Dismisser:
    """Stands in for state-service's dismissal, and remembers the id it was given."""

    def __init__(self, *, dismissed: bool) -> None:
        self.seen_id: str | None = None
        self._dismissed = dismissed

    async def dismiss_agent_impediment(
        self, request: DismissAgentImpedimentRequest,
    ) -> DismissAgentImpedimentResponse:
        self.seen_id = request.id
        return DismissAgentImpedimentResponse(dismissed=self._dismissed)


def _dismiss_request(doer: _Dismisser) -> Any:
    pool = SimpleNamespace(state=doer)
    return SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(grpc_pool=pool)),
        state=SimpleNamespace(user_email="admin@example.test"),
    )


@pytest.mark.asyncio
async def test_a_dismissal_carries_the_doers_own_verdict() -> None:
    """Not "the call did not raise" — whether a row was actually there."""
    doer = _Dismisser(dismissed=True)

    answer = await read_route.dismiss_impediment(_dismiss_request(doer), "rep-7")

    assert doer.seen_id == "rep-7"
    assert answer.dismissed is True


@pytest.mark.asyncio
async def test_an_already_tidy_page_is_not_an_error() -> None:
    """The control: `dismissed=False` must survive as a fact, not become a 404.

    Two operators clearing the same page is ordinary. Turning the second one's
    request into an error teaches them the page is broken when it is merely already
    tidy — and the row they wanted gone is gone either way.
    """
    doer = _Dismisser(dismissed=False)

    answer = await read_route.dismiss_impediment(_dismiss_request(doer), "rep-gone")

    assert answer.dismissed is False


def test_dismissing_stays_behind_the_admin_gate_that_the_complaint_does_not() -> None:
    """The asymmetry is the design, so it is asserted rather than remembered.

    Complaining must be open to every agent; clearing an operator's page is an
    operator's act. Derived from the two routers rather than restated, so moving a
    route between them fails here.
    """
    read_deps = repr(read_route.router.dependencies).lower()
    write_deps = repr(route.router.dependencies).lower()

    assert "admin" in read_deps, (
        "the impediments read/dismiss router lost its admin gate; that surface is a "
        "view of the whole deployment"
    )
    assert "admin" not in write_deps, (
        "the reporting router gained an admin gate; the agents that most need to "
        "complain are the ones least likely to hold an admin token"
    )


@pytest.mark.asyncio
async def test_a_field_longer_than_its_column_reaches_the_store_whole() -> None:
    """The store owns its columns and fits a longer value to them with a visible mark
    (state-service `_fit_to_columns`); a length bound here would refuse the report the
    store keeps — the complaint of an agent whose subject ran long would be lost at
    the first hop with a 422 the agent may never act on."""
    recorder = _Recorder()
    subject, author, project = "s" * 2_000, "a" * 400, "p" * 60

    await route.report_impediment(
        _request(recorder, user_email="agent@example.test"),
        ReportImpedimentRequest(subject=subject, reported_by=author, project_id=project),
    )

    assert recorder.seen is not None
    assert (recorder.seen.subject, recorder.seen.reported_by, recorder.seen.project_id) == (
        subject, author, project,
    )
