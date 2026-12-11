"""RecordMrSweep / GetMrSweep: what reaches the rows, what is refused, what comes back (ADR-147).

The database's half — replacement, the watermark join, the unreadable repository keeping its
rows — is pinned against PostgreSQL in ``tests/integration/test_the_mr_sweep_record_postgres.py``.
This file pins the servicer: the enums become the stored names and back, a request only a
caller bug produces is refused by name, and "never looked" is not a zeroed look.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetMrSweepRequest,
    MrSweepMergeRequest,
    MrSweepOutcome,
    MrSweepRepository,
    MrSweepRepositoryState,
    RecordMrSweepRequest,
)
from state_service.review_storage import MrSweepSnapshot
from state_service.servicer import StateServiceImpl

_PROJECT = "11111111-1111-1111-1111-111111111111"
_API = "22222222-2222-2222-2222-222222222222"
_WEB = "33333333-3333-3333-3333-333333333333"
_AT = datetime(2026, 9, 23, 12, 0, tzinfo=UTC)


class _Repo:
    """Records what reached the storage call, and answers a read from what it was given."""

    def __init__(self, *, snapshot: MrSweepSnapshot | None = None, recorded: bool = True) -> None:
        self.recorded: list[dict[str, Any]] = []
        self._snapshot = snapshot
        self._answer = recorded

    async def record_mr_sweep(self, **kwargs: Any) -> bool:
        self.recorded.append(kwargs)
        return self._answer

    async def get_mr_sweep(self, project_id: str) -> MrSweepSnapshot | None:
        del project_id
        return self._snapshot


def _impl(repo: Any) -> StateServiceImpl:  # noqa: ANN401 — a stand-in for StateRepository
    return StateServiceImpl(repo)


def _request(**overrides: Any) -> RecordMrSweepRequest:
    fields: dict[str, Any] = {
        "project_id": _PROJECT,
        "interval_seconds": 300,
        "repositories": [
            MrSweepRepository(repo_id=_API, state=MrSweepRepositoryState.READ,
                              open_merge_requests=2, capped=True),
            MrSweepRepository(repo_id=_WEB, state=MrSweepRepositoryState.UNREADABLE,
                              cause="the forge answered 401", open_merge_requests=9),
        ],
        "merge_requests": [
            MrSweepMergeRequest(repo_id=_API, provider_mr_id="m1", number=11,
                                title="Add a thing", source_branch="feat/x",
                                head_sha="h1", web_url="https://forge.test/mr/11",
                                opened_at=int(_AT.timestamp()),
                                outcome=MrSweepOutcome.AWAITING_ANALYSIS,
                                cause="its analysis was ordered"),
        ],
    }
    fields.update(overrides)
    return RecordMrSweepRequest(**fields)


@pytest.mark.asyncio
class TestWhatReachesTheRows:
    async def test_a_look_lands_as_the_sweep_said_it(self) -> None:
        repo = _Repo()

        resp = await _impl(repo).record_mr_sweep(_request(failure=""))

        assert resp.recorded is True
        [call] = repo.recorded
        assert (call["project_id"], call["interval_seconds"], call["failure"]) == (_PROJECT, 300, "")
        api, web = call["repositories"]
        assert (api.repo_id, api.state, api.open_merge_requests, api.capped) == (_API, "read", 2, True)
        # The repository keeps its state and cause; its count means nothing and the storage
        # layer drops it — asserted there, against the database.
        assert (web.state, web.cause) == ("unreadable", "the forge answered 401")
        [mr] = call["merge_requests"]
        assert (mr.outcome, mr.cause, mr.number, mr.title) == (
            "awaiting_analysis", "its analysis was ordered", 11, "Add a thing",
        )
        assert mr.opened_at == _AT

    async def test_a_forge_that_named_no_opening_time_stores_none(self) -> None:
        repo = _Repo()
        request = _request()
        request.merge_requests[0].opened_at = 0

        await _impl(repo).record_mr_sweep(request)

        assert repo.recorded[0]["merge_requests"][0].opened_at is None

    async def test_every_member_of_both_vocabularies_is_stored_by_its_own_name(self) -> None:
        """Derived from the enums, so a member added later is covered without this file."""
        repo = _Repo()
        outcomes = [m for m in MrSweepOutcome if m != MrSweepOutcome.UNSPECIFIED]
        states = [m for m in MrSweepRepositoryState if m != MrSweepRepositoryState.UNSPECIFIED]
        request = _request(
            repositories=[
                MrSweepRepository(repo_id=f"r-{s.name}", state=s) for s in states
            ] + [MrSweepRepository(repo_id=_API, state=MrSweepRepositoryState.READ)],
            merge_requests=[
                MrSweepMergeRequest(repo_id=_API, provider_mr_id=f"m-{o.name}", outcome=o)
                for o in outcomes
            ],
        )

        await _impl(repo).record_mr_sweep(request)

        call = repo.recorded[0]
        assert [r.state for r in call["repositories"]][: len(states)] == [
            str(s.name).lower() for s in states
        ]
        assert [m.outcome for m in call["merge_requests"]] == [str(o.name).lower() for o in outcomes]


@pytest.mark.asyncio
class TestWhatOnlyACallerBugProduces:
    @pytest.mark.parametrize(
        ("overrides", "named"),
        [
            ({"project_id": "  "}, "project_id"),
            (
                {"repositories": [MrSweepRepository(repo_id=_API)]},
                "state",
            ),
            (
                {"repositories": [MrSweepRepository(state=MrSweepRepositoryState.READ)]},
                "repo_id",
            ),
            (
                {
                    "repositories": [
                        MrSweepRepository(repo_id=_API, state=MrSweepRepositoryState.READ),
                    ],
                    "merge_requests": [MrSweepMergeRequest(repo_id=_API, provider_mr_id="m1")],
                },
                "outcome",
            ),
        ],
    )
    async def test_an_incomplete_look_is_refused_by_name(
        self, overrides: dict[str, Any], named: str,
    ) -> None:
        repo = _Repo()

        with pytest.raises(grpclib.GRPCError) as caught:
            await _impl(repo).record_mr_sweep(_request(**overrides))

        assert caught.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert named in (caught.value.message or "")
        assert repo.recorded == []

    async def test_a_merge_request_of_a_repository_the_look_did_not_read_is_refused(self) -> None:
        """Its rows would replace nothing, and would present an unreadable forge as read."""
        repo = _Repo()
        request = _request(
            merge_requests=[
                MrSweepMergeRequest(repo_id=_WEB, provider_mr_id="m7",
                                    outcome=MrSweepOutcome.REVIEW_DISPATCHED),
            ],
        )

        with pytest.raises(grpclib.GRPCError) as caught:
            await _impl(repo).record_mr_sweep(request)

        assert caught.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "did not read" in (caught.value.message or "")
        assert repo.recorded == []

    async def test_a_project_deleted_underneath_the_look_is_not_an_error(self) -> None:
        resp = await _impl(_Repo(recorded=False)).record_mr_sweep(_request())

        assert resp.recorded is False


def _snapshot() -> MrSweepSnapshot:
    sweep = SimpleNamespace(swept_at=_AT, interval_seconds=300, failure="")
    repos = [
        SimpleNamespace(repo_id=_API, state="read", cause="", open_merge_requests=1,
                        capped=False, observed_at=_AT),
        SimpleNamespace(repo_id=_WEB, state="no_forge", cause="", open_merge_requests=None,
                        capped=False, observed_at=_AT),
    ]
    reviewed = SimpleNamespace(repo_id=_API, provider_mr_id="m1", number=11, title="t",
                               source_branch="feat/x", head_sha="h2", web_url="u",
                               opened_at=None, outcome="refused", cause="not wired",
                               observed_at=_AT)
    mark = SimpleNamespace(reviewed_head_sha="h1", review_run_id="run-1", dispatched_at=_AT)
    return MrSweepSnapshot(
        sweep=sweep,  # type: ignore[arg-type]
        repositories=repos,  # type: ignore[arg-type]
        merge_requests=[(reviewed, mark)],  # type: ignore[list-item]
    )


@pytest.mark.asyncio
class TestWhatComesBack:
    async def test_never_looked_is_its_own_answer(self) -> None:
        resp = await _impl(_Repo(snapshot=None)).get_mr_sweep(
            GetMrSweepRequest(project_id=_PROJECT),
        )

        assert resp.swept is False
        assert resp.swept_at == 0 and not resp.repositories

    async def test_a_look_comes_back_through_the_enums_with_its_watermark(self) -> None:
        resp = await _impl(_Repo(snapshot=_snapshot())).get_mr_sweep(
            GetMrSweepRequest(project_id=_PROJECT),
        )

        assert resp.swept is True
        assert (resp.swept_at, resp.interval_seconds) == (int(_AT.timestamp()), 300)
        api, web = resp.repositories
        assert api.state == MrSweepRepositoryState.READ
        assert web.state == MrSweepRepositoryState.NO_FORGE
        assert web.open_merge_requests == 0  # the gateway turns this into an absence
        [mr] = resp.merge_requests
        # This look refused a NEW head; the review dispatched for the old one still shows.
        assert (mr.outcome, mr.head_sha, mr.reviewed_head_sha, mr.review_run_id) == (
            MrSweepOutcome.REFUSED, "h2", "h1", "run-1",
        )
        assert mr.review_dispatched_at == int(_AT.timestamp())

    async def test_a_read_without_a_project_is_refused(self) -> None:
        with pytest.raises(grpclib.GRPCError) as caught:
            await _impl(_Repo()).get_mr_sweep(GetMrSweepRequest(project_id=""))

        assert caught.value.status == grpclib.const.Status.INVALID_ARGUMENT
