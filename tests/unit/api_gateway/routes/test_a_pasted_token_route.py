"""``PUT /api/v1/auth/forge/{provider}/token`` — a thin proxy to ConnectWithToken (ADR-213).

The route never sees whether a token is good: forge-service judges the address and the token.
What the route owns is the shape at the seam — two grants, the body forwarded verbatim, the
token never in a response, and forge-service's sentence carried through on a refusal.
"""
from __future__ import annotations

import dataclasses
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ConnectWithTokenResponse,
    ForgeUserConnection,
    GetRequestedScopesResponse,
)
from api_gateway.routes.forge_credentials import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from tests.unit.api_gateway.authz_stubs import stub_permissions

_CONNECTION = ForgeUserConnection(
    provider="gitlab", scopes=["REPO_READ"], connected_at=Timestamp(seconds=1_700_000_000),
    auth_method="personal_token", account_username="jdoe",
)


def _app(*, answer: object = None) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    pool.forge = AsyncMock()
    pool.forge.connect_with_token = AsyncMock(
        return_value=ConnectWithTokenResponse(connection=_CONNECTION),
        side_effect=answer if isinstance(answer, BaseException) else None,
    )
    pool.forge.get_requested_scopes = AsyncMock(return_value=GetRequestedScopesResponse(scopes=""))
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.user_id = "user-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


async def _put(app: FastAPI, body: dict[str, Any], provider: str = "gitlab") -> Any:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.put(f"/api/v1/auth/forge/{provider}/token", json=body)


@pytest.mark.asyncio
class TestPutForgeToken:
    async def test_the_body_reaches_forge_service_and_the_token_never_comes_back(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, allow=[("settings", "forge_providers"), ("settings", "forges")])
        app, pool = _app()
        resp = await _put(app, {
            "base_url": "https://git.example.test/", "token": "s3cret-pasted", "token_login": "jane@example.test",
        })
        assert resp.status_code == 200
        req = pool.forge.connect_with_token.await_args.args[0]
        assert (req.user_id, req.provider, req.base_url, req.token, req.token_login) == (
            "user-1", "gitlab", "https://git.example.test", "s3cret-pasted", "jane@example.test",
        )
        assert "s3cret-pasted" not in resp.text
        connection = resp.json()["connection"]
        assert set(connection) == {f.name for f in dataclasses.fields(ForgeUserConnection)}
        assert (connection["auth_method"], connection["account_username"]) == (
            "personal_token", "jdoe",
        )

    @pytest.mark.parametrize("granted", [
        [("settings", "forge_providers")],
        [("settings", "forges")],
    ])
    async def test_both_grants_are_needed(
        self, monkeypatch: pytest.MonkeyPatch, granted: list[tuple[str, str]],
    ) -> None:
        """Owning a credential is the forge's on/off switch for a user; connecting is the
        other half. Either alone is refused before forge-service is asked."""
        stub_permissions(monkeypatch, allow=granted)
        app, pool = _app()
        resp = await _put(app, {"token": "t"})
        assert resp.status_code == 403
        pool.forge.connect_with_token.assert_not_awaited()

    @pytest.mark.parametrize(("status", "http"), [
        (grpclib.const.Status.INVALID_ARGUMENT, 400),
        (grpclib.const.Status.UNAVAILABLE, 503),
    ])
    async def test_a_refusal_carries_forge_service_s_sentence(
        self, monkeypatch: pytest.MonkeyPatch, status: grpclib.const.Status, http: int,
    ) -> None:
        stub_permissions(monkeypatch, allow=[("settings", "forge_providers"), ("settings", "forges")])
        app, _ = _app(answer=grpclib.GRPCError(status, "GitLab refused the token (HTTP 401)"))
        resp = await _put(app, {"token": "t"})
        assert resp.status_code == http
        assert "refused the token" in resp.json()["detail"]

    async def test_what_the_route_can_judge_itself_is_judged_there(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        stub_permissions(monkeypatch, allow=[("settings", "forge_providers"), ("settings", "forges")])
        app, pool = _app()
        assert (await _put(app, {"token": ""})).status_code == 422
        assert (await _put(app, {"token": "t", "base_url": "ftp://x"})).status_code == 422
        assert (await _put(app, {"token": "t"}, provider="no-such-forge")).status_code == 400
        pool.forge.connect_with_token.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("base_url", "configured"), [("https://git.example.test", True), ("", False)])
async def test_a_token_row_reads_back_as_configured_by_its_instance_alone(
    monkeypatch: pytest.MonkeyPatch, base_url: str, configured: bool,  # noqa: FBT001
) -> None:
    """A pasted-token row has no application by design: it is complete when it names its
    instance, and the read says which way the user connects."""
    from ai_council_proto.ai_council.state.v1 import ForgeCredentialEntry, GetForgeCredentialResponse

    stub_permissions(monkeypatch, allow=[("settings", "forge_providers")])
    app, pool = _app()
    pool.state = AsyncMock()
    pool.state.get_forge_credential = AsyncMock(return_value=GetForgeCredentialResponse(
        found=True, entry=ForgeCredentialEntry(
            provider="gitlab", auth_method="personal_token", base_url=base_url,
        ),
    ))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.get("/api/v1/auth/forge/gitlab/credentials")).json()
    assert (body["configured"], body["auth_method"], body["has_secret"]) == (
        configured, "personal_token", False,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("provider", "base_url"), [
    ("gitlab", "https://git.example.test"),
    ("bitbucket", "https://bb.example.test"),
    ("bitbucket", ""),
    ("github", ""),
])
async def test_the_scopes_shown_are_forge_service_s_answer_for_this_instance(
    monkeypatch: pytest.MonkeyPatch, provider: str, base_url: str,
) -> None:
    """The settings card tells a person what to grant, and only the forge's own OAuth dialect
    knows what its redirect asks for (ADR-213, ADR-230): the gateway forwards the instance as
    the person saved it and shows the answer verbatim — it keeps no copy of any forge's scopes.
    """
    from ai_council_proto.ai_council.state.v1 import ForgeCredentialEntry, GetForgeCredentialResponse

    stub_permissions(monkeypatch, allow=[("settings", "forge_providers")])
    app, pool = _app()
    pool.forge.get_requested_scopes = AsyncMock(
        return_value=GetRequestedScopesResponse(scopes=f"what {provider} asks at {base_url or 'its default'}"),
    )
    pool.state = AsyncMock()
    pool.state.get_forge_credential = AsyncMock(return_value=GetForgeCredentialResponse(
        found=True, entry=ForgeCredentialEntry(provider=provider, base_url=base_url),
    ))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        body = (await client.get(f"/api/v1/auth/forge/{provider}/credentials")).json()

    assert body["scopes"] == f"what {provider} asks at {base_url or 'its default'}"
    assert pool.forge.get_requested_scopes.await_args is not None
    asked = pool.forge.get_requested_scopes.await_args.args[0]
    assert (asked.provider, asked.instance_url) == (provider, base_url)


@pytest.mark.asyncio
async def test_a_forge_this_build_does_not_carry_is_refused_with_forge_service_s_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_proto.ai_council.state.v1 import ForgeCredentialEntry, GetForgeCredentialResponse

    stub_permissions(monkeypatch, allow=[("settings", "forge_providers")])
    app, pool = _app()
    sentence = "Bitbucket is not part of this build of AI Council: it connects GitHub, GitLab"
    pool.forge.get_requested_scopes = AsyncMock(
        side_effect=grpclib.GRPCError(grpclib.Status.FAILED_PRECONDITION, sentence),
    )
    pool.state = AsyncMock()
    pool.state.get_forge_credential = AsyncMock(return_value=GetForgeCredentialResponse(
        found=True, entry=ForgeCredentialEntry(provider="bitbucket"),
    ))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/auth/forge/bitbucket/credentials")

    assert resp.status_code == 412
    assert resp.json()["detail"] == sentence
