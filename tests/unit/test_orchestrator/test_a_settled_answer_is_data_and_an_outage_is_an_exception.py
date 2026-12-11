"""``resolve_review_identity`` splits by whether ASKING AGAIN could change the answer.

The sighted reviewer's refusals are built so that eight causes never collapse into
one sentence — different people fix them. Temporal's retry policy is the second
place they can collapse, and it is invisible: a deleted owner and an unreachable
state-service each exhaust ``_MATERIAL_RETRY``'s three attempts and each surface
as the same activity failure, wearing the sentence written for OUR outage. An
administrator then goes to re-grant a healthy owner while the real repair is
somewhere else entirely.

So the split is not "which call failed" but "is this answer settled":

    settled, the WORLD   NOT_FOUND / PERMISSION_DENIED / FAILED_PRECONDITION
                         -> DATA; the repair is in the project
    settled, the ASK     INVALID_ARGUMENT
                         -> DATA; the repair is in whatever started the run
    everything else      -> RAISE, so Temporal retries it

The second row is not a third reading of "settled" — it is the same reading with
a different ``Next step:``, and the split exists because that sentence is the
only part of the answer a person acts on.

## Why classifying by STATUS rather than by call site is the whole point

The first version caught NOT_FOUND on ``get_project`` alone. That reads as
complete and is not: the owner is read SECOND, live and on purpose (a role
snapshotted at request time would sign a token with grants the owner may no
longer have), so an owner deleted between the two reads raises from a call the
classifier never covered. `test_a_deleted_owner_is_a_named_answer_not_an_outage`
is the input on which the call-site version answers wrongly.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetProjectResponse,
    GetUserResponse,
    Project,
    Repository,
    UserInfo,
)
from grpclib import GRPCError
from grpclib import Status as GRPCStatus
from orchestrator_service.activities.review_identity import resolve_review_identity

from tests.unit.grpc_stub_seam import fake_create_stub

_MODULE = "orchestrator_service.activities.review_identity"
_PROJECT = "11111111-1111-1111-1111-111111111111"
_REPO = "22222222-2222-2222-2222-222222222222"
_OWNER = "33333333-3333-3333-3333-333333333333"


def _project() -> GetProjectResponse:
    """A healthy project — the positive control every failure case is read against."""
    return GetProjectResponse(
        project=Project(
            id=_PROJECT,
            owner_id=_OWNER,
            company_id="co-1",
            repositories=[
                Repository(
                    id=_REPO,
                    name="api",
                    provider="gitlab",
                    canonical_url="https://forge/api",
                ),
            ],
        ),
    )


class _Stub:
    """A state-service that answers, or refuses, exactly as staged."""

    def __init__(
        self,
        *,
        project: BaseException | GetProjectResponse | None = None,
        user: BaseException | GetUserResponse | None = None,
    ) -> None:
        self._project = project if project is not None else _project()
        self._user = user if user is not None else GetUserResponse(
            user=UserInfo(id=_OWNER, role="admin"),
        )

    async def get_project(self, _req: Any) -> GetProjectResponse:  # noqa: ANN401
        if isinstance(self._project, BaseException):
            raise self._project
        return self._project

    async def get_user(self, _req: Any) -> GetUserResponse:  # noqa: ANN401
        if isinstance(self._user, BaseException):
            raise self._user
        return self._user


async def _resolve(stub: _Stub) -> dict[str, str]:
    with patch(
        f"{_MODULE}.create_stub",
        side_effect=fake_create_stub(StateServiceStub=stub),
    ):
        return await resolve_review_identity(_PROJECT, _REPO)


@pytest.mark.asyncio
async def test_a_healthy_read_answers_with_the_remote_and_the_owner() -> None:
    """The positive control.

    Without it every assertion below could pass against an activity that refused
    everything, and "eight distinct refusals" would be a description of a machine
    that never equips anyone.
    """
    answer = await _resolve(_Stub())

    assert answer["remote"] == "https://forge/api"
    assert answer["owner_id"] == _OWNER
    assert answer["owner_role"] == "admin"
    assert answer["company_id"] == "co-1"
    assert answer["unknown_reason"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [
        GRPCStatus.NOT_FOUND,
        GRPCStatus.INVALID_ARGUMENT,
        GRPCStatus.PERMISSION_DENIED,
        GRPCStatus.FAILED_PRECONDITION,
    ],
)
async def test_a_settled_refusal_about_the_project_is_data(
    status: GRPCStatus,
) -> None:
    """Four statuses, one reading: asking again cannot change this.

    INVALID_ARGUMENT is the one that makes the point. A malformed id is malformed
    on every attempt, so retrying it three times only delays a wrong sentence —
    and it is not NOT_FOUND, which is all the first version tested for.

    It is also the one no live path reaches today: state-service's ``get_project``
    and ``get_user`` raise nothing but NOT_FOUND (measured 2026-09-08). This case
    therefore pins the CLASSIFICATION, not a path — which is why the sentence it
    produces is asserted separately below rather than being taken on trust.
    """
    answer = await _resolve(_Stub(project=GRPCError(status, "no")))

    assert answer["unknown_reason"] != ""
    assert status.name in answer["unknown_reason"]
    assert answer["remote"] == ""


@pytest.mark.asyncio
async def test_a_deleted_owner_is_a_named_answer_not_an_outage() -> None:
    """The input the call-site classifier answers wrongly.

    The owner is read second and live. Deleted between the two reads, it raises
    from ``get_user`` — a call the NOT_FOUND-on-``get_project`` version does not
    guard — so the run would exhaust three attempts and tell the reader to check
    that state-service is reachable, which it is.
    """
    answer = await _resolve(
        _Stub(user=GRPCError(GRPCStatus.NOT_FOUND, "gone")),
    )

    assert answer["unknown_reason"] != ""
    assert _OWNER in answer["unknown_reason"]


@pytest.mark.asyncio
async def test_the_project_and_the_owner_do_not_share_a_sentence() -> None:
    """Both are settled, and they are repaired by different people."""
    project_gone = await _resolve(_Stub(project=GRPCError(GRPCStatus.NOT_FOUND, "x")))
    owner_gone = await _resolve(_Stub(user=GRPCError(GRPCStatus.NOT_FOUND, "x")))

    assert project_gone["unknown_reason"] != owner_gone["unknown_reason"]
    assert "owner" in owner_gone["unknown_reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "read",
    ["project", "user"],
)
async def test_an_unparseable_id_names_the_caller_not_the_vanished_project(
    read: str,
) -> None:
    """Settled is not one kind of settled, and the reader acts on the difference.

    NOT_FOUND says the reviewed line outlived what it points at — the repair is
    in the project. INVALID_ARGUMENT says the id this run carries does not parse
    — the repair is in whatever started the review, and re-creating the project
    or re-granting its owner is work on a system that is not broken. Both reads
    are checked because the sentence is composed once for both: a `Next step:`
    chosen by call site would read correctly at each site and be wrong as a pair.
    """
    refused = GRPCError(GRPCStatus.INVALID_ARGUMENT, "not a uuid")
    stub = _Stub(project=refused) if read == "project" else _Stub(user=refused)

    malformed = (await _resolve(stub))["unknown_reason"]

    assert "does not parse" in malformed
    assert "re-creating the project" in malformed
    # The sentence written for a VANISHED entity must not appear here: it sends
    # the reader to re-make a project whose id was never readable in the first
    # place.
    assert "still exists" not in malformed
    assert "still has an account" not in malformed


@pytest.mark.asyncio
async def test_the_two_kinds_of_settled_do_not_share_a_next_step() -> None:
    """The property the single-case assertions cannot see.

    Read off the activity rather than restated, so collapsing the two branches
    back into one sentence fails here without anyone maintaining a list of what
    the sentences say.
    """
    gone = await _resolve(_Stub(project=GRPCError(GRPCStatus.NOT_FOUND, "x")))
    malformed = await _resolve(
        _Stub(project=GRPCError(GRPCStatus.INVALID_ARGUMENT, "x")),
    )

    assert gone["unknown_reason"] != malformed["unknown_reason"]
    assert _next_step(gone) != _next_step(malformed)


def _next_step(answer: dict[str, str]) -> str:
    """What the reader is told to DO, isolated from what happened.

    Asserting on the whole sentence would pass on two refusals that differ only
    in the status name they quote while sending both readers to the same system.
    """
    reason = answer["unknown_reason"]
    assert "Next step:" in reason, reason
    return reason.split("Next step:", 1)[1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [
        GRPCError(GRPCStatus.UNAVAILABLE, "state-service is restarting"),
        GRPCError(GRPCStatus.INTERNAL, "boom"),
        GRPCError(GRPCStatus.DEADLINE_EXCEEDED, "slow"),
        OSError("connection reset"),
    ],
    ids=["unavailable", "internal", "deadline", "transport"],
)
async def test_an_unsettled_failure_raises_so_temporal_retries_it(
    failure: BaseException,
) -> None:
    """The other half, and it must stay an exception.

    Turning these into data would be the mirror defect: a transient outage would
    be reported to the reader as a permanent fact about their project, and the
    run would not retry the one thing retrying fixes.
    """
    with pytest.raises(type(failure)):
        await _resolve(_Stub(project=failure))


@pytest.mark.asyncio
async def test_an_unsettled_failure_on_the_owner_read_also_raises() -> None:
    """Both reads, both directions — the classifier is about the STATUS."""
    with pytest.raises(GRPCError):
        await _resolve(_Stub(user=GRPCError(GRPCStatus.UNAVAILABLE, "restarting")))
