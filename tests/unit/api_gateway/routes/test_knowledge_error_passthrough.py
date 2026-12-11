"""A rejected knowledge write must keep its message all the way to the client.

``_graph_call`` used to funnel everything that was not a ``RuntimeError`` into
``500 Internal server error``. ``GRPCError`` is a plain ``Exception``, so a
graph-service rejection — "line 46 of your diagram will not parse, here is how
to write it" — arrived as a generic 500 and the reason was gone. The regression
is invisible from the outside (the write still fails, just uselessly), which is
exactly why it is pinned here.
"""

from __future__ import annotations

import json
from typing import cast

import pytest
from api_gateway.routes.knowledge import _graph_call
from fastapi import HTTPException
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

REPORT = "Mermaid syntax error — the entry was NOT stored.\n\n  line 46, column 24:"


class _Resp:
    def __init__(self, payload: dict[str, object]) -> None:
        self.json_payload = json.dumps(payload)


async def _ok() -> _Resp:
    return _Resp({"fqn": "p::knowledge/diagram/1"})


async def _rejected() -> _Resp:
    raise GRPCError(GRPCStatus.INVALID_ARGUMENT, REPORT)


async def _exploded() -> _Resp:
    raise ValueError("something genuinely broke")


class TestGraphCall:
    async def test_a_rejection_reaches_the_client_as_400_with_its_message(self) -> None:
        with pytest.raises(HTTPException) as exc:
            await _graph_call(None, _rejected())  # type: ignore[arg-type]

        assert exc.value.status_code == 400
        detail = cast("dict[str, str]", exc.value.detail)
        assert detail["message"] == REPORT

    async def test_a_real_fault_is_still_a_500(self) -> None:
        with pytest.raises(HTTPException) as exc:
            await _graph_call(None, _exploded())  # type: ignore[arg-type]

        assert exc.value.status_code == 500

    async def test_a_successful_call_is_untouched(self) -> None:
        result = await _graph_call(None, _ok())  # type: ignore[arg-type]

        assert result == {"fqn": "p::knowledge/diagram/1"}
