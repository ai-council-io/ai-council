"""Tests for developer-VM REST endpoints (T3.3.b, ADR-025)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import jwt
import pytest
from api_gateway.routes.auth import _create_vm_agent_token
from api_gateway.routes.vms import router
from claude_bridge.auth import validate_jwt
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient, Response

from tests.unit.api_gateway.authz_stubs import stub_permissions

JWT_SECRET = "test-secret-key-for-unit-tests-32bytes!"
JWT_ALG = "HS256"


@dataclass
class _ProtoVM:
    id: str = ""
    user_id: str = ""
    name: str = ""
    enrollment_status: str = "pending"
    first_connected_at: int = 0
    last_seen_at: int = 0
    revoked_at: int = 0
    metadata_json: str = "{}"
    created_at: int = 0
    # T10.4.c.0: operator-managed network address.  Empty = NULL on
    # the wire side.  Field added 2026-05-25 — tests defaulting to
    # "" keep parity with existing T3.3.b list/create paths.
    vm_host: str = ""
    # T-VMU — toolkit version tracking.  Proto timestamp field is
    # ``updated_at``; the API surfaces it as ``toolkit_updated_at``.
    installed_bundle_id: str = ""
    agent_version: str = ""
    update_status: str = ""
    update_error: str = ""
    updated_at: int = 0
    requested_bundle_id: str = ""
    # Host resources, latest reading (2026-08-10).  Defaults mirror a VM that
    # has never reported one: ``resources_at=0`` is what tells the UI every
    # other value here is unknown rather than a measured zero.
    cpu_pct: float = 0.0
    mem_used_bytes: int = 0
    mem_total_bytes: int = 0
    disk_used_bytes: int = 0
    disk_total_bytes: int = 0
    resources_at: int = 0
    # ADR-041 phase 7.2: a VM belongs to a company. "" reads as "not stamped", which the
    # gateway treats as the caller's own — the cross-company tests set it.
    company_id: str = ""
    # RN-5.2: where the agent runs. state-service always fills it ("vm" for old rows).
    placement: str = "vm"
    # RN-D21: the companies whose members may run tasks on the machine.
    shared_company_ids: list[str] = field(default_factory=list)


@dataclass
class _SetCompaniesResp:
    vm: _ProtoVM = field(default_factory=_ProtoVM)


@dataclass
class _UpdateToolkitResp:
    workflow_id: str = "toolkit-update-vm-1"


@dataclass
class _SetHostResp:
    vm: _ProtoVM = field(default_factory=_ProtoVM)


@dataclass
class _GetVMResp:
    # ADR-041 phase 3.4.c: ``_require_vm_owner`` fetches the VM to verify ownership.
    # Default to a VM owned by the fixture user ("user-1") so the per-VM mutation
    # tests pass the owner check; the owner-mismatch test overrides ``user_id``.
    vm: _ProtoVM = field(
        default_factory=lambda: _ProtoVM(id="vm-1", user_id="user-1"),
    )


@dataclass
class _CreateResp:
    vm: _ProtoVM = field(default_factory=_ProtoVM)
    token_jti: str = ""
    expires_at: int = 0
    scopes: list[str] = field(default_factory=list)


@dataclass
class _IssueResp:
    vm: _ProtoVM = field(default_factory=lambda: _ProtoVM(id="vm-1", user_id="user-1"))
    token_jti: str = "jti-new"
    expires_at: int = 0
    scopes: list[str] = field(default_factory=lambda: ["dev_server", "exec"])
    tokens_retired: int = 1


@dataclass
class _ListResp:
    vms: list[_ProtoVM] = field(default_factory=list)


@dataclass
class _RevokeResp:
    tokens_revoked: int = 0


@dataclass
class _DeleteResp:
    tokens_deleted: int = 0


def _make_app(  # noqa: PLR0913 — keyword-only stub-injection helper
    *,
    create_return: _CreateResp | None = None,
    list_return: _ListResp | None = None,
    revoke_return: _RevokeResp | None = None,
    delete_return: _DeleteResp | None = None,
    set_host_return: _SetHostResp | None = None,
    create_exc: BaseException | None = None,
    list_exc: BaseException | None = None,
    revoke_exc: BaseException | None = None,
    delete_exc: BaseException | None = None,
    set_host_exc: BaseException | None = None,
    update_return: _UpdateToolkitResp | None = None,
    update_exc: BaseException | None = None,
    get_vm_return: _GetVMResp | None = None,
    get_vm_exc: BaseException | None = None,
    issue_return: _IssueResp | None = None,
    issue_exc: BaseException | None = None,
    user_id: str | None = "user-1",
    user_role: str = "user",
    company_id: str = "co-1",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    mock_state = AsyncMock()
    mock_state.create_developer_vm = AsyncMock(
        return_value=create_return or _CreateResp(),
        side_effect=create_exc,
    )
    mock_state.list_developer_v_ms = AsyncMock(
        return_value=list_return or _ListResp(),
        side_effect=list_exc,
    )
    mock_state.revoke_developer_vm = AsyncMock(
        return_value=revoke_return or _RevokeResp(),
        side_effect=revoke_exc,
    )
    mock_state.delete_developer_vm = AsyncMock(
        return_value=delete_return or _DeleteResp(),
        side_effect=delete_exc,
    )
    mock_state.set_developer_vm_host = AsyncMock(
        return_value=set_host_return or _SetHostResp(),
        side_effect=set_host_exc,
    )
    mock_state.get_developer_vm = AsyncMock(
        return_value=get_vm_return or _GetVMResp(),
        side_effect=get_vm_exc,
    )
    mock_state.issue_developer_vm_token = AsyncMock(
        return_value=issue_return or _IssueResp(),
        side_effect=issue_exc,
    )
    mock_orchestrator = AsyncMock()
    mock_orchestrator.update_toolkit = AsyncMock(
        return_value=update_return or _UpdateToolkitResp(),
        side_effect=update_exc,
    )
    pool.state = mock_state
    pool.orchestrator = mock_orchestrator
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            request.state.user_role = user_role
            request.state.company_id = company_id
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.fixture(autouse=True)
def _stub_manifest():  # type: ignore[no-untyped-def]
    """T-VMU — keep tests off the network: stub the manifest fetch to
    'unreachable' (('', '')) and reset the module cache.  Tests asserting
    the latest-version surface re-patch with a concrete value."""
    import api_gateway.routes.vms as vms_mod

    vms_mod._manifest_cache.update(bundle_id="", display_version="", fetched_at=0.0)
    with patch.object(
        vms_mod, "_get_latest_bundle", new=AsyncMock(return_value=("", "")),
    ):
        yield


@pytest.fixture(autouse=True)
def _allow_vms_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-041 phase 3.4.c: the VM routes are gated on ``settings:vms``. Default every
    test to ALLOW so the proxy-behaviour tests keep exercising the VM logic; the
    gate/owner tests below re-patch."""

    # Grant ONLY what these routes are gated on. A blanket allow would
    # silently pass any gate added here later (see authz_stubs).
    stub_permissions(monkeypatch, allow=[("settings", "vms")])


# --------------------------------------------------------------------------- #
# mint helper                                                                 #
# --------------------------------------------------------------------------- #


class TestCreateVMAgentToken:
    def test_produces_token_that_validates_via_bridge(self) -> None:
        """The minted token must parse through the shared validator (T3.1)."""
        with patch("api_gateway.routes.auth.settings") as s:
            s.jwt_secret = JWT_SECRET
            s.jwt_algorithm = JWT_ALG
            s.jwt_expiration_minutes = 10  # unused here but some helpers read it
            token = _create_vm_agent_token(
                user_id="user-1",
                vm_id="vm-42",
                jti="jti-abc",
                scopes=["exec", "dev_server"],
                expires_at=datetime.now(UTC) + timedelta(days=7),
            )

        info = validate_jwt(token, JWT_SECRET)
        assert info.user_id == "user-1"
        assert info.jwt_type == "vm_agent"
        assert info.vm_id == "vm-42"

    def test_payload_carries_jti_and_scopes(self) -> None:
        with patch("api_gateway.routes.auth.settings") as s:
            s.jwt_secret = JWT_SECRET
            s.jwt_algorithm = JWT_ALG
            s.jwt_expiration_minutes = 10
            token = _create_vm_agent_token(
                user_id="user-1",
                vm_id="vm-42",
                jti="jti-xyz",
                scopes=["exec"],
                expires_at=datetime.now(UTC) + timedelta(days=7),
            )
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALG])
        assert payload["jti"] == "jti-xyz"
        assert payload["scopes"] == ["exec"]
        assert payload["type"] == "vm_agent"
        # ``iat`` is present and close to now.
        assert abs(payload["iat"] - int(time.time())) < 5


# --------------------------------------------------------------------------- #
# GET /api/v1/vms                                                             #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestListVMs:
    async def test_empty_list(self) -> None:
        app, pool = _make_app(list_return=_ListResp(vms=[]), user_role="admin")
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.status_code == 200
        assert resp.json() == {"vms": []}
        pool.state.list_developer_v_ms.assert_awaited_once()

    async def test_surfaces_vm_fields_including_metadata(self) -> None:
        app, _pool = _make_app(
            list_return=_ListResp(
                vms=[
                    _ProtoVM(
                        id="vm-1",
                        user_id="user-1",
                        name="laptop",
                        enrollment_status="online",
                        last_seen_at=123,
                        metadata_json='{"os":"ubuntu"}',
                        created_at=100,
                    ),
                ],
            ),
            user_role="admin",
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        row = resp.json()["vms"][0]
        assert row["id"] == "vm-1"
        assert row["enrollment_status"] == "online"
        assert row["metadata"] == {"os": "ubuntu"}
        assert row["last_seen_at"] == 123

    async def test_malformed_metadata_renders_empty_dict(self) -> None:
        app, _pool = _make_app(
            list_return=_ListResp(
                vms=[_ProtoVM(id="vm-x", name="n", metadata_json="not json{")],
            ),
            user_role="admin",
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.json()["vms"][0]["metadata"] == {}

    async def test_non_admin_sees_own_and_granted_only(self) -> None:
        # ADR-041 phase 8.1: a non-admin sees VMs they own + VMs their roles hold a
        # ``vm:<id>:view`` grant for; others in the company are filtered out.
        from ai_council_shared.authz_resolution import Grant
        from api_gateway.authz_cache import EffectivePermissions, permission_cache

        app, _pool = _make_app(
            list_return=_ListResp(
                vms=[
                    _ProtoVM(id="vm-own", user_id="user-1", name="mine"),
                    _ProtoVM(id="vm-granted", user_id="other", name="shared"),
                    _ProtoVM(id="vm-other", user_id="other", name="hidden"),
                ],
            ),
        )

        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(
                is_company_manager=False,
                grants=(Grant("vm", "vm-granted", "", "view", 1),),
            )

        with patch.object(permission_cache, "get_effective", _eff):
            async with await _client(app) as c:
                resp = await c.get("/api/v1/vms")
        ids = {v["id"] for v in resp.json()["vms"]}
        assert ids == {"vm-own", "vm-granted"}

    async def test_vms_view_shows_every_vm_of_the_company_and_says_which_one_is_yours(
        self,
    ) -> None:
        """ADR-120: `settings:vms:view` opens the company's whole fleet for reading — a
        manager's view — and nothing more. Each row says whether the caller may manage it, so
        the page does not offer buttons the server would answer with 404."""
        from ai_council_shared.authz_resolution import Grant
        from api_gateway.authz_cache import EffectivePermissions, permission_cache

        app, _pool = _make_app(
            list_return=_ListResp(
                vms=[
                    _ProtoVM(id="vm-own", user_id="user-1", name="mine"),
                    _ProtoVM(id="vm-shared", user_id="other", name="shared with me"),
                    _ProtoVM(id="vm-other", user_id="other", name="someone else's"),
                ],
            ),
        )

        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(
                is_company_manager=False,
                grants=(
                    Grant("settings", "", "vms", "view", 1),
                    Grant("vm", "vm-shared", "", "edit", 1),
                ),
            )

        with patch.object(permission_cache, "get_effective", _eff):
            async with await _client(app) as c:
                resp = await c.get("/api/v1/vms")
        rows = {v["id"]: v["may_manage"] for v in resp.json()["vms"]}
        assert rows == {"vm-own": True, "vm-shared": True, "vm-other": False}

    async def test_without_vms_view_every_listed_vm_is_manageable_or_only_readable(
        self,
    ) -> None:
        """Control: without the area grant the list is what it was — own and granted — and a
        `vm:<id>:view` grant lists a VM the caller still may not manage."""
        from ai_council_shared.authz_resolution import Grant
        from api_gateway.authz_cache import EffectivePermissions, permission_cache

        app, _pool = _make_app(
            list_return=_ListResp(
                vms=[
                    _ProtoVM(id="vm-own", user_id="user-1", name="mine"),
                    _ProtoVM(id="vm-seen", user_id="other", name="read only"),
                    _ProtoVM(id="vm-other", user_id="other", name="hidden"),
                ],
            ),
        )

        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(
                is_company_manager=False, grants=(Grant("vm", "vm-seen", "", "view", 1),),
            )

        with patch.object(permission_cache, "get_effective", _eff):
            async with await _client(app) as c:
                resp = await c.get("/api/v1/vms")
        rows = {v["id"]: v["may_manage"] for v in resp.json()["vms"]}
        assert rows == {"vm-own": True, "vm-seen": False}

    async def test_a_frozen_member_lists_nothing_not_even_their_own(self) -> None:
        """A suspended member (or a suspended company) is frozen for every permission check;
        the list read the effective set directly and never looked, so their own VMs — and any
        granted one — stayed listed."""
        from api_gateway.authz_cache import EffectivePermissions, permission_cache

        app, _pool = _make_app(
            list_return=_ListResp(vms=[_ProtoVM(id="vm-own", user_id="user-1", name="mine")]),
        )

        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(is_company_manager=True, grants=(), access_enabled=False)

        with patch.object(permission_cache, "get_effective", _eff):
            async with await _client(app) as c:
                resp = await c.get("/api/v1/vms")
        assert resp.json() == {"vms": []}

    async def test_non_admin_no_company_fail_closed(self) -> None:
        app, pool = _make_app(
            list_return=_ListResp(vms=[_ProtoVM(id="vm-1", name="x")]),
            company_id="",
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.status_code == 200  # noqa: PLR2004
        assert resp.json()["vms"] == []
        pool.state.list_developer_v_ms.assert_not_awaited()

    async def test_unauthenticated_request_rejected(self) -> None:
        app, _pool = _make_app(user_id=None)
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.status_code == 401

    async def test_grpc_unavailable_returns_503(self) -> None:
        # ADR-023: breaker bookkeeping moved into the stub proxy, so
        # routes no longer call ``pool.record_failure``. Tenacity may
        # also retry the UNAVAILABLE error a few times before giving
        # up — neither matters from the route's POV: the assertion is
        # that the route surfaces a 503 to the caller.
        app, _pool = _make_app(
            list_exc=grpclib.GRPCError(grpclib.const.Status.UNAVAILABLE, "down"),
            user_role="admin",
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.status_code == 503


# --------------------------------------------------------------------------- #
# POST /api/v1/vms                                                            #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestCreateVM:
    async def test_happy_path_returns_token_and_install_command(self) -> None:
        future_epoch = int((datetime.now(UTC) + timedelta(days=30)).timestamp())
        app, pool = _make_app(
            create_return=_CreateResp(
                vm=_ProtoVM(
                    id="vm-1",
                    user_id="user-1",
                    name="laptop",
                    enrollment_status="pending",
                    created_at=1000,
                ),
                token_jti="jti-1",
                expires_at=future_epoch,
                scopes=["dev_server", "exec"],
            ),
        )
        with patch("api_gateway.routes.auth.settings") as s:
            s.jwt_secret = JWT_SECRET
            s.jwt_algorithm = JWT_ALG
            s.jwt_expiration_minutes = 10
            async with await _client(app) as c:
                resp = await c.post(
                    "/api/v1/vms",
                    json={
                        "name": "laptop",
                        "scopes": ["exec", "dev_server"],
                        "expires_days": 30,
                    },
                )

        assert resp.status_code == 201
        body = resp.json()
        assert body["vm"]["id"] == "vm-1"
        assert body["vm"]["enrollment_status"] == "pending"
        assert body["expires_at"] == future_epoch
        assert body["token"]  # non-empty
        # T-WD: install snippet is wrapped in `sudo bash -c "..."`
        # (script asserts root) and carries the token, host, and
        # COUNCIL_SCHEME so dev installs on http don't quietly default
        # to https.
        assert body["install_command"].startswith('sudo bash -c "')
        assert "AI_COUNCIL_API_TOKEN=" in body["install_command"]
        assert "COUNCIL_HOST=" in body["install_command"]
        assert "COUNCIL_SCHEME=" in body["install_command"]
        assert body["token"] in body["install_command"]
        # The inner `$` MUST be escaped so the operator's paste shell
        # defers the curl command-substitution to the privileged inner
        # shell (the one carrying COUNCIL_HOST).  An un-escaped `$` runs
        # curl in the outer shell with none of the env set.
        assert r'bash -c \"\$(curl' in body["install_command"]
        assert r'bash -c \"$(curl' not in body["install_command"]

        # Forwarded correctly + authenticated user as owner.
        call = pool.state.create_developer_vm.await_args.args[0]
        assert call.user_id == "user-1"
        assert call.name == "laptop"
        assert list(call.scopes) == ["exec", "dev_server"]
        assert call.expires_at > int(datetime.now(UTC).timestamp())

        # The returned JWT validates via the shared bridge validator.
        info = validate_jwt(body["token"], JWT_SECRET)
        assert info.jwt_type == "vm_agent"
        assert info.vm_id == "vm-1"

    async def _create_and_get_install_command(
        self, headers: dict[str, str],
    ) -> str:
        future_epoch = int((datetime.now(UTC) + timedelta(days=30)).timestamp())
        app, _pool = _make_app(
            create_return=_CreateResp(
                vm=_ProtoVM(
                    id="vm-9", user_id="user-1", name="laptop",
                    enrollment_status="pending", created_at=1000,
                ),
                token_jti="jti-9", expires_at=future_epoch, scopes=["exec"],
            ),
        )
        with patch("api_gateway.routes.auth.settings") as s:
            s.jwt_secret = JWT_SECRET
            s.jwt_algorithm = JWT_ALG
            s.jwt_expiration_minutes = 10
            async with await _client(app) as c:
                resp = await c.post(
                    "/api/v1/vms",
                    json={"name": "laptop", "scopes": ["exec"]},
                    headers=headers,
                )
        assert resp.status_code == 201
        return resp.json()["install_command"]

    async def test_install_command_uses_request_host_not_static_setting(self) -> None:
        """Regression: the snippet's COUNCIL_HOST and wheel-fetch URL must
        come from the host the operator reached Council at (forwarded
        Host), NOT a static ``ui_base_url`` that shipped misconfigured as
        ``localhost`` — the exact failure an operator hit when the snippet
        carried ``COUNCIL_HOST=localhost`` while they browsed a real FQDN.
        """
        cmd = await self._create_and_get_install_command(
            {"x-forwarded-host": "council.example.com"},
        )
        assert "COUNCIL_HOST=council.example.com" in cmd
        assert "COUNCIL_SCHEME=https" in cmd
        assert "https://council.example.com/install-council-agent.sh" in cmd
        assert "localhost" not in cmd

    async def test_install_command_local_host_uses_http_scheme(self) -> None:
        """A loopback host (local docker-compose smoke) renders the
        ``http`` escape hatch — the reverse proxy's rewritten
        X-Forwarded-Proto is untrusted, so the scheme is keyed on whether
        the host is local rather than on the (clobbered) header."""
        cmd = await self._create_and_get_install_command(
            {"x-forwarded-host": "localhost:8080"},
        )
        assert "COUNCIL_HOST=localhost:8080" in cmd
        assert "COUNCIL_SCHEME=http" in cmd
        assert "http://localhost:8080/install-council-agent.sh" in cmd

    async def test_rejects_missing_auth(self) -> None:
        app, _pool = _make_app(user_id=None)
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/vms",
                json={"name": "x", "scopes": ["exec"]},
            )
        assert resp.status_code == 401

    async def test_pydantic_rejects_empty_scopes(self) -> None:
        app, _pool = _make_app()
        async with await _client(app) as c:
            resp = await c.post(
                "/api/v1/vms",
                json={"name": "x", "scopes": []},
            )
        assert resp.status_code == 422

    async def test_invalid_argument_from_grpc_maps_to_400(self) -> None:
        app, pool = _make_app(
            create_exc=grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "bad input",
            ),
        )
        with patch("api_gateway.routes.auth.settings") as s:
            s.jwt_secret = JWT_SECRET
            s.jwt_algorithm = JWT_ALG
            s.jwt_expiration_minutes = 10
            async with await _client(app) as c:
                resp = await c.post(
                    "/api/v1/vms",
                    json={"name": "x", "scopes": ["exec"]},
                )
        assert resp.status_code == 400
        # ADR-023: breaker bookkeeping handled by the stub proxy, no
        # longer asserted here.


# --------------------------------------------------------------------------- #
# DELETE /api/v1/vms/{vm_id}                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestRevokeVM:
    async def test_happy_path_returns_204(self) -> None:
        app, pool = _make_app(revoke_return=_RevokeResp(tokens_revoked=2))
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/vm-1")
        assert resp.status_code == 204
        pool.state.revoke_developer_vm.assert_awaited_once()
        call = pool.state.revoke_developer_vm.await_args.args[0]
        assert call.vm_id == "vm-1"
        assert call.user_id == "user-1"
        # ADR-023: success bookkeeping handled by the stub proxy.

    async def test_not_found_maps_to_404(self) -> None:
        app, _pool = _make_app(
            revoke_exc=grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "gone"),
        )
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/missing")
        assert resp.status_code == 404
        # ADR-023: NOT_FOUND is a client fault — the proxy must NOT
        # poison the breaker for it. That invariant is verified at
        # the proxy layer in test_grpc_clients.py.

    async def test_unauthenticated_request_rejected(self) -> None:
        app, _pool = _make_app(user_id=None)
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/whatever")
        assert resp.status_code == 401

    async def test_default_delete_does_not_purge(self) -> None:
        """No ``purge`` query param ⇒ soft revoke only; the hard-delete
        RPC must NOT fire."""
        app, pool = _make_app(revoke_return=_RevokeResp(tokens_revoked=1))
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/vm-1")
        assert resp.status_code == 204
        pool.state.revoke_developer_vm.assert_awaited_once()
        pool.state.delete_developer_vm.assert_not_awaited()


# ---------------------------------------------------------------------------
# DELETE /api/v1/vms/{vm_id}?purge=true  (T-VM-purge — permanent removal)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestPurgeVM:
    async def test_purge_true_calls_delete_rpc(self) -> None:
        """``?purge=true`` routes to the hard-delete RPC (not revoke) and
        forwards the authenticated owner."""
        app, pool = _make_app(delete_return=_DeleteResp(tokens_deleted=2))
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/vm-1?purge=true")
        assert resp.status_code == 204
        pool.state.delete_developer_vm.assert_awaited_once()
        pool.state.revoke_developer_vm.assert_not_awaited()
        call = pool.state.delete_developer_vm.await_args.args[0]
        assert call.vm_id == "vm-1"
        assert call.user_id == "user-1"

    async def test_failed_precondition_maps_to_409(self) -> None:
        """Purging a not-yet-revoked VM → FAILED_PRECONDITION → 409 with
        the server message surfaced."""
        app, _pool = _make_app(
            delete_exc=grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "Developer VM must be revoked before it can be deleted",
            ),
        )
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/vm-1?purge=true")
        assert resp.status_code == 409
        assert "revoked" in resp.text

    async def test_not_found_maps_to_404(self) -> None:
        app, _pool = _make_app(
            delete_exc=grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "gone"),
        )
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/missing?purge=true")
        assert resp.status_code == 404

    async def test_unauthenticated_request_rejected(self) -> None:
        app, pool = _make_app(user_id=None)
        async with await _client(app) as c:
            resp = await c.delete("/api/v1/vms/vm-1?purge=true")
        assert resp.status_code == 401
        pool.state.delete_developer_vm.assert_not_awaited()


# ---------------------------------------------------------------------------
# PUT /api/v1/vms/{vm_id}/host  (T10.4.followup-b.1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSetVMHost:
    async def test_happy_path_returns_updated_vm(self) -> None:
        """Surfaces the refreshed row + forwards the proto request with
        the exact (vm_id, vm_host) pair from the REST body."""
        app, pool = _make_app(
            set_host_return=_SetHostResp(
                vm=_ProtoVM(
                    id="vm-1", user_id="user-1", name="laptop",
                    enrollment_status="online",
                    vm_host="192.168.1.50",
                    created_at=1_700_000_000,
                ),
            ),
        )
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/vms/vm-1/host",
                json={"vm_host": "192.168.1.50"},
            )
        assert resp.status_code == 200  # noqa: PLR2004
        body = resp.json()
        assert body["id"] == "vm-1"
        assert body["vm_host"] == "192.168.1.50"
        # Verify the proto request carries both fields exactly.
        pool.state.set_developer_vm_host.assert_awaited_once()
        proto_req = pool.state.set_developer_vm_host.await_args.args[0]
        assert proto_req.vm_id == "vm-1"
        assert proto_req.vm_host == "192.168.1.50"
        # T10.4.followup-c — operator UI populates actor_id from the
        # session so the state-service audit log attributes the
        # change to a real user.  Default fixture user_id is 'user-1'.
        assert proto_req.actor_id == "user-1"

    async def test_empty_vm_host_clears_column(self) -> None:
        """Empty string is valid — clears the column server-side.
        Schema's ``Field(...)`` allows empty (only max_length cap)."""
        app, pool = _make_app(
            set_host_return=_SetHostResp(
                vm=_ProtoVM(
                    id="vm-1", user_id="user-1", name="laptop",
                    vm_host="",
                ),
            ),
        )
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/vms/vm-1/host",
                json={"vm_host": ""},
            )
        assert resp.status_code == 200  # noqa: PLR2004
        assert resp.json()["vm_host"] == ""
        proto_req = pool.state.set_developer_vm_host.await_args.args[0]
        assert proto_req.vm_host == ""

    async def test_missing_vm_host_key_rejected_at_schema_layer(self) -> None:
        """Pydantic ``Field(...)`` makes the key required.  Missing
        key in the JSON body → 422 before any gRPC fires."""
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/vms/vm-1/host",
                json={},  # no ``vm_host`` key
            )
        assert resp.status_code == 422  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_not_awaited()

    async def test_oversized_rejected_at_schema_layer(self) -> None:
        """Schema's max_length=255 rejects at FastAPI validation,
        before any gRPC call fires — pinned so the schema acts as
        defence-in-depth ahead of the state-service VARCHAR(255)
        constraint."""
        app, pool = _make_app()
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/vms/vm-1/host",
                json={"vm_host": "x" * 300},
            )
        assert resp.status_code == 422  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_not_awaited()

    async def test_grpc_invalid_argument_returns_400(self) -> None:
        """state-service rejects scheme prefix → INVALID_ARGUMENT →
        400 with the original error message surfaced to the operator."""
        app, _pool = _make_app(
            set_host_exc=grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "vm_host must not include a scheme prefix",
            ),
        )
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/vms/vm-1/host",
                json={"vm_host": "http://1.2.3.4"},
            )
        assert resp.status_code == 400  # noqa: PLR2004
        assert "scheme prefix" in resp.text

    async def test_grpc_not_found_returns_404(self) -> None:
        """state-service NOT_FOUND on missing VM → 404."""
        app, _pool = _make_app(
            set_host_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "vm not found",
            ),
        )
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/vms/missing/host",
                json={"vm_host": "vm.example"},
            )
        assert resp.status_code == 404  # noqa: PLR2004

    async def test_unauthenticated_request_rejected(self) -> None:
        app, pool = _make_app(user_id=None)
        async with await _client(app) as c:
            resp = await c.put(
                "/api/v1/vms/vm-1/host",
                json={"vm_host": "vm.example"},
            )
        assert resp.status_code == 401  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_not_awaited()


@pytest.mark.asyncio
class TestListToolkitFields:
    """T-VMU — the VMs list surfaces installed + latest toolkit versions."""

    async def test_list_stamps_installed_and_latest(self) -> None:
        app, _pool = _make_app(
            list_return=_ListResp(
                vms=[
                    _ProtoVM(
                        id="vm-1", user_id="user-1", name="laptop",
                        enrollment_status="online",
                        installed_bundle_id="bold111111111",
                        agent_version="0.1.0 (bold111111111)",
                        update_status="succeeded",
                        updated_at=555,
                    ),
                ],
            ),
            user_role="admin",
        )
        import api_gateway.routes.vms as vms_mod

        with patch.object(
            vms_mod, "_get_latest_bundle",
            new=AsyncMock(return_value=("bnew222222222", "v9 (bnew222222222)")),
        ):
            async with await _client(app) as c:
                resp = await c.get("/api/v1/vms")
        row = resp.json()["vms"][0]
        assert row["installed_bundle_id"] == "bold111111111"
        assert row["latest_bundle_id"] == "bnew222222222"
        assert row["latest_display_version"] == "v9 (bnew222222222)"
        assert row["update_status"] == "succeeded"
        assert row["toolkit_updated_at"] == 555  # noqa: PLR2004
        # installed != latest ⇒ the UI will light the "update available" badge.
        assert row["installed_bundle_id"] != row["latest_bundle_id"]


@pytest.mark.asyncio
class TestUpdateToolkit:
    """T-VMU — POST /vms/{id}/toolkit/update fires the orchestrator workflow."""

    async def test_happy_path_202_targets_latest(self) -> None:
        app, pool = _make_app(
            update_return=_UpdateToolkitResp(workflow_id="toolkit-update-vm-1"),
        )
        import api_gateway.routes.vms as vms_mod

        with patch.object(
            vms_mod, "_get_latest_bundle",
            new=AsyncMock(return_value=("bnew222222222", "v9")),
        ):
            async with await _client(app) as c:
                resp = await c.post("/api/v1/vms/vm-1/toolkit/update")
        assert resp.status_code == 202  # noqa: PLR2004
        body = resp.json()
        assert body["workflow_id"] == "toolkit-update-vm-1"
        assert body["target_bundle_id"] == "bnew222222222"
        pool.orchestrator.update_toolkit.assert_awaited_once()
        req = pool.orchestrator.update_toolkit.await_args.args[0]
        assert req.vm_id == "vm-1"
        assert req.actor_id == "user-1"
        assert req.target_bundle_id == "bnew222222222"

    async def test_409_when_update_already_in_progress(self) -> None:
        app, _pool = _make_app(
            update_exc=grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION, "already in progress",
            ),
        )
        import api_gateway.routes.vms as vms_mod

        with patch.object(
            vms_mod, "_get_latest_bundle",
            new=AsyncMock(return_value=("bnew", "v9")),
        ):
            async with await _client(app) as c:
                resp = await c.post("/api/v1/vms/vm-1/toolkit/update")
        assert resp.status_code == 409  # noqa: PLR2004

    async def test_503_when_manifest_unavailable(self) -> None:
        """No 'latest' ⇒ refuse rather than dispatch an unverifiable target."""
        app, pool = _make_app()
        # autouse stub already returns ('', '') — manifest unreachable.
        async with await _client(app) as c:
            resp = await c.post("/api/v1/vms/vm-1/toolkit/update")
        assert resp.status_code == 503  # noqa: PLR2004
        pool.orchestrator.update_toolkit.assert_not_awaited()

    async def test_unauthenticated_rejected(self) -> None:
        app, pool = _make_app(user_id=None)
        async with await _client(app) as c:
            resp = await c.post("/api/v1/vms/vm-1/toolkit/update")
        assert resp.status_code == 401  # noqa: PLR2004
        pool.orchestrator.update_toolkit.assert_not_awaited()


# --------------------------------------------------------------------------- #
# ADR-041 phase 3.4.c — settings:vms gating + per-VM owner check                    #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
class TestVMSettingsGate:
    async def test_list_no_vm_access_returns_empty_not_403(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # ADR-041 phase 8.1: the list carries no area gate (parallel to GET /projects).
        # A member with no VM access simply gets an empty list, not a 403.
        from api_gateway.authz_cache import EffectivePermissions, permission_cache

        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(is_company_manager=False, grants=())

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, _pool = _make_app(
            list_return=_ListResp(vms=[_ProtoVM(id="v1", user_id="other", name="x")]),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.status_code == 200  # noqa: PLR2004
        assert resp.json()["vms"] == []

    async def test_create_gate_asks_settings_vms_edit(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Enrolling a new VM is the one ``settings:vms:edit`` area action.
        from api_gateway.authz_cache import permission_cache

        calls: list[dict[str, object]] = []

        async def _rec(_pool: object, **kw: object) -> bool:
            calls.append(kw)
            return True

        monkeypatch.setattr(permission_cache, "check", _rec)
        app, _pool = _make_app()
        async with await _client(app) as c:
            await c.post(
                "/api/v1/vms", json={"name": "vm", "scopes": ["exec"], "expires_days": 1},
            )
        assert calls and calls[0]["resource_type"] == "settings"
        assert calls[0]["feature"] == "vms"
        assert calls[0]["action"] == "edit"


@pytest.mark.asyncio
class TestVMOwnerCheck:
    """ADR-041 phase 8.1: per-VM access — owner / manager / admin / ``vm:<id>`` grant.

    A non-owner with no grant is hidden as 404; a granted role gains access.
    """

    async def test_set_host_on_foreign_vm_without_grant_is_404(self) -> None:
        # Caller user-1 targets a VM owned by someone else and holds NO vm grant (the autouse
        # stub resolves an empty grant set) → 404 (existence hiding); the host is NOT changed.
        app, pool = _make_app(
            get_vm_return=_GetVMResp(vm=_ProtoVM(id="vm-9", user_id="other-user")),
        )
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/host", json={"vm_host": "1.2.3.4"})
        assert resp.status_code == 404  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_not_awaited()

    async def test_toolkit_update_on_foreign_vm_without_grant_is_404(self) -> None:
        app, pool = _make_app(
            get_vm_return=_GetVMResp(vm=_ProtoVM(id="vm-9", user_id="other-user")),
        )
        async with await _client(app) as c:
            resp = await c.post("/api/v1/vms/vm-9/toolkit/update")
        assert resp.status_code == 404  # noqa: PLR2004
        pool.orchestrator.update_toolkit.assert_not_awaited()

    async def test_granted_role_can_set_foreign_vm_host(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A non-owner whose role holds a ``vm:vm-9:edit`` grant may use the VM → host IS set.
        _held(monkeypatch, _vm_grant("edit"))
        app, pool = _make_app(
            get_vm_return=_GetVMResp(vm=_ProtoVM(id="vm-9", user_id="other-user")),
        )
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/host", json={"vm_host": "1.2.3.4"})
        assert resp.status_code == 200  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_awaited_once()

    async def test_admin_bypasses_access_check(self) -> None:
        # Platform admin can set any VM's host even when owned by another user.
        app, pool = _make_app(
            user_role="admin",
            get_vm_return=_GetVMResp(vm=_ProtoVM(id="vm-9", user_id="other-user")),
        )
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/host", json={"vm_host": "1.2.3.4"})
        assert resp.status_code == 200  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_awaited_once()
        # The VM is fetched (to resolve company + real owner) but the permission
        # check short-circuits on the platform-admin flag.
        pool.state.get_developer_vm.assert_awaited_once()


# --------------------------------------------------------------------------- #
# ADR-120: one rule for seeing and using a VM (api_gateway.vm_access)          #
# --------------------------------------------------------------------------- #


def _foreign_vm(**kw: object) -> _GetVMResp:
    fields: dict[str, object] = {"id": "vm-9", "user_id": "other-user", "name": "build-box"}
    fields.update(kw)
    return _GetVMResp(vm=_ProtoVM(**fields))  # type: ignore[arg-type]


def _held(monkeypatch: pytest.MonkeyPatch, *grants: object) -> None:
    from ai_council_shared.authz_resolution import Grant

    stub_permissions(
        monkeypatch,
        allow=[("settings", "vms")],
        grants=tuple(g for g in grants if isinstance(g, Grant)),
    )


def _area_view() -> object:
    from ai_council_shared.authz_resolution import Grant

    return Grant("settings", "", "vms", "view", 1)


def _vm_grant(action: str, vm_id: str = "vm-9") -> object:
    from ai_council_shared.authz_resolution import Grant

    return Grant("vm", vm_id, "", action, 1)


@pytest.mark.asyncio
class TestOneRuleForSeeingAndUsingAVm:
    """The listing, the per-VM routes and task creation ask the same question — may this caller
    see this VM, may they put it to work — and used to answer it three ways. The area grant
    listed a VM whose load the caller then could not read (the sparkline 404'd into an empty
    series, which looks exactly like a VM with no history), and an Edit grant without View
    managed a VM that was never listed."""

    async def test_the_area_grant_reads_the_load_of_every_vm_it_lists(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch, _area_view())
        app, pool = _make_app(get_vm_return=_foreign_vm())
        pool.state.list_vm_resource_samples = AsyncMock(return_value=MagicMock(samples=[]))
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms/vm-9/resources/history")
        assert resp.status_code == 200  # noqa: PLR2004
        pool.state.list_vm_resource_samples.assert_awaited_once()

    async def test_without_any_grant_someone_elses_vm_load_is_not_found(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch)
        app, pool = _make_app(get_vm_return=_foreign_vm())
        pool.state.list_vm_resource_samples = AsyncMock(return_value=MagicMock(samples=[]))
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms/vm-9/resources/history")
        assert resp.status_code == 404  # noqa: PLR2004
        pool.state.list_vm_resource_samples.assert_not_awaited()

    async def test_another_companys_vm_is_not_found_even_to_the_area_grant(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch, _area_view())
        app, pool = _make_app(get_vm_return=_foreign_vm(company_id="co-2"))
        pool.state.list_vm_resource_samples = AsyncMock(return_value=MagicMock(samples=[]))
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms/vm-9/resources/history")
        assert resp.status_code == 404  # noqa: PLR2004
        pool.state.list_vm_resource_samples.assert_not_awaited()

    async def test_a_vm_the_caller_only_sees_is_refused_by_name_not_hidden(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The row is on the caller's screen; a 404 for it would only mislead. The host is NOT
        # changed, the toolkit is NOT updated, the VM is NOT revoked.
        _held(monkeypatch, _area_view())
        app, pool = _make_app(get_vm_return=_foreign_vm())
        async with await _client(app) as c:
            host = await c.put("/api/v1/vms/vm-9/host", json={"vm_host": "1.2.3.4"})
            toolkit = await c.post("/api/v1/vms/vm-9/toolkit/update")
            revoke = await c.delete("/api/v1/vms/vm-9")
        for resp in (host, toolkit, revoke):
            assert resp.status_code == 403, resp.text  # noqa: PLR2004
            assert "build-box" in resp.json()["detail"]
        pool.state.set_developer_vm_host.assert_not_awaited()
        pool.orchestrator.update_toolkit.assert_not_awaited()
        pool.state.revoke_developer_vm.assert_not_awaited()

    async def test_a_member_of_a_company_the_machine_is_open_to_lists_it_to_run_tasks_on(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # RN-D21: enrolled in another company, open to the caller's. The New Task dialog offers a
        # machine on `may_run_tasks`; managing it stays with whoever manages it.
        _held(monkeypatch)
        shared = _ProtoVM(id="vm-9", user_id="other-user", name="local machine",
                          company_id="co-2", shared_company_ids=["co-1"])
        app, _pool = _make_app(list_return=_ListResp(vms=[shared]))
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.status_code == 200, resp.text  # noqa: PLR2004
        [row] = resp.json()["vms"]
        assert (row["may_run_tasks"], row["may_manage"]) == (True, False)
        assert row["shared_company_ids"] == ["co-1"]

    async def test_running_tasks_on_a_machine_open_to_the_company_manages_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch)
        app, pool = _make_app(get_vm_return=_foreign_vm(company_id="co-2", shared_company_ids=["co-1"]))
        async with await _client(app) as c:
            host = await c.put("/api/v1/vms/vm-9/host", json={"vm_host": "1.2.3.4"})
            toolkit = await c.post("/api/v1/vms/vm-9/toolkit/update")
            revoke = await c.delete("/api/v1/vms/vm-9")
        for resp in (host, toolkit, revoke):
            assert resp.status_code == 403, resp.text  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_not_awaited()
        pool.state.revoke_developer_vm.assert_not_awaited()

    async def test_a_view_grant_on_the_vm_does_not_manage_it(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch, _vm_grant("view"))
        app, pool = _make_app(get_vm_return=_foreign_vm())
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/host", json={"vm_host": "1.2.3.4"})
        assert resp.status_code == 403  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_not_awaited()

    async def test_an_edit_grant_on_the_vm_manages_it(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch, _vm_grant("edit"))
        app, pool = _make_app(get_vm_return=_foreign_vm())
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/host", json={"vm_host": "1.2.3.4"})
        assert resp.status_code == 200  # noqa: PLR2004
        pool.state.set_developer_vm_host.assert_awaited_once()

    async def test_an_edit_grant_alone_lists_the_vm_it_manages(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch, _vm_grant("edit", vm_id="vm-shared"))
        app, _pool = _make_app(
            list_return=_ListResp(
                vms=[
                    _ProtoVM(id="vm-shared", user_id="other", name="shared to work on"),
                    _ProtoVM(id="vm-other", user_id="other", name="hidden"),
                ],
            ),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        rows = {v["id"]: v["may_manage"] for v in resp.json()["vms"]}
        assert rows == {"vm-shared": True}


# ---------------------------------------------------------------------------
# RN-5.2 — where the agent runs, and a fresh token for the same machine
# ---------------------------------------------------------------------------


def _future(days: int) -> int:
    return int((datetime.now(UTC) + timedelta(days=days)).timestamp())


@pytest.mark.asyncio
class TestPlacement:
    async def _create(self, body: dict[str, object], **app_kw: object) -> tuple[Response, MagicMock]:
        app, pool = _make_app(
            create_return=_CreateResp(
                vm=_ProtoVM(id="vm-1", user_id="user-1", name="council", placement="council_host"),
                token_jti="jti-1", expires_at=_future(365), scopes=["dev_server", "exec"],
            ),
            **app_kw,  # type: ignore[arg-type]
        )
        with patch("api_gateway.routes.auth.settings") as s:
            s.jwt_secret = JWT_SECRET
            s.jwt_algorithm = JWT_ALG
            s.jwt_expiration_minutes = 10
            async with await _client(app) as c:
                resp = await c.post("/api/v1/vms", json=body)
        return resp, pool

    async def test_the_installer_enrols_the_council_host(self) -> None:
        resp, pool = await self._create(
            {"name": "council", "scopes": ["exec"], "expires_days": 365, "placement": "council_host"},
            user_role="admin",
        )
        assert resp.status_code == 201, resp.text
        assert pool.state.create_developer_vm.await_args.args[0].placement == "council_host"
        assert resp.json()["vm"]["placement"] == "council_host"

    async def test_a_person_enrols_a_developer_machine_by_default(self) -> None:
        resp, pool = await self._create({"name": "laptop", "scopes": ["exec"]})
        assert resp.status_code == 201, resp.text
        assert pool.state.create_developer_vm.await_args.args[0].placement == "vm"

    async def test_only_a_platform_admin_may_say_a_machine_is_the_council_server(self) -> None:
        """The label hides the toolkit update and names the machine as Council's own."""
        resp, pool = await self._create(
            {"name": "council", "scopes": ["exec"], "placement": "council_host"},
        )
        assert resp.status_code == 403
        assert "council_host" in resp.json()["detail"]
        pool.state.create_developer_vm.assert_not_awaited()

    async def test_an_unknown_placement_never_reaches_the_ledger(self) -> None:
        resp, pool = await self._create(
            {"name": "x", "scopes": ["exec"], "placement": "cloud"}, user_role="admin",
        )
        assert resp.status_code == 422
        pool.state.create_developer_vm.assert_not_awaited()

    async def test_the_list_carries_the_placement(self) -> None:
        app, _pool = _make_app(
            list_return=_ListResp(vms=[
                _ProtoVM(id="vm-1", user_id="user-1", name="council", placement="council_host"),
                _ProtoVM(id="vm-2", user_id="user-1", name="laptop"),
            ]),
        )
        async with await _client(app) as c:
            resp = await c.get("/api/v1/vms")
        assert resp.status_code == 200
        assert [v["placement"] for v in resp.json()["vms"]] == ["council_host", "vm"]


@pytest.mark.asyncio
class TestIssueVMToken:
    async def _issue(
        self, vm_id: str = "vm-1", body: dict[str, object] | None = None, **app_kw: object,
    ) -> tuple[Response, MagicMock]:
        app, pool = _make_app(**app_kw)  # type: ignore[arg-type]
        with patch("api_gateway.routes.auth.settings") as s:
            s.jwt_secret = JWT_SECRET
            s.jwt_algorithm = JWT_ALG
            s.jwt_expiration_minutes = 10
            async with await _client(app) as c:
                resp = await c.post(f"/api/v1/vms/{vm_id}/token", json=body or {"expires_days": 365})
        return resp, pool

    async def test_the_new_token_names_the_same_machine(self) -> None:
        expires = _future(365)
        resp, pool = await self._issue(issue_return=_IssueResp(expires_at=expires))

        assert resp.status_code == 201, resp.text
        body = resp.json()
        call = pool.state.issue_developer_vm_token.await_args.args[0]
        assert call.vm_id == "vm-1"
        assert call.user_id == "user-1"
        assert abs(call.expires_at - expires) < 5
        assert body["vm"]["id"] == "vm-1"
        assert body["expires_at"] == expires
        assert body["tokens_retired"] == 1
        payload = jwt.decode(body["token"], JWT_SECRET, algorithms=[JWT_ALG])
        assert payload["vm_id"] == "vm-1"
        assert payload["jti"] == "jti-new"
        assert payload["scopes"] == ["dev_server", "exec"]
        assert payload["exp"] == expires

    async def test_a_manager_renews_on_the_owners_behalf(self) -> None:
        """The agent acts as the VM's owner (sub = owner), whoever renewed its token."""
        owners_vm = _ProtoVM(id="vm-1", user_id="owner-7", company_id="co-1")
        resp, pool = await self._issue(
            get_vm_return=_GetVMResp(vm=owners_vm),
            issue_return=_IssueResp(vm=owners_vm, expires_at=_future(30)),
            user_role="admin",
        )
        assert resp.status_code == 201, resp.text
        assert pool.state.issue_developer_vm_token.await_args.args[0].user_id == "owner-7"
        payload = jwt.decode(resp.json()["token"], JWT_SECRET, algorithms=[JWT_ALG])
        assert payload["sub"] == "owner-7"

    async def test_a_machine_the_caller_only_sees_is_refused_by_name(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch, _area_view())
        resp, pool = await self._issue(
            vm_id="vm-9", get_vm_return=_foreign_vm(name="build-box"),
        )
        assert resp.status_code == 403
        assert "build-box" in resp.json()["detail"]
        pool.state.issue_developer_vm_token.assert_not_awaited()

    @pytest.mark.parametrize(("status", "http"), [
        (grpclib.const.Status.FAILED_PRECONDITION, 409),
        (grpclib.const.Status.NOT_FOUND, 404),
    ])
    async def test_a_refusal_carries_the_servers_words(
        self, status: grpclib.const.Status, http: int,
    ) -> None:
        resp, _pool = await self._issue(
            issue_exc=grpclib.GRPCError(status, "Developer VM vm-1 is revoked; enrol a new one"),
        )
        assert resp.status_code == http
        assert "enrol a new one" in resp.json()["detail"]

    async def test_an_out_of_range_lifetime_never_reaches_the_ledger(self) -> None:
        resp, pool = await self._issue(body={"expires_days": 0})
        assert resp.status_code == 422
        pool.state.issue_developer_vm_token.assert_not_awaited()


def _memberships(*companies: tuple[str, str]) -> object:
    """The caller's memberships as authz answers them: (company id, member status)."""
    from ai_council_proto.ai_council.authz.v1 import (
        Company,
        CompanyMembershipView,
        ListCompaniesForUserResponse,
    )

    return ListCompaniesForUserResponse(memberships=[
        CompanyMembershipView(company=Company(id=company_id), member_status=member_status)
        for company_id, member_status in companies
    ])


@pytest.mark.asyncio
class TestWhoeverManagesAMachineOpensItToCompanies:
    """RN-D21: a machine is open to a set of companies, whose members run tasks on it. Whoever
    manages it changes the set: a platform admin — the one person who sees every company — to any
    companies; anyone else among the companies they belong to, keeping the rest as it was."""

    async def test_an_admin_opens_a_machine_to_the_companies_chosen(self) -> None:
        app, pool = _make_app(user_role="admin", get_vm_return=_foreign_vm())
        opened = _ProtoVM(id="vm-9", user_id="other-user", name="build-box",
                          shared_company_ids=["co-1", "co-2"])
        pool.state.set_developer_vm_companies = AsyncMock(return_value=_SetCompaniesResp(vm=opened))
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/companies", json={"company_ids": ["co-2", "co-1"]})
        assert resp.status_code == 200, resp.text  # noqa: PLR2004
        assert resp.json()["shared_company_ids"] == ["co-1", "co-2"]
        sent = pool.state.set_developer_vm_companies.await_args_list[0].args[0]
        assert (sent.vm_id, sent.company_ids, sent.actor_id) == ("vm-9", ["co-1", "co-2"], "user-1")

    async def test_the_owner_changes_their_own_companies_and_keeps_the_others(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Open to co-2 (the owner's) and co-9 (not the owner's). The owner asks for co-1 alone:
        # co-1 is added, co-2 removed, co-9 kept — the owner cannot see it to choose.
        _held(monkeypatch)
        app, pool = _make_app(get_vm_return=_foreign_vm(user_id="user-1", shared_company_ids=["co-2", "co-9"]))
        pool.authz.list_companies_for_user = AsyncMock(
            return_value=_memberships(("co-1", "active"), ("co-2", "active")),
        )
        pool.state.set_developer_vm_companies = AsyncMock(return_value=_SetCompaniesResp())
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/companies", json={"company_ids": ["co-1"]})
        assert resp.status_code == 200, resp.text  # noqa: PLR2004
        sent = pool.state.set_developer_vm_companies.await_args_list[0].args[0]
        assert sent.company_ids == ["co-1", "co-9"]

    async def test_a_company_the_owner_is_not_in_is_refused_in_words(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch)
        app, pool = _make_app(get_vm_return=_foreign_vm(user_id="user-1"))
        # A suspended membership is no membership to open a machine to.
        pool.authz.list_companies_for_user = AsyncMock(
            return_value=_memberships(("co-1", "active"), ("co-7", "suspended")),
        )
        pool.state.set_developer_vm_companies = AsyncMock()
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/companies", json={"company_ids": ["co-1", "co-7"]})
        assert resp.status_code == 403, resp.text  # noqa: PLR2004
        detail = resp.json()["detail"]
        assert "co-7" in detail and "co-1" not in detail
        assert "platform admin" in detail
        pool.state.set_developer_vm_companies.assert_not_awaited()

    async def test_a_member_who_only_runs_tasks_there_cannot_change_the_set(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _held(monkeypatch)
        app, pool = _make_app(get_vm_return=_foreign_vm(company_id="co-2", shared_company_ids=["co-1"]))
        pool.state.set_developer_vm_companies = AsyncMock()
        async with await _client(app) as c:
            resp = await c.put("/api/v1/vms/vm-9/companies", json={"company_ids": []})
        assert resp.status_code == 403, resp.text  # noqa: PLR2004
        pool.state.set_developer_vm_companies.assert_not_awaited()
