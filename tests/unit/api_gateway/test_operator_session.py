"""The operator's session token: minted on the Council host, with no password (RN-5.2 amendment).

The installation registers the local agent with a session token of the platform administrator. It used
to sign in with the administrator's password, so once that password had been changed in the UI an
upgrade left the agent switched off. The installer runs as root on the Council host: it can read
the signing key in the stack's .env, so a password asked of it protected nothing. The token now
comes from ``docker compose exec api-gateway python -m api_gateway.operator_session``.

What is pinned here:
* the administrator chosen — the one ``--email`` names, else the only active one; several and no
  name is refused with their addresses, never a guess;
* the token is the one a sign-in hands that administrator (the same function mints both);
* a state-service that is still starting is waited for, and a budget spent says so (exit 3);
* stdout carries the token and nothing else — the installation captures it whole.
"""
from __future__ import annotations

import inspect
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import jwt
import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.state.v1 import ListUsersResponse, UserInfo
from api_gateway import operator_session
from api_gateway.config import settings
from api_gateway.grpc_clients import UpstreamUnavailableError
from api_gateway.routes import auth


def _user(uid: str, email: str, role: str = "user", *, active: bool = True, settings_json: str = "") -> UserInfo:
    return UserInfo(id=uid, email=email, role=role, is_active=active, settings_json=settings_json)


def _pool(users: list[UserInfo], *, unavailable: int = 0) -> MagicMock:
    """state answers ``users`` page by page; the first ``unavailable`` calls find it not started."""
    pool = MagicMock()
    left = {"down": unavailable}

    async def list_users(request: Any) -> ListUsersResponse:  # noqa: ANN401 — a betterproto request
        if left["down"] > 0:
            left["down"] -= 1
            raise UpstreamUnavailableError("state", "ListUsers", cause=ConnectionRefusedError())
        size = request.pagination.page_size
        start = (request.pagination.page - 1) * size
        return ListUsersResponse(
            users=users[start:start + size],
            pagination=PaginatedResponse(total=len(users), page=request.pagination.page, page_size=size),
        )

    pool.state.list_users = AsyncMock(side_effect=list_users)
    pool.authz.list_companies_for_user = AsyncMock(return_value=MagicMock(memberships=[]))
    pool.authz.add_company_member = AsyncMock(return_value=MagicMock())
    return pool


def _claims(token: str) -> dict[str, Any]:
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])


@pytest.mark.asyncio
class TestTheAdministratorChosen:
    async def test_the_only_active_administrator_is_chosen_whoever_else_exists(self) -> None:
        users = [_user("u-1", "dev@x"), _user("a-0", "old@x", "admin", active=False), _user("a-1", "ops@x", "admin")]

        chosen = await operator_session.platform_administrator(_pool(users), "", ready_by=float("inf"))

        assert chosen.id == "a-1"

    async def test_the_named_administrator_wins_among_several(self) -> None:
        users = [_user("a-1", "one@x", "admin"), _user("a-2", "two@x", "admin")]

        chosen = await operator_session.platform_administrator(_pool(users), "two@x", ready_by=float("inf"))

        assert chosen.id == "a-2"

    async def test_a_name_that_is_no_longer_an_administrator_does_not_block_the_only_one(self) -> None:
        """The installation passes the seed administrator's address; it may have been renamed since."""
        users = [_user("u-1", "seed@x"), _user("a-1", "renamed@x", "admin")]

        chosen = await operator_session.platform_administrator(_pool(users), "seed@x", ready_by=float("inf"))

        assert chosen.id == "a-1"

    async def test_several_and_no_name_is_refused_with_their_addresses(self) -> None:
        users = [_user("a-1", "one@x", "admin"), _user("a-2", "two@x", "admin")]

        with pytest.raises(operator_session.NoAdministratorError) as refused:
            await operator_session.platform_administrator(_pool(users), "", ready_by=float("inf"))

        assert "one@x" in str(refused.value) and "two@x" in str(refused.value)
        assert "--email" in str(refused.value)

    async def test_no_active_administrator_is_refused_in_words(self) -> None:
        users = [_user("u-1", "dev@x"), _user("a-1", "gone@x", "admin", active=False)]

        with pytest.raises(operator_session.NoAdministratorError, match="no active platform administrator"):
            await operator_session.platform_administrator(_pool(users), "", ready_by=float("inf"))

    async def test_every_page_is_read(self) -> None:
        users = [_user(f"u-{i}", f"u{i}@x") for i in range(2 * operator_session.PAGE_SIZE)]
        users.append(_user("a-1", "ops@x", "admin"))

        chosen = await operator_session.platform_administrator(_pool(users), "", ready_by=float("inf"))

        assert chosen.id == "a-1"


@pytest.mark.asyncio
class TestTheToken:
    async def test_it_is_the_session_a_sign_in_hands_that_administrator(self) -> None:
        admin = _user("a-1", "ops@x", "admin", settings_json='{"draft_mode": true}')

        claims = _claims(await operator_session.operator_token(_pool([admin]), "", ready_by=float("inf")))

        assert claims["sub"] == "a-1"
        assert claims["email"] == "ops@x"
        assert claims["role"] == "admin"
        assert claims["type"] == "session"
        assert claims["draft_mode"] is True
        assert claims["company_id"] == settings.default_company_id


def test_sign_in_and_the_operator_mint_through_one_function() -> None:
    """Two places that build the token would drift: claims added to one would be missing from
    the other, and the agent would be registered by a session login never issues."""
    assert "access_token_for(" in inspect.getsource(auth.login)
    assert "access_token_for(" in inspect.getsource(operator_session.operator_token)
    assert "_create_access_token(" not in inspect.getsource(auth.login)


@pytest.mark.asyncio
class TestAStackStillStarting:
    async def test_state_service_starting_is_waited_for(self) -> None:
        pool = _pool([_user("a-1", "ops@x", "admin")], unavailable=2)

        token = await operator_session.operator_token(pool, "", ready_by=float("inf"), pause=0.0)

        assert _claims(token)["sub"] == "a-1"
        assert pool.state.list_users.await_count == 3

    async def test_a_budget_spent_says_what_did_not_answer(self) -> None:
        pool = _pool([_user("a-1", "ops@x", "admin")], unavailable=10_000)

        with pytest.raises(operator_session.CouncilNotReadyError, match="state"):
            await operator_session.operator_token(pool, "", ready_by=0.0, pause=0.0)


@pytest.mark.asyncio
class TestWhatTheOperatorSees:
    async def test_stdout_is_the_token_alone(self, capsys: pytest.CaptureFixture[str]) -> None:
        code = await operator_session.run(["--email", "ops@x"], _pool([_user("a-1", "ops@x", "admin")]))

        out, err = capsys.readouterr()
        assert code == 0, err
        assert out.count("\n") == 1
        assert _claims(out.strip())["sub"] == "a-1"

    async def test_a_refusal_goes_to_stderr_with_its_exit_code(self, capsys: pytest.CaptureFixture[str]) -> None:
        code = await operator_session.run([], _pool([_user("u-1", "dev@x")]))

        out, err = capsys.readouterr()
        assert code == 2
        assert out == ""
        assert "no active platform administrator" in err

    async def test_council_not_ready_is_exit_three(self, capsys: pytest.CaptureFixture[str]) -> None:
        code = await operator_session.run(["--ready-timeout", "0"], _pool([], unavailable=10_000))

        out, err = capsys.readouterr()
        assert code == 3
        assert out == ""
        assert "state" in err
