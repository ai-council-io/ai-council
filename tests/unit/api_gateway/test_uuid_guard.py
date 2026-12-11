"""Global edge guard: malformed UUID path params return 404, not 500.

Pins that ``enforce_uuid_path_params`` (a global dependency) rejects a non-UUID
value in a UUID-typed path param before any handler runs, while leaving valid
UUIDs and non-UUID params (``token`` …) untouched.

Also pins the WebSocket contract: global dependencies run on WS routes too, so
the guard must (a) not break the handshake — injecting ``Request`` instead of
``HTTPConnection`` raised ``TypeError`` on every WS upgrade in production —
and (b) close a malformed-UUID WS with app-level code 4404.
"""
from __future__ import annotations

import pytest
from api_gateway.uuid_guard import _is_uuid, enforce_uuid_path_params
from fastapi import Depends, FastAPI, HTTPException, WebSocket
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient
from starlette.websockets import WebSocketDisconnect

# A fixed value, not uuid4(): it parametrises a test, and a random id collects differently in every
# pytest-xdist worker, which refuses the run (KC-2.25).
VALID = "3f8a2c1e-9b4d-4e6f-a0c2-5d7e8f9a1b2c"


def _app() -> FastAPI:
    app = FastAPI(dependencies=[Depends(enforce_uuid_path_params)])

    @app.get("/conversations/{conversation_id}/artifacts/{artifact_id}/download")
    async def _download(conversation_id: str, artifact_id: str) -> dict:
        return {"cid": conversation_id, "aid": artifact_id}

    @app.get("/shared/{token}")
    async def _shared(token: str) -> dict:
        return {"token": token}

    return app


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


class TestIsUuid:
    def test_accepts_canonical(self) -> None:
        assert _is_uuid(VALID) is True

    def test_accepts_unhyphenated_hex(self) -> None:
        # asyncpg accepts a 32-char hex UUID; so must the guard.
        assert _is_uuid(VALID.replace("-", "")) is True

    @pytest.mark.parametrize("bad", ["undefined", "", "abc", "123", VALID + "x"])
    def test_rejects_malformed(self, bad: str) -> None:
        assert _is_uuid(bad) is False

    def test_rejects_non_str(self) -> None:
        assert _is_uuid(None) is False
        assert _is_uuid(123) is False


@pytest.mark.asyncio
class TestGuard:
    async def test_valid_uuids_pass(self) -> None:
        app = _app()
        async with await _client(app) as c:
            resp = await c.get(f"/conversations/{VALID}/artifacts/{VALID}/download")
        assert resp.status_code == 200

    async def test_malformed_conversation_id_404(self) -> None:
        app = _app()
        async with await _client(app) as c:
            resp = await c.get(f"/conversations/undefined/artifacts/{VALID}/download")
        assert resp.status_code == 404

    async def test_malformed_artifact_id_404(self) -> None:
        app = _app()
        async with await _client(app) as c:
            resp = await c.get(f"/conversations/{VALID}/artifacts/undefined/download")
        assert resp.status_code == 404

    async def test_non_uuid_param_not_validated(self) -> None:
        # ``token`` is not a UUID param — any value must pass through.
        app = _app()
        async with await _client(app) as c:
            resp = await c.get("/shared/not-a-uuid-token-value")
        assert resp.status_code == 200

    async def test_guard_runs_before_route_dependency(self) -> None:
        # The global guard must fire BEFORE a route-level dep (e.g. the RBAC
        # project-permission check that would itself 500 on a malformed id).
        def _boom() -> None:
            raise HTTPException(status_code=500, detail="route dep ran")

        app = FastAPI(dependencies=[Depends(enforce_uuid_path_params)])

        @app.get("/projects/{project_id}", dependencies=[Depends(_boom)])
        async def _p(project_id: str) -> dict:
            return {"ok": project_id}

        async with await _client(app) as c:
            resp = await c.get("/projects/undefined")
        assert resp.status_code == 404  # guard won; _boom never ran


def _ws_app() -> FastAPI:
    app = FastAPI(dependencies=[Depends(enforce_uuid_path_params)])

    @app.websocket("/ws/tasks/{task_id}")
    async def _ws(websocket: WebSocket, task_id: str) -> None:
        await websocket.accept()
        await websocket.send_json({"task_id": task_id})
        await websocket.close()

    return app


class TestGuardWebSocket:
    def test_ws_handshake_completes_under_global_guard(self) -> None:
        # Regression: a Request-typed guard param raised TypeError at
        # dependency resolution on EVERY ws upgrade (no Request in websocket
        # scope), killing all gateway WebSockets. The handshake must complete.
        client = TestClient(_ws_app())
        with client.websocket_connect(f"/ws/tasks/{VALID}") as ws:
            assert ws.receive_json() == {"task_id": VALID}

    def test_ws_malformed_uuid_closed_4404(self) -> None:
        client = TestClient(_ws_app())
        with (
            pytest.raises(WebSocketDisconnect) as excinfo,
            client.websocket_connect("/ws/tasks/undefined"),
        ):
            pass
        assert excinfo.value.code == 4404
