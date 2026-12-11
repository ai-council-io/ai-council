"""Tests for AuthMiddleware JWT type handling (T3.1, ADR-025).

Covers the ``type`` + ``vm_id`` discriminator added so route handlers and
future agent-only endpoints can branch on the caller flavour. Earlier
middleware behaviour (expired token rejection, 401 on missing header) is
not under test here — T3.1 deliberately keeps scope to the new fields.

The ``TestApiTokenErrorMapping`` class additionally guards the
post-mortem rule from ADR-032 follow-up: state-service unreachable
must surface as 503 (keep the session), not 401 (logout). Only a real
credentials rejection — ``GRPCError(UNAUTHENTICATED)`` or
``valid=False`` — should produce 401.
"""
from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm,
    GetDeveloperVmResponse,
    VmAgentTokenState,
)
from api_gateway.grpc_clients import UpstreamUnavailableError
from api_gateway.middleware.auth import AuthMiddleware
from fastapi import FastAPI, Request
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

JWT_SECRET = "test-secret-key-for-unit-tests-32bytes!"
JWT_ALG = "HS256"


def _mint(payload: dict) -> str:
    """Sign ``payload``; a vm_agent token gets a ledger ``jti`` unless the test names one
    (``"jti": None`` mints a token without it)."""
    if payload.get("type") == "vm_agent":
        payload = {"jti": "jti-1", **payload}
        if payload["jti"] is None:
            del payload["jti"]
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALG)


def _live_vm(
    *, revoked_at: int = 0, enrollment_status: str = "active", company_id: str = "",
    token_state: VmAgentTokenState = VmAgentTokenState.LIVE,
) -> GetDeveloperVmResponse:
    """The state-service answer itself, not a stand-in that would answer any field asked of it."""
    return GetDeveloperVmResponse(
        vm=DeveloperVm(
            id="vm-42", revoked_at=revoked_at, enrollment_status=enrollment_status,
            company_id=company_id,
        ),
        token_state=token_state,
    )


def _app_with_middleware(*, vm_get: object = None) -> FastAPI:
    """Wire AuthMiddleware onto a tiny echo app that exposes request.state.

    ``vm_get`` overrides ``grpc_pool.state.get_developer_vm`` (the phase 4.1
    ``vm_agent`` revocation check); defaults to a live, non-revoked VM so the
    session-JWT tests (which never reach it) and the happy-path vm_agent test
    pass unchanged.
    """
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/echo")
    async def echo(request: Request) -> dict:
        s = request.state
        return {
            "user_id": s.user_id,
            "jwt_type": s.jwt_type,
            "vm_id": s.vm_id,
            "role": s.user_role,
            "company_id": getattr(s, "company_id", ""),
        }

    pool = MagicMock()
    pool.state.get_developer_vm = vm_get or AsyncMock(return_value=_live_vm())
    app.state.grpc_pool = pool
    return app


@pytest.fixture
def settings_patch():
    """Point AuthMiddleware at our test secret without touching live config."""
    with patch("api_gateway.middleware.auth.settings") as mock:
        mock.jwt_secret = JWT_SECRET
        mock.jwt_algorithm = JWT_ALG
        yield mock


async def _get(app: FastAPI, token: str) -> tuple[int, dict]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        resp = await c.get("/echo", headers={"Authorization": f"Bearer {token}"})
    try:
        body = resp.json()
    except ValueError:
        body = {"raw": resp.text}
    return resp.status_code, body


@pytest.mark.asyncio
class TestSessionTokens:
    async def test_explicit_session_type_stamped(self, settings_patch) -> None:  # noqa: ARG002
        token = _mint({
            "sub": "user-1", "email": "u@e.com", "type": "session",
            "exp": time.time() + 600,
        })
        status, body = await _get(_app_with_middleware(), token)
        assert status == 200
        assert body["user_id"] == "user-1"
        assert body["jwt_type"] == "session"
        assert body["vm_id"] == ""

    async def test_bridge_minted_token_is_accepted(self, settings_patch) -> None:  # noqa: ARG002
        """Contract: a token minted by ``mint_session_token`` (what the
        claude-bridge uses for durable persistence) is accepted by AuthMiddleware
        when the secret matches. Binds the two codepaths (minter ↔ gateway
        validator) so a future divergence fails HERE, not silently in prod — and
        underpins the bridge's fail-closed readiness self-check."""
        from ai_council_shared.auth import mint_session_token
        token = mint_session_token("user-bridge", JWT_SECRET, email="b@e.com")
        status, body = await _get(_app_with_middleware(), token)
        assert status == 200
        assert body["user_id"] == "user-bridge"
        assert body["jwt_type"] == "session"

    async def test_missing_type_defaults_to_session(self, settings_patch) -> None:  # noqa: ARG002
        """Tokens minted before T3.1 must keep validating as session."""
        token = _mint({
            "sub": "user-old", "email": "u@e.com", "exp": time.time() + 600,
        })
        status, body = await _get(_app_with_middleware(), token)
        assert status == 200
        assert body["jwt_type"] == "session"

    async def test_valid_jwt_returns_503_while_pool_unwired(
        self, settings_patch,  # noqa: ARG002
    ) -> None:
        """Readiness gate: a VALID session JWT must get a retryable 503 — not a
        401 bounce-to-login — while the app is still wiring its gRPC pool (the
        api-gateway startup / restart window). Without the gate the request
        would 401 on a not-yet-loaded secret or 500 on a None pool downstream,
        both of which the UI reads as 'logged out'."""
        token = _mint({
            "sub": "user-1", "email": "u@e.com", "type": "session",
            "exp": time.time() + 600,
        })
        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/echo")
        async def echo() -> dict:
            return {"reached": True}

        # Deliberately no app.state.grpc_pool — the startup window.
        status, body = await _get(app, token)
        assert status == 503
        assert "warming up" in body["detail"]


@pytest.mark.asyncio
class TestVmAgentTokens:
    async def test_vm_agent_with_vm_id_stamped(self, settings_patch) -> None:  # noqa: ARG002
        token = _mint({
            "sub": "svc-account", "type": "vm_agent", "vm_id": "vm-42",
            "exp": time.time() + 600,
        })
        status, body = await _get(_app_with_middleware(), token)
        assert status == 200
        assert body["jwt_type"] == "vm_agent"
        assert body["vm_id"] == "vm-42"
        # user_id still flows through — it's the VM's service-account uuid.
        assert body["user_id"] == "svc-account"

    async def test_vm_agent_company_from_vm_ledger(self, settings_patch) -> None:  # noqa: ARG002
        """ADR-041 phase 7.2: a vm_agent token's company comes from the VM ledger
        (the JWT carries no company_id claim), so the agent is tenant-scoped."""
        token = _mint({
            "sub": "svc", "type": "vm_agent", "vm_id": "vm-42",
            # A forged company_id claim must be IGNORED — the ledger is the source.
            "company_id": "co-forged", "exp": time.time() + 600,
        })
        app = _app_with_middleware(
            vm_get=AsyncMock(return_value=_live_vm(company_id="co-real")),
        )
        status, body = await _get(app, token)
        assert status == 200
        assert body["company_id"] == "co-real"

    async def test_session_company_from_claim_not_vm(self, settings_patch) -> None:  # noqa: ARG002
        """A session token keeps using its own company_id claim (no VM lookup)."""
        token = _mint({
            "sub": "user-1", "type": "session", "company_id": "co-session",
            "exp": time.time() + 600,
        })
        app = _app_with_middleware()
        status, body = await _get(app, token)
        assert status == 200
        assert body["company_id"] == "co-session"
        app.state.grpc_pool.state.get_developer_vm.assert_not_awaited()

    async def test_vm_agent_without_vm_id_rejected(self, settings_patch) -> None:  # noqa: ARG002
        token = _mint({
            "sub": "svc-account", "type": "vm_agent",
            "exp": time.time() + 600,
        })
        status, body = await _get(_app_with_middleware(), token)
        assert status == 401
        assert "vm_id" in body["detail"]

    async def test_unknown_type_rejected(self, settings_patch) -> None:  # noqa: ARG002
        token = _mint({
            "sub": "user-1", "type": "service_account",
            "exp": time.time() + 600,
        })
        status, body = await _get(_app_with_middleware(), token)
        assert status == 401
        assert "Unknown token type" in body["detail"]

    async def test_vm_agent_revoked_vm_rejected(self, settings_patch) -> None:  # noqa: ARG002
        # phase 4.1: a revoked VM's agent token is rejected immediately, not honoured
        # until exp.
        token = _mint({
            "sub": "svc", "type": "vm_agent", "vm_id": "vm-42",
            "exp": time.time() + 600,
        })
        vm_get = AsyncMock(
            return_value=_live_vm(revoked_at=123, enrollment_status="revoked"),
        )
        status, body = await _get(_app_with_middleware(vm_get=vm_get), token)
        assert status == 401
        assert "revoked" in body["detail"].lower()

    @pytest.mark.parametrize("ledger", [VmAgentTokenState.REVOKED, VmAgentTokenState.UNKNOWN])
    async def test_a_token_the_ledger_no_longer_holds_is_rejected(
        self, settings_patch, ledger: VmAgentTokenState,  # noqa: ARG002
    ) -> None:
        """RN-5.2: the VM lives, but its token was replaced — the old one is refused."""
        token = _mint({
            "sub": "svc", "type": "vm_agent", "vm_id": "vm-42", "jti": "jti-old",
            "exp": time.time() + 600,
        })
        vm_get = AsyncMock(return_value=_live_vm(token_state=ledger))
        status, body = await _get(_app_with_middleware(vm_get=vm_get), token)
        assert status == 401
        assert "no longer valid" in body["detail"]
        assert vm_get.await_args is not None
        assert vm_get.await_args.args[0].token_jti == "jti-old"

    async def test_an_agent_token_without_a_ledger_id_is_rejected(
        self, settings_patch,  # noqa: ARG002
    ) -> None:
        token = _mint({
            "sub": "svc", "type": "vm_agent", "vm_id": "vm-42", "jti": None,
            "exp": time.time() + 600,
        })
        vm_get = AsyncMock(return_value=_live_vm(token_state=VmAgentTokenState.UNSPECIFIED))
        status, _body = await _get(_app_with_middleware(vm_get=vm_get), token)
        assert status == 401

    async def test_vm_agent_missing_vm_rejected(self, settings_patch) -> None:  # noqa: ARG002
        token = _mint({
            "sub": "svc", "type": "vm_agent", "vm_id": "gone",
            "exp": time.time() + 600,
        })
        vm_get = AsyncMock(
            side_effect=GRPCError(GRPCStatus.NOT_FOUND, "no such vm"),
        )
        status, _body = await _get(_app_with_middleware(vm_get=vm_get), token)
        assert status == 401

    async def test_vm_agent_state_unavailable_returns_503(
        self, settings_patch,  # noqa: ARG002
    ) -> None:
        # A revocation check that can't reach state-service must not look like a
        # bad token — 503 keeps the agent retrying instead of hard-failing.
        token = _mint({
            "sub": "svc", "type": "vm_agent", "vm_id": "vm-42",
            "exp": time.time() + 600,
        })
        vm_get = AsyncMock(side_effect=UpstreamUnavailableError("state", "get_developer_vm"))
        status, _body = await _get(_app_with_middleware(vm_get=vm_get), token)
        assert status == 503  # noqa: PLR2004

    async def test_session_jwt_never_calls_state(self, settings_patch) -> None:  # noqa: ARG002
        # Session JWTs stay stateless — the revocation lookup is vm_agent-only.
        token = _mint({"sub": "u-1", "exp": time.time() + 600})
        app = _app_with_middleware()
        status, _body = await _get(app, token)
        assert status == 200
        app.state.grpc_pool.state.get_developer_vm.assert_not_awaited()


@pytest.mark.asyncio
class TestPublicPaths:
    """OAuth callbacks MUST be reachable without an Authorization header.

    The provider (GitLab/GitHub) sends a 302 to the user's browser with
    ``state`` + ``code`` query params; that browser navigation carries no
    Authorization header. forge-service binds the response to a user via
    the oauth_state row created at /start time.
    """

    @pytest.mark.parametrize(
        "path",
        [
            "/api/v1/auth/forge/gitlab/callback",
            "/api/v1/auth/forge/github/callback",
        ],
    )
    async def test_callback_paths_skip_auth(self, path: str) -> None:
        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get(path)
        async def callback() -> dict:
            return {"reached": True}

        app.state.grpc_pool = MagicMock()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(path)
        # Without the path being public, AuthMiddleware would 401 with
        # "Missing Authorization header"; instead we land on the route.
        assert resp.status_code == 200
        assert resp.json() == {"reached": True}

    async def test_start_path_still_requires_auth(self) -> None:
        # /start is NOT public — it MUST carry a JWT to bind the
        # oauth_state row to a user. Regression guard: if someone moves
        # /start into PUBLIC_PATHS by mistake, the user_id binding silently
        # breaks. This test fails loudly on that.
        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/api/v1/auth/forge/gitlab/start")
        async def start() -> dict:
            return {"reached": True}

        app.state.grpc_pool = MagicMock()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/v1/auth/forge/gitlab/start")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# API token (aic_*) → state-service.validate_api_key — error mapping.
# Regression guard for the ADR-032 follow-up: state-service unreachable
# must NOT surface as 401, otherwise UI clients log the user out on a
# transient backend blip.
# ---------------------------------------------------------------------------


def _app_with_validate_behavior(behavior) -> FastAPI:  # noqa: ANN001 — async callable
    """App where ``grpc_pool.state.validate_api_key`` follows ``behavior``.

    ``behavior`` is an async callable: it either returns a value with
    ``valid: bool`` / ``user`` / ``error_detail`` attributes, or raises.
    """
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    @app.get("/echo")
    async def echo(request: Request) -> dict:
        return {"user_id": request.state.user_id}

    pool = MagicMock()
    pool.state.validate_api_key = behavior
    app.state.grpc_pool = pool
    return app


def _make_valid_response(user_id: str = "u-1") -> MagicMock:
    """Build a ValidateApiKeyResponse-shaped mock that authenticates."""
    resp = MagicMock()
    resp.valid = True
    resp.user.id = user_id
    resp.user.email = "u@example.com"
    resp.user.role = "user"
    resp.user.settings_json = "{}"
    resp.error_detail = ""
    return resp


@pytest.mark.asyncio
class TestApiTokenErrorMapping:
    async def test_valid_token_returns_200(self) -> None:
        async def behavior(_req):  # noqa: ANN001, ANN202
            return _make_valid_response()

        app = _app_with_validate_behavior(behavior)
        status, body = await _get(app, "aic_good_token")
        assert status == 200
        assert body == {"user_id": "u-1"}

    async def test_aic_token_stamps_company_id(self) -> None:
        # ADR-041 phase 4.3: the validated key's company is stamped onto request
        # state so an aic_ token carries tenant context like a session.
        async def behavior(_req):  # noqa: ANN001, ANN202
            resp = _make_valid_response()
            resp.company_id = "co-7"
            return resp

        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/echo")
        async def echo(request: Request) -> dict:
            return {"company_id": request.state.company_id}

        pool = MagicMock()
        pool.state.validate_api_key = behavior
        app.state.grpc_pool = pool
        status, body = await _get(app, "aic_token")
        assert status == 200
        assert body["company_id"] == "co-7"

    async def test_invalid_token_returns_401(self) -> None:
        async def behavior(_req):  # noqa: ANN001, ANN202
            resp = MagicMock()
            resp.valid = False
            resp.error_detail = "API token revoked"
            return resp

        app = _app_with_validate_behavior(behavior)
        status, body = await _get(app, "aic_bad_token")
        assert status == 401
        assert body["detail"] == "API token revoked"

    async def test_circuit_breaker_open_returns_503(self) -> None:
        # The post-mortem scenario: state-service breaker is OPEN. The
        # proxy translates that into RuntimeError("Circuit breaker
        # open for service state"). Middleware must NOT log the user
        # out — UI keeps the session, retries shortly.
        async def behavior(_req):  # noqa: ANN001, ANN202
            raise UpstreamUnavailableError("state", "validate_api_key")

        app = _app_with_validate_behavior(behavior)
        status, body = await _get(app, "aic_token")
        assert status == 503
        assert "Auth backend temporarily unavailable" in body["detail"]

    async def test_an_unreachable_state_service_defers_instead_of_logging_a_surprise(self) -> None:
        async def behavior(_req):  # noqa: ANN001, ANN202
            raise UpstreamUnavailableError("state", "validate_api_key", cause=ConnectionRefusedError())

        app = _app_with_validate_behavior(behavior)
        status, body = await _get(app, "aic_token")
        assert status == 503
        assert "Auth backend temporarily unavailable" in body["detail"]

    async def test_grpc_unauthenticated_returns_401(self) -> None:
        # If state-service ever rejects the gateway's gRPC call as
        # unauthenticated (gateway-side credentials problem), surface
        # as 401 — that IS a credentials issue, just not the user's.
        async def behavior(_req):  # noqa: ANN001, ANN202
            raise GRPCError(GRPCStatus.UNAUTHENTICATED, "service creds rejected")

        app = _app_with_validate_behavior(behavior)
        status, body = await _get(app, "aic_token")
        assert status == 401
        assert body["detail"] == "service creds rejected"

    async def test_grpc_unavailable_returns_503(self) -> None:
        # Upstream-fault GRPCError that survived the retry ladder
        # (3 attempts, 0.05s→0.5s exp). state-service is genuinely
        # down — 503 keeps the session.
        async def behavior(_req):  # noqa: ANN001, ANN202
            raise GRPCError(GRPCStatus.UNAVAILABLE, "no upstream")

        app = _app_with_validate_behavior(behavior)
        status, body = await _get(app, "aic_token")
        assert status == 503
        assert "Auth backend unreachable" in body["detail"]

    async def test_unexpected_exception_returns_503(self) -> None:
        # Fail-safe: any other exception class gets 503, not 401.
        # Mislabelling a backend bug as an auth failure would mask the
        # real problem and bounce active users to /login.
        async def behavior(_req):  # noqa: ANN001, ANN202
            raise OSError("something exploded")

        app = _app_with_validate_behavior(behavior)
        status, body = await _get(app, "aic_token")
        assert status == 503
        assert "Auth backend unreachable" in body["detail"]

    async def test_missing_grpc_pool_returns_503(self) -> None:
        # If the pool is not wired (startup race / misconfig), it is
        # an infrastructure problem, not an auth problem.
        app = FastAPI()
        app.add_middleware(AuthMiddleware)

        @app.get("/echo")
        async def echo() -> dict:
            return {"reached": True}

        # Deliberately no app.state.grpc_pool
        status, body = await _get(app, "aic_token")
        assert status == 503
        # The readiness gate in dispatch() now catches a missing pool for EVERY
        # token flavour before routing, so the message is the generic warm-up one.
        assert "warming up" in body["detail"]

    async def test_503_carries_retry_after_header(self) -> None:
        async def behavior(_req):  # noqa: ANN001, ANN202
            raise UpstreamUnavailableError("state", "validate_api_key")

        app = _app_with_validate_behavior(behavior)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/echo",
                headers={"Authorization": "Bearer aic_token"},
            )
        assert resp.status_code == 503
        assert resp.headers.get("Retry-After") == "5"
