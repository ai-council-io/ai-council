"""``GET /api/v1/admin/forge-providers/{provider}/installations`` (ADR-172).

The GitHub App's installations as GitHub lists them, each marked with whether Council recorded
it. Admin-only, a thin proxy of forge-service ``ListAppInstallations``: the fixture is the real
proto response the RPC returns, so a field the route forgets to carry fails here.
"""
from __future__ import annotations

import dataclasses
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    AppInstallation,
    ListAppInstallationsRequest,
    ListAppInstallationsResponse,
)
from api_gateway.routes.forge_admin import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

_RECORDED = AppInstallation(
    installation_id="165778124",
    account_login="wirbi",
    account_type="User",
    repository_selection="selected",
    html_url="https://github.com/settings/installations/165778124",
    installed_at=Timestamp(seconds=1790599073),
    recorded=True,
    recorded_for_user_id="41a10e93-d6d8-45eb-98a8-2d635d2f7bde",
    recorded_for_email="admin@ai-council.local",
    suspended=False,
)
_UNRECORDED = AppInstallation(
    installation_id="170000001",
    account_login="acme",
    account_type="Organization",
    repository_selection="all",
    html_url="https://github.com/organizations/acme/settings/installations/170000001",
    installed_at=Timestamp(seconds=0),
    recorded=False,
    suspended=True,
)


def _make_app(
    *,
    forge_return: ListAppInstallationsResponse | None = None,
    forge_exc: BaseException | None = None,
    user_role: str = "admin",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.forge = AsyncMock()
    pool.forge.list_app_installations = AsyncMock(
        return_value=forge_return or ListAppInstallationsResponse(installations=[], complete=True),
        side_effect=forge_exc,
    )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "admin-uuid"
        request.state.user_role = user_role
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _get(app: FastAPI, provider: str = "github") -> tuple[int, dict]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.get(f"/api/v1/admin/forge-providers/{provider}/installations")
    return resp.status_code, resp.json()


@pytest.mark.asyncio
class TestListAppInstallations:
    async def test_admin_only(self) -> None:
        app, pool = _make_app(user_role="user")
        status, _ = await _get(app)
        assert status == 403
        pool.forge.list_app_installations.assert_not_called()

    async def test_every_field_of_the_rpc_reaches_the_reader(self) -> None:
        app, pool = _make_app(forge_return=ListAppInstallationsResponse(
            installations=[_RECORDED, _UNRECORDED], complete=False,
        ))

        status, body = await _get(app)

        assert status == 200
        pool.forge.list_app_installations.assert_awaited_once_with(
            ListAppInstallationsRequest(provider="github"),
        )
        assert body["complete"] is False
        recorded, unrecorded = body["installations"]
        assert recorded == {
            "installation_id": "165778124",
            "account_login": "wirbi",
            "account_type": "User",
            "repository_selection": "selected",
            "html_url": "https://github.com/settings/installations/165778124",
            "installed_at": 1790599073,
            "recorded": True,
            "recorded_for_user_id": "41a10e93-d6d8-45eb-98a8-2d635d2f7bde",
            "recorded_for_email": "admin@ai-council.local",
            "suspended": False,
        }
        # An unknown install time is absent, not the epoch; an unrecorded row names nobody.
        assert unrecorded["installed_at"] is None
        assert unrecorded["recorded"] is False
        assert unrecorded["recorded_for_user_id"] is None
        assert unrecorded["recorded_for_email"] is None
        assert unrecorded["suspended"] is True

    async def test_the_projection_names_every_field_the_message_has(self) -> None:
        # Derived from the producer's message, not from a list typed here: a field added to
        # AppInstallation and not carried by the route fails this test.
        from api_gateway.schemas.forge_admin import AppInstallationView

        message_fields = {f.name for f in dataclasses.fields(AppInstallation)}
        assert message_fields == set(AppInstallationView.model_fields)

    async def test_a_refusal_keeps_the_services_sentence(self) -> None:
        sentence = (
            "The GitHub App is not configured — set its App ID and private key in "
            "Settings > Git Forges."
        )
        app, _ = _make_app(forge_exc=grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION, sentence,
        ))
        status, body = await _get(app)
        assert status == 409
        assert body["detail"] == sentence

    async def test_state_or_github_not_answering_is_503_with_the_reason(self) -> None:
        app, _ = _make_app(forge_exc=grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "state-service did not answer which installations",
        ))
        status, body = await _get(app)
        assert status == 503
        assert "state-service" in body["detail"]

    async def test_an_unknown_provider_is_400_before_a_call(self) -> None:
        app, pool = _make_app()
        status, _ = await _get(app, provider="no-such-forge")
        assert status == 400
        pool.forge.list_app_installations.assert_not_called()
