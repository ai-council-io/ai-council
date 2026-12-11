"""A gateway refusal exactly as the gateway sends it — built by the gateway's own code.

A test that writes the refusal body by hand writes the author's belief about it. That belief was
wrong on 2026-09-23: the refusal fixtures here carried ``detail`` as a sentence, while the route
that refuses a taken convention name answers through ``graph_json_write`` → ``grpc_error_to_http``,
whose ``detail`` is ``{"error": <code>, "message": <sentence>}``. The MCP hop rendered the Python
repr of that dict to the agent, and every unit test stayed green; the live stand showed it. So the
body is produced here by running the producer and FastAPI's own serialisation of what it raises.
"""

from __future__ import annotations

import httpx
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.grpc_retry import graph_json_write
from fastapi import FastAPI
from grpclib.const import Status
from grpclib.exceptions import GRPCError

#: How a gateway road renders a refused gRPC call. ``structured`` is the mutation helper every
#: convention and knowledge write goes through; ``text`` is the string rendering other routes and
#: the app-wide ``GRPCError`` handler use.
RENDERINGS = ("structured", "text")


async def _refused_write(status: Status, sentence: str) -> object:
    async def failing_call() -> object:
        raise GRPCError(status, sentence)

    return await graph_json_write(failing_call(), what="Convention")


async def gateway_refusal(
    status: Status, sentence: str, *, rendering: str = "structured",
) -> httpx.HTTPStatusError:
    """The ``HTTPStatusError`` an MCP tool meets when the gateway refuses with ``status``."""
    app = FastAPI()

    @app.post("/api/v1/projects/p/conventions", response_model=None)
    async def refuse() -> object:
        if rendering == "text":
            raise grpc_error_to_http_text(GRPCError(status, sentence))
        return await _refused_write(status, sentence)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://api-gateway",
    ) as client:
        response = await client.post("/api/v1/projects/p/conventions", json={})
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        return exc
    msg = f"the gateway answered {response.status_code} for a refused {status.name}"
    raise AssertionError(msg)


__all__ = ["RENDERINGS", "gateway_refusal"]
