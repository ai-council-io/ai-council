"""The settings surface for a project's deployment secrets.

These are the files and variables a project needs to RUN that its repository
deliberately lacks. The screen must let a human manage them and must never show
a value back — a licence key rendered in a browser is the leak the whole design
avoids.

Access is gated exactly like ``settings``: the values end up in a task stand and
are read by commands that execute on the owner's VM, so the authority that
guards ``settings.precommit`` guards these too.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from api_gateway.authz_cache import permission_cache
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.projects import router
from fastapi import FastAPI, Request
from grpclib import GRPCError
from httpx import ASGITransport, AsyncClient

PROJECT = "11111111-1111-4111-8111-111111111111"
USER = "22222222-2222-2222-2222-222222222222"
TASK = "33333333-3333-4333-8333-333333333333"


@dataclass
class _Secret:
    kind: str = "file"
    name: str = ".env"
    target_path: str = "infrastructure/.env"
    description: str = "Council licence + DB creds"
    value: str = ""


@dataclass
class _ListResp:
    secrets: list[_Secret] = field(default_factory=list)


@dataclass
class _UpsertResp:
    secret: _Secret = field(default_factory=_Secret)
    found: bool = True


def _make_app(
    *,
    list_resp: _ListResp | None = None,
    upsert_resp: _UpsertResp | None = None,
    rpc_exc: BaseException | None = None,
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()
    pool.state.get_project = AsyncMock(return_value=MagicMock(
        project=MagicMock(id=PROJECT, owner_id=USER, company_id="c-1"),
    ))
    pool.state.list_project_deployment_secrets = AsyncMock(
        return_value=list_resp or _ListResp([_Secret()]), side_effect=rpc_exc,
    )
    pool.state.upsert_project_deployment_secret = AsyncMock(
        return_value=upsert_resp or _UpsertResp(), side_effect=rpc_exc,
    )
    pool.state.delete_project_deployment_secret = AsyncMock(
        return_value=MagicMock(deleted=True), side_effect=rpc_exc,
    )
    app.state.grpc_pool = pool

    @app.middleware("http")
    async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
        request.state.user_id = USER
        request.state.user_role = "admin"
        request.state.company_id = "c-1"
        return await call_next(request)

    app.include_router(router)
    return app, pool


def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://t")


@pytest.mark.asyncio
class TestListNeverExposesValues:
    async def test_metadata_reaches_the_screen(self) -> None:
        app, _ = _make_app()
        async with _client(app) as c:
            r = await c.get(f"/api/v1/projects/{PROJECT}/deployment/secrets")
        assert r.status_code == 200
        item = r.json()["secrets"][0]
        assert item["name"] == ".env"
        assert item["target_path"] == "infrastructure/.env"
        assert item["description"] == "Council licence + DB creds"

    async def test_no_value_field_is_ever_serialised(self) -> None:
        """Even if the RPC layer regressed and returned one, it stops here."""
        app, _ = _make_app(
            list_resp=_ListResp([_Secret(value="LIC-SUPER-SECRET")]),
        )
        async with _client(app) as c:
            r = await c.get(f"/api/v1/projects/{PROJECT}/deployment/secrets")
        assert "LIC-SUPER-SECRET" not in r.text
        assert "value" not in r.json()["secrets"][0]


@pytest.mark.asyncio
class TestUpsert:
    async def test_a_value_is_forwarded_for_storage(self) -> None:
        app, pool = _make_app()
        async with _client(app) as c:
            r = await c.put(
                f"/api/v1/projects/{PROJECT}/deployment/secrets",
                json={
                    "kind": "variable", "name": "LICENSE_KEY",
                    "value": "LIC-123", "description": "Council licence",
                },
            )
        assert r.status_code == 200
        sent = pool.state.upsert_project_deployment_secret.await_args.args[0]
        assert sent.name == "LICENSE_KEY"
        assert sent.value == "LIC-123"
        # …and the reply does not echo it back.
        assert "LIC-123" not in r.text

    async def test_metadata_only_edit_of_a_missing_item_is_404(self) -> None:
        """Silently creating a valueless secret would look like success and then
        fail at run time, where the cause is far away."""
        app, _ = _make_app(upsert_resp=_UpsertResp(found=False))
        async with _client(app) as c:
            r = await c.put(
                f"/api/v1/projects/{PROJECT}/deployment/secrets",
                json={
                    "kind": "file", "name": "ghost",
                    "target_path": "x", "value_unchanged": True,
                },
            )
        assert r.status_code == 404
        assert "send a value to create it" in r.json()["detail"]

    async def test_an_unknown_kind_is_rejected_by_the_schema(self) -> None:
        app, pool = _make_app()
        async with _client(app) as c:
            r = await c.put(
                f"/api/v1/projects/{PROJECT}/deployment/secrets",
                json={"kind": "folder", "name": "x", "value": "y"},
            )
        assert r.status_code == 422
        pool.state.upsert_project_deployment_secret.assert_not_awaited()

    async def test_invalid_argument_from_state_becomes_400(self) -> None:
        app, _ = _make_app(
            rpc_exc=GRPCError(grpclib.const.Status.INVALID_ARGUMENT, "bad kind"),
        )
        async with _client(app) as c:
            r = await c.put(
                f"/api/v1/projects/{PROJECT}/deployment/secrets",
                json={"kind": "file", "name": "x", "value": "y"},
            )
        assert r.status_code == 400
        assert "bad kind" in r.json()["detail"]


@pytest.mark.asyncio
class TestDelete:
    async def test_delete_is_204(self) -> None:
        app, pool = _make_app()
        async with _client(app) as c:
            r = await c.delete(
                f"/api/v1/projects/{PROJECT}/deployment/secrets/file/.env",
            )
        assert r.status_code == 204
        sent = pool.state.delete_project_deployment_secret.await_args.args[0]
        assert sent.kind == "file"
        assert sent.name == ".env"


@pytest.mark.asyncio
class TestAccessIsGatedLikeSettings:
    async def test_a_stranger_cannot_read_them(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Same gate as ``settings``: these values are executed on the owner's VM.

        A denial from the lattice must stop the request BEFORE state-service is
        asked — otherwise the gate is decoration.
        """
        async def _deny(_pool: object, **_kw: Any) -> bool:
            return False

        monkeypatch.setattr(permission_cache, "check", _deny)

        app, pool = _make_app()
        pool.state.get_project = AsyncMock(return_value=MagicMock(
            project=MagicMock(id=PROJECT, owner_id="someone-else", company_id="c-1"),
        ))

        stranger = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
        stranger.state.grpc_pool = pool

        @stranger.middleware("http")
        async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
            request.state.user_id = "outsider"
            request.state.user_role = "user"
            request.state.company_id = "c-1"
            return await call_next(request)

        stranger.include_router(router)
        async with _client(stranger) as c:
            r = await c.get(f"/api/v1/projects/{PROJECT}/deployment/secrets")
        assert r.status_code in (403, 404)
        pool.state.list_project_deployment_secrets.assert_not_awaited()


@pytest.mark.asyncio
class TestCommitRefusesDeploymentSecrets:
    """The chokepoint guard.

    ``.git/info/exclude`` keeps a placed secret out of ``git add -A`` and out of
    the diff, but an explicit ``staged_paths`` naming one would walk straight
    past it. Commits go through Council's API and Council holds the exact list,
    so this is a guarantee — not a scan for things that look secret.
    """

    @staticmethod
    def _commit_app(secret_paths: list[str]) -> tuple[FastAPI, MagicMock]:
        from api_gateway.routes.tasks import router as tasks_router

        app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
        pool = MagicMock()
        pool.state.get_task = AsyncMock(return_value=MagicMock(
            task=MagicMock(
                id=TASK, user_id=USER, project_id=PROJECT, vm_id="vm-1",
            ),
        ))
        pool.state.list_project_deployment_secrets = AsyncMock(
            return_value=_ListResp([
                _Secret(target_path=p) for p in secret_paths
            ]),
        )
        pool.rag.commit_for_task = AsyncMock(return_value=MagicMock(
            commit_sha="abc", commit_subject="s", signed=False,
        ))
        app.state.grpc_pool = pool

        @app.middleware("http")
        async def _auth(request: Request, call_next: Any) -> Any:  # noqa: ANN401
            request.state.user_id = USER
            request.state.user_role = "admin"
            request.state.company_id = "c-1"
            return await call_next(request)

        app.include_router(tasks_router)
        return app, pool

    async def test_staging_a_secret_is_refused(self) -> None:
        app, pool = self._commit_app(["infrastructure/.env"])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/commit",
                json={"message": "wip", "staged_paths": ["infrastructure/.env"]},
            )
        assert r.status_code == 400
        assert "infrastructure/.env" in r.json()["detail"]
        pool.rag.commit_for_task.assert_not_awaited()

    async def test_ordinary_paths_commit_normally(self) -> None:
        app, pool = self._commit_app(["infrastructure/.env"])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/commit",
                json={"message": "wip", "staged_paths": ["ui/src/App.tsx"]},
            )
        assert r.status_code == 200
        pool.rag.commit_for_task.assert_awaited_once()

    async def test_add_all_does_not_pay_for_a_lookup(self) -> None:
        """Nothing staged explicitly → ``git add -A``, already covered by the
        exclude entries inside the stand."""
        app, pool = self._commit_app(["infrastructure/.env"])
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/commit", json={"message": "wip"},
            )
        assert r.status_code == 200
        pool.state.list_project_deployment_secrets.assert_not_awaited()

    async def test_an_unreadable_list_does_not_block_the_commit(self) -> None:
        """The exclude entries are the primary guard; refusing every commit
        because state-service blinked would be the worse outcome."""
        app, pool = self._commit_app(["infrastructure/.env"])
        pool.state.list_project_deployment_secrets = AsyncMock(
            side_effect=GRPCError(grpclib.const.Status.UNAVAILABLE, "down"),
        )
        async with _client(app) as c:
            r = await c.post(
                f"/api/v1/tasks/{TASK}/commit",
                json={"message": "wip", "staged_paths": ["ui/src/App.tsx"]},
            )
        assert r.status_code == 200
