"""An impediment report a host job files is signed by the job, not by the person it acts for.

`report_impediment` leaves `reported_by` empty unless the agent names itself, and the gateway then
signs the report with the caller it authenticated. For a host job that caller is the owner of the
ticket source — the job's token is that person's — so the page read "SAID BY 41A10E93-…": the local
admin's user id, on ten reports no person wrote (local stand, 2026-09-16 … 09-28).

The token now names its job (`job` claim, minted in-stack only) and carries the owner's email, so
the signature says what is true: which job spoke, and for whom. An agent that names itself is
still taken at its word — the route's documented rule — and a person's token signs as before.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from ai_council_shared.auth import mint_session_token
from api_gateway.middleware.auth import AuthMiddleware
from api_gateway.routes.agent_impediment_reports import _speaker
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

_OWNER = "41a10e93-d6d8-45eb-98a8-2d635d2f7bde"
_SECRET = "test-secret-key-for-unit-tests-32bytes!"


def _request(**state: object) -> SimpleNamespace:
    return SimpleNamespace(state=SimpleNamespace(**state))


@pytest.mark.parametrize(
    ("state", "claimed", "expected"),
    [
        # A distillation job's token: the job and the owner it acts for.
        ({"user_id": _OWNER, "user_email": "admin@ai-council.local", "job": "ticket_distill"},
         "", "ticket_distill job for admin@ai-council.local"),
        # A job token that carries no email: the id is still the true owner.
        ({"user_id": _OWNER, "user_email": "", "job": "ticket_distill"},
         "", f"ticket_distill job for {_OWNER}"),
        # A host job whose token names no job (document ingest and review share one minter):
        # still a machine, and the page says so.
        ({"user_id": _OWNER, "user_email": "", "job": "", "treeless": True},
         "", f"host job for {_OWNER}"),
        # A person's own token: unchanged — the email, else the id.
        ({"user_id": _OWNER, "user_email": "admin@ai-council.local", "job": ""},
         "", "admin@ai-council.local"),
        ({"user_id": _OWNER, "user_email": None}, "", _OWNER),
        # An agent that names itself is taken at its word, job or not.
        ({"user_id": _OWNER, "user_email": "admin@ai-council.local", "job": "ticket_distill"},
         "ticket-distill for #49003", "ticket-distill for #49003"),
    ],
)
def test_the_signature_names_who_spoke(state: dict[str, object], claimed: str, expected: str) -> None:
    assert _speaker(_request(**state), claimed) == expected  # type: ignore[arg-type]


@pytest.fixture
def _secret() -> Iterator[None]:
    with patch("api_gateway.middleware.auth.settings") as mock:
        mock.jwt_secret = _SECRET
        mock.jwt_algorithm = "HS256"
        yield


async def _state_seen(token: str) -> dict[str, object]:
    """What a route sees on `request.state` after the real middleware read *token*."""
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/echo")
    async def echo(request: Request) -> dict[str, object]:
        return {
            "job": getattr(request.state, "job", None),
            "user_email": getattr(request.state, "user_email", None),
        }

    app.state.grpc_pool = MagicMock()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.get("/echo", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.mark.asyncio
@pytest.mark.usefixtures("_secret")
class TestTheMiddlewareCarriesTheJob:
    async def test_a_job_token_reaches_the_route_with_its_job_and_its_owner(self) -> None:
        token = mint_session_token(
            _OWNER, _SECRET, email="admin@ai-council.local", job="ticket_distill", treeless=True,
        )
        assert await _state_seen(token) == {
            "job": "ticket_distill", "user_email": "admin@ai-council.local",
        }

    async def test_a_login_token_reaches_the_route_with_no_job(self) -> None:
        """The control: stamped explicitly, so no route has to guess what "missing" means."""
        token = mint_session_token(_OWNER, _SECRET, email="admin@ai-council.local")
        assert (await _state_seen(token))["job"] == ""
