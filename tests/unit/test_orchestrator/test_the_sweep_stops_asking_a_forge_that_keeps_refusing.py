"""A repository in backoff is not polled, and every poll writes what it learned.

## What it used to do instead

Ask every sweep, forever. Measured on production 2026-09-14: project ab000000's repository
`big-crm` had been deleted or renamed on the forge, and the commit-poll sweep produced 288
`Forge poll failed … forge HTTP 404` warnings in a day against it.

Swallowing the refusal is deliberate and stays — one dead repository must not pause the
sweep for every other project (`knowledge/decision/e9410f167a6b400c9a5e48522c1e8c03`). What
is added is that the swallow now teaches the next sweep something.

## Why this is two tests and not one

The two halves fail independently and neither can see the other's failure:

* the LISTING decides the skip, from a proto field the state service fills;
* the POLL writes the outcome that moves that field.

A listing that skips nothing keeps the 288 warnings with a full backoff table behind it; a
poll that records nothing leaves the table empty and the listing correctly skipping nobody.
Both look like a working feature from the other side.

## The seam this deliberately does NOT cross

No workflow change, and therefore no `workflow.patched` and no new replay fixture. The skip
is decided inside the listing activity and the write happens inside the poll activity, so
the workflow issues exactly the commands it issued before. That is not an accident of
implementation: putting the write in the workflow would have meant a new activity command in
every existing history, for a fact the activity already holds.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from orchestrator_service.activities import project_poll


@dataclass
class _Repo:
    id: str = "r1"
    name: str = "big-crm"
    provider: str = "gitlab"
    provider_repo_id: str = "207"
    default_branch: str = "main"
    canonical_url: str = ""
    local_path: str = ""
    last_polled_sha: str = "abc"
    poll_next_at: Any = None


class _Ts:
    """A betterproto ``Timestamp`` as the state service fills it: ``seconds=0`` is
    ABSENT, which is what a NULL column and a successful poll both mean."""

    def __init__(self, seconds: int) -> None:
        self.seconds = seconds


@dataclass
class _Project:
    repositories: list[_Repo]


_NOW = datetime(2026, 9, 18, 12, 0, tzinfo=UTC)


def _at(when: datetime) -> _Ts:
    return _Ts(int(when.timestamp()))


class TestTheListingHoldsBackWhatIsNotDue:
    def test_a_repository_in_backoff_is_not_returned(self) -> None:
        project = _Project([_Repo(poll_next_at=_at(_NOW + timedelta(hours=3)))])

        repos, held = project_poll._map_repos_to_poll(project, now=_NOW)

        assert repos == []
        assert held == 1

    def test_one_whose_wait_has_passed_comes_back(self) -> None:
        """The other direction, and the reason a cap exists at all: a repository
        restored on the forge must return to the sweep on its own."""
        project = _Project([_Repo(poll_next_at=_at(_NOW - timedelta(minutes=1)))])

        repos, held = project_poll._map_repos_to_poll(project, now=_NOW)

        assert [r.repository_id for r in repos] == ["r1"]
        assert held == 0

    def test_a_repository_that_never_failed_is_due(self) -> None:
        """Every row predating migration 063 reads as this, so a listing that treated
        an absent stamp as "not due" would stop polling the whole install."""
        project = _Project([_Repo(poll_next_at=None), _Repo(id="r2", poll_next_at=_Ts(0))])

        repos, held = project_poll._map_repos_to_poll(project, now=_NOW)

        assert [r.repository_id for r in repos] == ["r1", "r2"]
        assert held == 0

    def test_the_held_back_one_does_not_shift_which_repository_is_first(self) -> None:
        """`is_first` mirrors its watermark into the legacy project column (M3.1).
        Deriving it from the FILTERED list would hand that role to the second
        repository on any sweep where the first is backing off — a silent rewrite of
        a different project's field."""
        project = _Project([
            _Repo(id="r1", poll_next_at=_at(_NOW + timedelta(hours=3))),
            _Repo(id="r2"),
        ])

        repos, _ = project_poll._map_repos_to_poll(project, now=_NOW)

        assert [(r.repository_id, r.is_first) for r in repos] == [("r2", False)]


class _Stub:
    def __init__(self) -> None:
        self.outcomes: list[tuple[str, bool, str]] = []

    async def record_repository_poll_outcome(self, req: Any) -> Any:
        self.outcomes.append((req.repository_id, req.reached, req.reason))
        return object()


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> _Stub:
    """Captures what the poll writes back, with the forge's answer scripted per test."""
    stub = _Stub()

    def fake_create_stub(cls: Any, _address: str, **_kw: Any) -> tuple[Any, Any]:
        class _Channel:
            def close(self) -> None: ...
        if "State" in cls.__name__:
            return stub, _Channel()
        return _forge, _Channel()

    monkeypatch.setattr(project_poll, "create_stub", fake_create_stub)

    async def _close(_channel: Any) -> None: ...

    monkeypatch.setattr(project_poll, "close_channel_safely", _close)
    return stub


class _Forge:
    answer: Any = None

    async def poll_since(self, _req: Any) -> Any:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


_forge = _Forge()


class TestEveryPollWritesWhatItLearned:
    @pytest.mark.asyncio
    async def test_a_refusal_is_recorded_as_unreached_with_the_forges_words(
        self, recorded: _Stub,
    ) -> None:
        _forge.answer = RuntimeError("forge HTTP 404")

        result = await project_poll.poll_repository_commits(
            "owner", "proj", project_poll.RepoToPoll(
                repository_id="r1", name="big-crm", provider="gitlab",
                provider_repo_id="207", branch="main", last_polled_sha="",
            ),
        )

        assert result.unreachable_reason == "forge HTTP 404"
        assert recorded.outcomes == [("r1", False, "forge HTTP 404")]

    @pytest.mark.asyncio
    async def test_a_quiet_branch_counts_as_reached(self, recorded: _Stub) -> None:
        """The control that decides whether this feature helps or breaks the install.
        Most successful polls find nothing; reading THAT as a failure would back every
        healthy repository off to a daily poll within an hour."""
        _forge.answer = type("R", (), {"commits": []})()

        result = await project_poll.poll_repository_commits(
            "owner", "proj", project_poll.RepoToPoll(
                repository_id="r1", name="big-crm", provider="gitlab",
                provider_repo_id="207", branch="main", last_polled_sha="",
            ),
        )

        assert result.unreachable_reason == ""
        assert recorded.outcomes == [("r1", True, "")]

    @pytest.mark.asyncio
    async def test_the_write_failing_does_not_fail_the_poll(
        self, recorded: _Stub, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The poll's answer is what the sweep needs; the backoff is bookkeeping. A
        state-service hiccup must not turn a successful poll into a lost commit."""
        _forge.answer = type("R", (), {"commits": [type("C", (), {"sha": "deadbeef"})()]})()

        async def _boom(_req: Any) -> Any:
            raise RuntimeError("state-service is down")

        monkeypatch.setattr(recorded, "record_repository_poll_outcome", _boom)

        result = await project_poll.poll_repository_commits(
            "owner", "proj", project_poll.RepoToPoll(
                repository_id="r1", name="big-crm", provider="gitlab",
                provider_repo_id="207", branch="main", last_polled_sha="",
            ),
        )

        assert result.has_new_commits is True
        assert result.new_head_sha == "deadbeef"
