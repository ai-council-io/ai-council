"""A token minted for a known-answer run reads blind on every call its request makes (ADR-195,
R-KR-20).

The api-gateway is where the claim becomes the posture: it reads ``blind_reading`` off the token
with the shared decoder and serves the whole request inside ``reading_blind``. Pinned here behind
the real middleware: the route sees the posture, a gRPC call it makes through ``create_channel``
reaches a real server with it, and an ordinary token — the control — reads as usual.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import MagicMock, patch

import jwt
import pytest
from ai_council_shared.blind_reading import is_blind_reading
from ai_council_shared.grpc_client import create_channel
from ai_council_shared.grpc_server import serve_grpc
from api_gateway.middleware.auth import AuthMiddleware
from fastapi import FastAPI, Request
from grpclib.const import Cardinality, Handler
from grpclib.health.v1.health_grpc import HealthStub
from grpclib.health.v1.health_pb2 import HealthCheckRequest, HealthCheckResponse
from httpx import ASGITransport, AsyncClient

from tests.free_port import free_port

pytestmark = pytest.mark.requirement("R-KR-20")

JWT_SECRET = "test-secret-key-for-unit-tests-32bytes!"
_METHOD = "/grpc.health.v1.Health/Check"


def _token(**claims: object) -> str:
    now = int(time.time())
    payload: dict[str, object] = {
        "sub": "owner-1", "type": "session", "role": "user", "company_id": "c-1",
        "iat": now, "exp": now + 600, **claims,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def _blind() -> str:
    """A fresh blind-reader token per call.

    Minted when USED, never at import: these tokens live ten minutes, and pytest imports every
    module at collection, so a module-level constant is already minutes old when a long
    neighbouring suite finishes — the whole file then answers 401
    (`knowledge/note/e3bd168bdcd44c63b8351f1ee3a91669`).
    """
    return _token(
        read_only=True, reads_branch="main", job="knowledge_review", blind_reading=True,
    )


def _reviewer() -> str:
    """The reviewer's ordinary token, minted at the moment of use for the same reason."""
    return _token(read_only=True, reads_branch="main", job="knowledge_review")


class _Service:
    """Answers SERVING when its handler reads blind."""

    async def _check(self, stream: Any) -> None:  # noqa: ANN401 — grpclib's server stream
        await stream.recv_message()
        status = HealthCheckResponse.SERVING if is_blind_reading() else HealthCheckResponse.NOT_SERVING
        await stream.send_message(HealthCheckResponse(status=status))

    def __mapping__(self) -> dict[str, Handler]:
        return {
            _METHOD: Handler(self._check, Cardinality.UNARY_UNARY, HealthCheckRequest, HealthCheckResponse),
        }


@contextlib.asynccontextmanager
async def _serving() -> AsyncIterator[int]:
    port = free_port()
    task = asyncio.create_task(serve_grpc([_Service()], host="127.0.0.1", port=port))
    for _ in range(100):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.02)
            continue
        writer.close()
        break
    try:
        yield port
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def _app(port: int) -> FastAPI:
    app = FastAPI()
    app.add_middleware(AuthMiddleware)

    async def _read(request: Request) -> dict[str, Any]:
        channel = create_channel(f"127.0.0.1:{port}")
        try:
            reply = await HealthStub(channel).Check(HealthCheckRequest(), timeout=5)
        finally:
            channel.close()
        return {
            "claim": request.state.blind_reading,
            "route": is_blind_reading(),
            "service": reply.status == HealthCheckResponse.SERVING,
        }

    app.add_api_route("/api/v1/projects/p-1/knowledge", _read, methods=["GET"])
    app.state.grpc_pool = MagicMock()
    return app


async def _read_as(token: str) -> dict[str, Any]:
    with patch("api_gateway.middleware.auth.settings") as settings:
        settings.jwt_secret = JWT_SECRET
        settings.jwt_algorithm = "HS256"
        async with _serving() as port:
            transport = ASGITransport(app=_app(port))
            async with AsyncClient(transport=transport, base_url="http://t") as client:
                response = await client.get(
                    "/api/v1/projects/p-1/knowledge", headers={"Authorization": f"Bearer {token}"},
                )
    assert response.status_code == 200, response.text
    return response.json()


async def test_a_blind_token_reads_blind_in_its_route_and_on_the_service_it_calls() -> None:
    assert await _read_as(_blind()) == {"claim": True, "route": True, "service": True}
    assert is_blind_reading() is False


async def test_the_reviewer_s_ordinary_token_reads_as_usual() -> None:
    assert await _read_as(_reviewer()) == {"claim": False, "route": False, "service": False}
