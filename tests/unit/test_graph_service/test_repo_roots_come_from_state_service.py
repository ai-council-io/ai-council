"""The repository roots a path glob is read against come from state-service, and an outage costs a
spelling, never the delivery (ADR-148).

`graph_service.domain.repo_roots` is asked on every path delivery, so it is cached; it is asked
of another service, so it can fail. What is pinned: the names are the `Repository.name` rows,
one project's answer is served from the cache within `TTL_S` and asked again after it, a failed
lookup serves the last answer (names are immutable, so a stale list is right about every
repository it names) or none, and a project id that is empty asks nothing.

The double replaces the stub factory — the one seam where state-service is reached — so the
breaker, the retry and the cache all run as they do in the service.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from ai_council_proto.ai_council.state.v1 import ListRepositoriesResponse, Repository
from ai_council_shared.resilience import get_all_breakers
from graph_service.domain import repo_roots

PID = "11111111-1111-1111-1111-111111111111"


class _State:
    """Answers `ListRepositories` with the names it holds, or raises what it is told to."""

    def __init__(self, names: list[str]) -> None:
        self.names = names
        self.calls = 0
        self.error: Exception | None = None

    def stub(self, *_a: Any, **_k: Any) -> tuple[Any, None]:  # noqa: ANN401
        state = self

        class _Stub:
            async def list_repositories(self, request: Any, **_kw: Any) -> ListRepositoriesResponse:  # noqa: ANN401
                state.calls += 1
                if state.error is not None:
                    raise state.error
                assert request.project_id == PID
                return ListRepositoriesResponse(
                    repositories=[Repository(name=n, project_id=PID) for n in state.names],
                )

        return _Stub(), None


def _reset() -> None:
    """The cache and the breaker are process-wide: another test's failed lookups must not open the
    breaker under this one, nor its answers be served here."""
    repo_roots.forget_all()
    breaker = get_all_breakers().get("state-service:list-repositories")
    if breaker is not None:
        breaker.close()


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch) -> Iterator[_State]:
    _reset()
    fake = _State(["db-setup", "airflow", "devenv"])
    monkeypatch.setattr(repo_roots, "create_stub", fake.stub)

    async def _close(_channel: Any) -> None:  # noqa: ANN401
        return None

    monkeypatch.setattr(repo_roots, "close_channel_safely", _close)
    yield fake
    _reset()


@pytest.mark.asyncio
async def test_the_roots_are_the_repository_names(state: _State) -> None:
    assert await repo_roots.repo_roots("state:1", PID) == ("airflow", "db-setup", "devenv")


@pytest.mark.asyncio
async def test_one_project_is_asked_once_within_the_lifetime(state: _State) -> None:
    await repo_roots.repo_roots("state:1", PID)
    await repo_roots.repo_roots("state:1", PID)
    assert state.calls == 1


@pytest.mark.asyncio
async def test_it_is_asked_again_once_the_answer_is_old(
    state: _State, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(repo_roots.time, "monotonic", lambda: clock[0])
    await repo_roots.repo_roots("state:1", PID)
    state.names = ["airflow"]
    clock[0] += repo_roots.TTL_S + 1

    assert await repo_roots.repo_roots("state:1", PID) == ("airflow",)
    assert state.calls == 2


@pytest.mark.asyncio
async def test_an_outage_serves_the_last_answer(
    state: _State, monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(repo_roots.time, "monotonic", lambda: clock[0])
    await repo_roots.repo_roots("state:1", PID)
    state.error = RuntimeError("state-service is down")
    clock[0] += repo_roots.TTL_S + 1

    assert await repo_roots.repo_roots("state:1", PID) == ("airflow", "db-setup", "devenv")


@pytest.mark.asyncio
async def test_an_outage_with_nothing_cached_answers_none(state: _State) -> None:
    state.error = RuntimeError("state-service is down")

    assert await repo_roots.repo_roots("state:1", PID) == ()


@pytest.mark.asyncio
async def test_an_empty_project_asks_nothing(state: _State) -> None:
    assert await repo_roots.repo_roots("state:1", "") == ()
    assert state.calls == 0
