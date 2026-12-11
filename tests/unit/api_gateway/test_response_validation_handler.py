"""A response the gateway cannot serialise names the field that broke.

On 2026-07-28 a single unserialisable convention turned every request to
``GET /projects/{id}/conventions`` into ``{"detail": "Internal Server Error"}``.
The field path — ``conventions.44.binding_conditions.conditions`` — existed only
inside a traceback in the container log, so finding it meant reading logs by
hand while the endpoint stayed down.

``ResponseValidationError`` is never a client mistake: it means the schema and
the store have drifted apart. Whoever is looking at the failure should be told
where, immediately. The offending value stays out of the response (the payload
it came from may hold another tenant's data) and is truncated in the log.
"""

from __future__ import annotations

import logging

import pytest
from api_gateway.main import _response_validation_handler
from fastapi import FastAPI
from fastapi.exceptions import ResponseValidationError
from httpx import ASGITransport, AsyncClient, Response
from pydantic import BaseModel


class _Item(BaseModel):
    tag: str


class _Envelope(BaseModel):
    items: list[_Item]


def _app() -> FastAPI:
    app = FastAPI()
    app.add_exception_handler(ResponseValidationError, _response_validation_handler)

    @app.get("/drifted", response_model=_Envelope)
    async def _drifted() -> object:
        # What a store returns when it holds a row written by older code.
        return {"items": [{"tag": None}]}

    return app


async def _get() -> Response:
    transport = ASGITransport(app=_app(), raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        return await client.get("/drifted")


@pytest.mark.asyncio
class TestResponseValidationHandler:
    async def test_status_is_still_500(self) -> None:
        """It is a server-side defect — the status must not soften to a 4xx."""
        assert (await _get()).status_code == 500

    async def test_detail_names_the_field_path(self) -> None:
        detail = (await _get()).json()["detail"]
        assert "items.0.tag" in detail

    async def test_detail_does_not_echo_the_value(self) -> None:
        body = (await _get()).text
        assert "Internal Server Error" not in body

    async def test_log_carries_route_and_field(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        with caplog.at_level(logging.ERROR, logger="api_gateway.main"):
            await _get()
        message = caplog.text
        assert "/drifted" in message
        assert "items.0.tag" in message
