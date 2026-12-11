"""The caller's ``X-AI-Council-Peer-Wait`` reaches the pool's proxy as the allowance it may wait.

The proxy reads the allowance from ``PEER_WAIT_S``; ``PeerWaitMiddleware`` is the one writer. A
caller that sends nothing — the UI, a hook — gets 0, which is the behaviour from before the header
existed. WebSocket upgrades pass through untouched (the convention on global middleware).
"""

from __future__ import annotations

import pytest
from ai_council_shared.peer_wait import MAX_PEER_WAIT_S, PEER_WAIT_HEADER, parse_peer_wait
from api_gateway import main
from api_gateway.extension import GatewayExtension
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.middleware.auth import AuthMiddleware
from api_gateway.middleware.peer_wait import PEER_WAIT_S, PeerWaitMiddleware
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient


def _app() -> FastAPI:
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)

    @app.get("/allowance")
    async def allowance() -> dict[str, float]:
        return {"seconds": PEER_WAIT_S.get()}

    @app.websocket("/ws/echo")
    async def echo(ws: WebSocket) -> None:
        await ws.accept()
        await ws.send_json({"seconds": PEER_WAIT_S.get()})
        await ws.close()

    app.add_middleware(PeerWaitMiddleware)
    return app


@pytest.mark.parametrize(
    ("sent", "seen"),
    [
        (None, 0.0),
        ("20", 20.0),
        ("2.5", 2.5),
        (str(MAX_PEER_WAIT_S * 10), MAX_PEER_WAIT_S),
        ("-3", 0.0),
        ("soon", 0.0),
        ("nan", 0.0),
        ("inf", 0.0),
    ],
)
def test_the_route_sees_what_the_caller_declared(sent: str | None, seen: float) -> None:
    headers = {PEER_WAIT_HEADER: sent} if sent is not None else {}
    answer = TestClient(_app()).get("/allowance", headers=headers)
    assert answer.status_code == 200
    assert answer.json() == {"seconds": seen}


def test_the_allowance_does_not_outlive_its_request() -> None:
    client = TestClient(_app())
    assert client.get("/allowance", headers={PEER_WAIT_HEADER: "20"}).json() == {"seconds": 20.0}
    assert client.get("/allowance").json() == {"seconds": 0.0}


def test_a_websocket_upgrade_passes_through() -> None:
    with TestClient(_app()).websocket_connect("/ws/echo", headers={PEER_WAIT_HEADER: "20"}) as ws:
        assert ws.receive_json() == {"seconds": 0.0}


def test_the_gateway_installs_it() -> None:
    order: list[object] = [entry.cls for entry in main.create_app(GatewayExtension()).user_middleware]
    assert PeerWaitMiddleware in order
    # Inside authentication: a request refused at the door never reaches a peer to wait for.
    assert order.index(AuthMiddleware) < order.index(PeerWaitMiddleware)


def test_parse_is_total() -> None:
    assert parse_peer_wait(None) == 0.0
    assert parse_peer_wait("") == 0.0
    assert parse_peer_wait(" 7 ") == 7.0
