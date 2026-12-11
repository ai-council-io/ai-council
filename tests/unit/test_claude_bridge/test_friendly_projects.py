"""Listing + resolving a project's friendly projects (ADR-051)."""
from __future__ import annotations

from typing import Any

import pytest
from claude_bridge.friendly_projects import FriendlyProjectsClient
from claude_bridge.project_resolver import ProjectNotAnalyzedError, ResolvedProject


class _FakeResponse:
    def __init__(self, status_code: int, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        return self._payload


class _FakeHttp:
    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def get(self, url: str, headers: dict[str, str]) -> _FakeResponse:
        self.calls.append((url, headers))
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


class _FakeResolver:
    """Stands in for ProjectResolver: id → path, or a raised error."""

    def __init__(self, table: dict[str, ResolvedProject | Exception]) -> None:
        self._table = table
        self.resolved: list[str] = []

    async def resolve(self, project_id: str, user_token: str = "") -> ResolvedProject:
        self.resolved.append(project_id)
        outcome = self._table[project_id]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _client(
    response: _FakeResponse | Exception,
    table: dict[str, ResolvedProject | Exception] | None = None,
) -> tuple[FriendlyProjectsClient, _FakeHttp, _FakeResolver]:
    resolver = _FakeResolver(table or {})
    client = FriendlyProjectsClient("http://gw:8000", resolver)  # type: ignore[arg-type]
    http = _FakeHttp(response)
    client._client = http  # type: ignore[assignment]  # noqa: SLF001
    return client, http, resolver


def _friends(*ids: str) -> dict[str, Any]:
    return {"friends": [{"id": i, "name": f"proj_{i}"} for i in ids]}


def _resolved(pid: str) -> ResolvedProject:
    return ResolvedProject(project_id=pid, project_name=f"proj_{pid}", project_path=f"/clones/{pid}")


@pytest.mark.asyncio
async def test_resolves_each_friend_to_a_host_path() -> None:
    client, http, resolver = _client(
        _FakeResponse(200, _friends("b", "c")),
        {"b": _resolved("b"), "c": _resolved("c")},
    )
    friends = await client.resolve("a", "tok")
    assert [f.name for f in friends] == ["proj_b", "proj_c"]
    assert [f.path for f in friends] == ["/clones/b", "/clones/c"]
    url, headers = http.calls[0]
    assert url == "http://gw:8000/api/v1/projects/a/friends"
    assert headers["Authorization"] == "Bearer tok"
    assert resolver.resolved == ["b", "c"]


@pytest.mark.asyncio
async def test_unanalyzed_friend_is_skipped_not_fatal() -> None:
    """One friend without a checkout must not stop the chat from opening."""
    client, _, _ = _client(
        _FakeResponse(200, _friends("b", "c")),
        {"b": ProjectNotAnalyzedError("no checkout"), "c": _resolved("c")},
    )
    friends = await client.resolve("a", "tok")
    assert [f.name for f in friends] == ["proj_c"]


@pytest.mark.asyncio
async def test_unresolvable_friend_is_skipped() -> None:
    client, _, _ = _client(
        _FakeResponse(200, _friends("b", "c")),
        {"b": ValueError("path does not exist"), "c": _resolved("c")},
    )
    friends = await client.resolve("a", "tok")
    assert [f.name for f in friends] == ["proj_c"]


@pytest.mark.asyncio
async def test_no_friends_returns_empty() -> None:
    client, _, _ = _client(_FakeResponse(200, {"friends": []}))
    assert await client.resolve("a", "tok") == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 404, 500])
async def test_non_200_yields_no_friends(status: int) -> None:
    client, _, _ = _client(_FakeResponse(status))
    assert await client.resolve("a", "tok") == ()


@pytest.mark.asyncio
async def test_transport_error_yields_no_friends() -> None:
    client, _, _ = _client(RuntimeError("connection refused"))
    assert await client.resolve("a", "tok") == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [None, [], {"friends": "nope"}, {"other": 1}])
async def test_malformed_payload_yields_no_friends(payload: object) -> None:
    client, _, _ = _client(_FakeResponse(200, payload))
    assert await client.resolve("a", "tok") == ()


@pytest.mark.asyncio
async def test_friend_without_id_is_ignored() -> None:
    client, _, resolver = _client(_FakeResponse(200, {"friends": [{"name": "x"}]}))
    assert await client.resolve("a", "tok") == ()
    assert resolver.resolved == []
