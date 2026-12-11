"""What a user may do in a project's AI Chat, read from their RBAC grants (ADR-050, ADR-120).

One read of ``/auth/me/permissions`` answers all three questions — may they open the chat
(``chat:view``), run a turn (``chat:edit``), and which profile the turn runs under
(``chat:operate``) — through the gateway's own lattice (``is_allowed``) and bypass order.
"""
from __future__ import annotations

from typing import Any

import pytest
from claude_bridge.chat_policy import ANALYST, OPERATOR
from claude_bridge.permissions_client import ChatAccess, PermissionsClient

_PROJECT = "11111111-1111-1111-1111-111111111111"


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict[str, Any] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload or {}

    def json(self) -> dict[str, Any]:
        return self._payload


class _FakeClient:
    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response
        self.calls: list[tuple[str, dict[str, str]]] = []

    async def get(self, url: str, *, headers: dict[str, str]) -> _FakeResponse:
        self.calls.append((url, headers))
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _client(response: _FakeResponse | Exception) -> tuple[PermissionsClient, _FakeClient]:
    fake = _FakeClient(response)
    client = PermissionsClient("http://gw:8000/")
    client._client = fake  # type: ignore[assignment]  # noqa: SLF001
    return client, fake


def _grant(feature: str, action: str, scope: str, *, allow: bool = True) -> dict[str, Any]:
    return {
        "resource_type": "project_feature",
        "scope_id": scope,
        "feature": feature,
        "action": action,
        "allow": allow,
    }


def _payload(**kwargs: Any) -> dict[str, Any]:
    base = {
        "user_id": "u1",
        "company_id": "c1",
        "is_platform_admin": False,
        "is_company_manager": False,
        "permissions": [],
    }
    base.update(kwargs)
    return base


async def _access(
    client: PermissionsClient, *, token: str = "tok", user: str = "u1", owner: bool = False,
) -> ChatAccess | None:
    return await client.chat_access(token, user, _PROJECT, is_owner=owner)


async def _profile(client: PermissionsClient) -> object:
    access = await _access(client)
    assert access is not None
    return access.profile


@pytest.mark.asyncio
async def test_platform_admin_may_do_everything() -> None:
    client, _ = _client(_FakeResponse(200, _payload(is_platform_admin=True)))
    assert await _access(client) == ChatAccess(view=True, edit=True, profile=OPERATOR)


@pytest.mark.asyncio
async def test_company_manager_may_do_everything() -> None:
    client, _ = _client(_FakeResponse(200, _payload(is_company_manager=True)))
    assert await _access(client) == ChatAccess(view=True, edit=True, profile=OPERATOR)


@pytest.mark.asyncio
async def test_wildcard_operate_grant_gets_operator() -> None:
    client, _ = _client(
        _FakeResponse(200, _payload(permissions=[_grant("chat", "operate", "*")])),
    )
    assert await _profile(client) == OPERATOR


@pytest.mark.asyncio
async def test_project_scoped_operate_grant_gets_operator() -> None:
    client, _ = _client(
        _FakeResponse(200, _payload(permissions=[_grant("chat", "operate", _PROJECT)])),
    )
    assert await _profile(client) == OPERATOR


@pytest.mark.asyncio
async def test_operate_grant_for_another_project_does_not_leak() -> None:
    client, _ = _client(
        _FakeResponse(200, _payload(permissions=[_grant("chat", "operate", "other-id")])),
    )
    assert await _profile(client) == ANALYST


@pytest.mark.asyncio
async def test_explicit_deny_beats_wildcard_allow() -> None:
    """A deny on the project overrides a company-wide allow — same rule the
    gateway's lattice applies."""
    client, _ = _client(
        _FakeResponse(200, _payload(permissions=[
            _grant("chat", "operate", "*"),
            _grant("chat", "operate", _PROJECT, allow=False),
            _grant("chat", "view", "*"),
            _grant("chat", "view", _PROJECT, allow=False),
        ])),
    )
    assert await _access(client) == ChatAccess(view=False, edit=False, profile=ANALYST)


@pytest.mark.asyncio
async def test_view_and_edit_are_separate_grants() -> None:
    client, _ = _client(
        _FakeResponse(200, _payload(permissions=[_grant("chat", "view", "*")])),
    )
    assert await _access(client) == ChatAccess(view=True, edit=False, profile=ANALYST)
    client, _ = _client(
        _FakeResponse(200, _payload(permissions=[_grant("chat", "edit", _PROJECT)])),
    )
    assert await _access(client) == ChatAccess(view=False, edit=True, profile=ANALYST)


@pytest.mark.asyncio
async def test_no_grants_may_do_nothing() -> None:
    client, _ = _client(_FakeResponse(200, _payload()))
    assert await _access(client) == ChatAccess(view=False, edit=False, profile=ANALYST)


@pytest.mark.asyncio
async def test_the_project_owner_may_read_and_write_but_is_not_made_an_operator() -> None:
    """Ownership opens the chat as it opens every other project feature. The operator profile
    is a full shell on the host (ADR-050); owning a project does not hand that out — it stays
    with the platform admin, the company manager, and an explicit ``chat:operate`` grant."""
    client, _ = _client(_FakeResponse(200, _payload()))
    assert await _access(client, owner=True) == ChatAccess(view=True, edit=True, profile=ANALYST)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 500, 503])
async def test_a_failed_lookup_answers_nothing(status: int) -> None:
    """Not "no": the caller may well hold the grants. The bridge refuses with a retryable
    message instead of either opening the chat or telling them they lack access."""
    client, _ = _client(_FakeResponse(status))
    assert await _access(client) is None


@pytest.mark.asyncio
async def test_a_transport_error_answers_nothing() -> None:
    client, _ = _client(RuntimeError("connection refused"))
    assert await _access(client) is None


@pytest.mark.asyncio
async def test_a_malformed_body_answers_nothing() -> None:
    client, _ = _client(_FakeResponse(200, {"permissions": "not a list"}))
    assert await _access(client) is None


@pytest.mark.asyncio
async def test_sends_the_users_bearer_token() -> None:
    client, fake = _client(_FakeResponse(200, _payload()))
    await _access(client, token="tok-abc")
    url, headers = fake.calls[0]
    assert url == "http://gw:8000/api/v1/auth/me/permissions"
    assert headers["Authorization"] == "Bearer tok-abc"


@pytest.mark.asyncio
async def test_result_is_cached_per_user() -> None:
    client, fake = _client(
        _FakeResponse(200, _payload(permissions=[_grant("chat", "operate", "*")])),
    )
    assert await _profile(client) == OPERATOR
    assert await _profile(client) == OPERATOR
    assert len(fake.calls) == 1, "second call should hit the cache"
    # A different user must NOT read the first user's cached grants.
    assert (await _access(client, token="tok2", user="u2")) is not None
    assert len(fake.calls) == 2


@pytest.mark.asyncio
async def test_ownership_is_applied_after_the_cache() -> None:
    """The cache holds what the GRANTS say; ownership is the caller's fact about this project,
    applied on every read — so one cached answer serves the owner and a non-owner alike."""
    client, fake = _client(_FakeResponse(200, _payload()))
    assert (await _access(client, owner=True)) == ChatAccess(view=True, edit=True, profile=ANALYST)
    assert (await _access(client, owner=False)) == ChatAccess(view=False, edit=False, profile=ANALYST)
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_failure_is_not_cached() -> None:
    """A transient outage must not pin the answer for the TTL."""
    client, fake = _client(RuntimeError("boom"))
    assert await _access(client) is None
    assert await _access(client) is None
    assert len(fake.calls) == 2
