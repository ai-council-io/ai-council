"""A password sign-in is limited: failed attempts per client address and e-mail, every attempt per address.

Before OC-6.11 nothing bounded `POST /auth/login` (`knowledge/note/79e3df6fced4468fa4fd20c2e2af95e2`):
any number of guesses got an ordinary 401, and since ADR-231 each one also holds a state-service
hashing thread for ~0.3 s. Two limits now stand in front of the state-service call, so a refused
attempt costs no hash:

- failed attempts for one e-mail from one address — a guesser is stopped, the person who knows
  their password never is (a sign-in that succeeds does not count);
- every attempt from one address — what one address can make the installation spend.

The address is the client's, not the proxy's. Behind the UI's nginx every request arrives from
the `ui` container (measured on the stand: 172.30.1.15 for everybody), so the limit reads
`X-Real-IP`, which nginx overwrites, and only from a peer in `trusted_proxy_networks`.
`X-Forwarded-For` is never read: its left part is whatever the client wrote.

Driven through the real route with a stand-in for state-service.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from api_gateway.config import Settings, settings
from api_gateway.middleware.rate_limit import client_address, limiter, refresh_rate_limit_key
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

_PROXY = "172.30.1.15"
_OUTSIDER = "203.0.113.9"
_WRONG = "not the password"
_RIGHT = "the password"


@dataclass
class _User:
    email: str
    id: str = "u-1"
    name: str = "U"
    role: str = "user"
    is_active: bool = True
    settings_json: str = "{}"


_DISABLED = "disabled@x.io"


def _state_service() -> AsyncMock:
    async def _authenticate(request: Any) -> MagicMock:  # noqa: ANN401 — the proto request
        if request.email == _DISABLED and request.password == _RIGHT:
            return MagicMock(authenticated=False, error_detail="Account is disabled")
        if request.password == _RIGHT:
            return MagicMock(authenticated=True, user=_User(email=request.email), error_detail="")
        return MagicMock(authenticated=False, error_detail="Invalid email or password")

    return AsyncMock(side_effect=_authenticate)


@pytest.fixture
def authenticate(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    import api_gateway.routes.auth as auth_mod

    limiter.reset()
    monkeypatch.setattr(auth_mod, "_resolve_active_company", AsyncMock(return_value="co-1"))
    monkeypatch.setattr(auth_mod, "create_refresh_token", AsyncMock(return_value="rt"))
    return _state_service()


def _app(authenticate: AsyncMock) -> FastAPI:
    import api_gateway.routes.auth as auth_mod

    app = FastAPI()
    pool = MagicMock()
    pool.state.authenticate_user = authenticate
    app.state.grpc_pool = pool
    app.state.limiter = limiter
    app.include_router(auth_mod.router)
    return app


@pytest.fixture
async def from_outside(authenticate: AsyncMock) -> AsyncIterator[AsyncClient]:
    """A caller straight at the gateway, from an address the gateway does not trust as a proxy."""
    transport = ASGITransport(app=_app(authenticate), client=(_OUTSIDER, 40000))
    async with AsyncClient(transport=transport, base_url="http://gateway") as client:
        yield client


@pytest.fixture
async def through_nginx(authenticate: AsyncMock) -> AsyncIterator[AsyncClient]:
    """Every caller, as the gateway sees them behind the UI's nginx: one peer, the `ui` container."""
    transport = ASGITransport(app=_app(authenticate), client=(_PROXY, 40000))
    async with AsyncClient(transport=transport, base_url="http://gateway") as client:
        yield client


async def _sign_in(client: AsyncClient, email: str, password: str, **headers: str) -> Any:  # noqa: ANN401
    return await client.post("/api/v1/auth/login", json={"email": email, "password": password}, headers=headers)


def _limit(spec: str) -> int:
    return int(spec.split("/", 1)[0])


class TestFailedAttemptsForOneEmailFromOneAddress:
    async def test_the_attempt_past_the_limit_is_refused_without_reaching_the_state_service(
        self, from_outside: AsyncClient, authenticate: AsyncMock,
    ) -> None:
        allowed = _limit(settings.login_failure_rate_limit)
        statuses = [(await _sign_in(from_outside, "guessed@x.io", _WRONG)).status_code for _ in range(allowed)]

        refused = await _sign_in(from_outside, "guessed@x.io", _WRONG)

        assert statuses == [401] * allowed
        assert refused.status_code == 429
        assert authenticate.await_count == allowed, "a refused attempt still cost a hash in state-service"
        assert int(refused.headers["Retry-After"]) > 0
        assert "sign-in" in refused.json()["detail"].lower()

    async def test_the_right_password_is_refused_too_once_the_limit_is_reached(
        self, from_outside: AsyncClient,
    ) -> None:
        for _ in range(_limit(settings.login_failure_rate_limit)):
            await _sign_in(from_outside, "guessed@x.io", _WRONG)

        assert (await _sign_in(from_outside, "guessed@x.io", _RIGHT)).status_code == 429

    async def test_another_person_from_the_same_address_still_signs_in(self, from_outside: AsyncClient) -> None:
        for _ in range(_limit(settings.login_failure_rate_limit) + 1):
            await _sign_in(from_outside, "guessed@x.io", _WRONG)

        assert (await _sign_in(from_outside, "someone-else@x.io", _RIGHT)).status_code == 200

    async def test_a_sign_in_that_succeeds_does_not_count(self, from_outside: AsyncClient) -> None:
        statuses = [
            (await _sign_in(from_outside, "regular@x.io", _RIGHT)).status_code
            for _ in range(_limit(settings.login_failure_rate_limit) + 5)
        ]

        assert set(statuses) == {200}

    async def test_a_disabled_account_is_not_counted_as_a_failed_password(self, from_outside: AsyncClient) -> None:
        """Its password was right; state-service answers 403, and that is not a guess to count."""
        statuses = [
            (await _sign_in(from_outside, _DISABLED, _RIGHT)).status_code
            for _ in range(_limit(settings.login_failure_rate_limit) + 2)
        ]

        assert set(statuses) == {403}

    async def test_the_email_is_compared_as_the_person_types_it_in_any_case(self, from_outside: AsyncClient) -> None:
        for n in range(_limit(settings.login_failure_rate_limit)):
            await _sign_in(from_outside, "Guessed@X.io" if n % 2 else "guessed@x.io", _WRONG)

        assert (await _sign_in(from_outside, "GUESSED@x.io", _WRONG)).status_code == 429


class TestEveryAttemptFromOneAddress:
    async def test_the_attempt_past_the_address_limit_is_refused(
        self, from_outside: AsyncClient, authenticate: AsyncMock,
    ) -> None:
        allowed = _limit(settings.login_rate_limit)
        for n in range(allowed):
            await _sign_in(from_outside, f"person-{n}@x.io", _RIGHT if n % 2 else _WRONG)

        refused = await _sign_in(from_outside, "fresh@x.io", _RIGHT)

        assert refused.status_code == 429
        assert authenticate.await_count == allowed

    async def test_the_address_limit_is_wider_than_the_failure_limit(self) -> None:
        assert _limit(settings.login_rate_limit) > _limit(settings.login_failure_rate_limit)


class TestTheAddressIsTheClientsNotTheProxys:
    async def test_two_people_behind_nginx_are_counted_apart(self, through_nginx: AsyncClient) -> None:
        for _ in range(_limit(settings.login_failure_rate_limit) + 1):
            await _sign_in(through_nginx, "shared@x.io", _WRONG, **{"X-Real-IP": "198.51.100.1"})

        other = await _sign_in(through_nginx, "shared@x.io", _WRONG, **{"X-Real-IP": "198.51.100.2"})

        assert other.status_code == 401

    async def test_a_caller_the_gateway_does_not_trust_cannot_choose_its_address(
        self, from_outside: AsyncClient,
    ) -> None:
        for n in range(_limit(settings.login_failure_rate_limit)):
            await _sign_in(from_outside, "guessed@x.io", _WRONG, **{"X-Real-IP": f"198.51.100.{n + 1}"})

        refused = await _sign_in(from_outside, "guessed@x.io", _WRONG, **{"X-Real-IP": "198.51.100.200"})

        assert refused.status_code == 429

    async def test_forwarded_for_is_not_read(self, through_nginx: AsyncClient) -> None:
        """Its left part is written by the client: rotating it must not buy fresh attempts."""
        for n in range(_limit(settings.login_failure_rate_limit)):
            await _sign_in(through_nginx, "guessed@x.io", _WRONG, **{"X-Forwarded-For": f"198.51.100.{n + 1}"})

        refused = await _sign_in(through_nginx, "guessed@x.io", _WRONG, **{"X-Forwarded-For": "198.51.100.200"})

        assert refused.status_code == 429

    def test_a_real_ip_that_is_not_an_address_is_not_taken(self) -> None:
        request = MagicMock(client=MagicMock(host=_PROXY), headers={"x-real-ip": "not-an-address"})

        assert client_address(request) == _PROXY

    def test_the_refresh_fallback_counts_the_client_too(self) -> None:
        behind_nginx = MagicMock(cookies={}, client=MagicMock(host=_PROXY), headers={"x-real-ip": "198.51.100.7"})

        assert refresh_rate_limit_key(behind_nginx) == "ip:198.51.100.7"


class TestTheSettings:
    def test_an_empty_value_means_the_default(self) -> None:
        empty = Settings(login_rate_limit="", login_failure_rate_limit="", trusted_proxy_networks="")
        default = Settings()

        assert empty.login_rate_limit == default.login_rate_limit
        assert empty.login_failure_rate_limit == default.login_failure_rate_limit
        assert empty.trusted_proxy_networks == default.trusted_proxy_networks

    def test_a_limit_that_does_not_parse_stops_the_start(self) -> None:
        with pytest.raises(ValidationError, match="login_rate_limit"):
            Settings(login_rate_limit="a lot")
        with pytest.raises(ValidationError, match="login_failure_rate_limit"):
            Settings(login_failure_rate_limit="a lot")

    def test_a_network_that_does_not_parse_stops_the_start(self) -> None:
        with pytest.raises(ValidationError, match="trusted_proxy_networks"):
            Settings(trusted_proxy_networks="10.0.0.0/8,the office")
