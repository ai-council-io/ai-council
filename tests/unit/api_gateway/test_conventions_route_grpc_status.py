"""The conventions routes must not launder a caller-fault status into a 500.

`_graph_call` / `_graph_read` caught `Exception` and answered
`500 "Internal server error"` for every gRPC status — so a caller who sent a
bad `audience` was told the server was broken, in the one shape that invites a
retry and carries none of the sentence graph-service had already written.

The shared mapper (`api_gateway.grpc_errors`) has existed since 2026-05-01;
these routes simply never adopted it. That is worth stating, because the same
blanket 500 stands in 19 other route modules, and the fix there is adoption
rather than a third status table — `routes/conversations.py` already hand-rolled
a second one.
"""
from __future__ import annotations

from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from api_gateway.routes.conventions import _graph_call, _graph_read
from fastapi import HTTPException
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus


async def _raises(exc: BaseException) -> Any:  # noqa: ANN401 — stands in for any RPC
    raise exc


@pytest.mark.asyncio
async def test_a_bad_audience_reaches_the_caller_as_400_with_the_reason() -> None:
    """The discriminating input: the domain refuses an unknown audience rather
    than coercing it, so this is a real status the servicer now raises."""
    message = "audience must be one of authoring, review, both; got 'reviewer'"
    with pytest.raises(HTTPException) as caught:
        await _graph_call(
            cast("Any", None), _raises(GRPCError(GRPCStatus.INVALID_ARGUMENT, message)),
        )
    assert caught.value.status_code == 400
    detail = cast("dict[str, object]", caught.value.detail)
    assert detail["message"] == message


@pytest.mark.asyncio
async def test_a_missing_convention_is_404_not_500() -> None:
    with pytest.raises(HTTPException) as caught:
        await _graph_call(
            cast("Any", None), _raises(GRPCError(GRPCStatus.NOT_FOUND, "no such convention")),
        )
    assert caught.value.status_code == 404


@pytest.mark.asyncio
async def test_the_read_path_maps_too() -> None:
    """`_graph_read` retries and then falls through to the same handling; a fix
    applied to only one of the two leaves half the surface laundering."""
    factory = AsyncMock(side_effect=GRPCError(GRPCStatus.INVALID_ARGUMENT, "bad filter"))
    with pytest.raises(HTTPException) as caught:
        await _graph_read(factory)
    assert caught.value.status_code == 400


@pytest.mark.asyncio
async def test_a_genuine_internal_failure_is_still_ours() -> None:
    """The positive control. A non-gRPC crash must keep reaching the branch that
    logs a traceback and reports 500 — a mapper that swallowed it would hide
    exactly what the 500 exists to surface."""
    with pytest.raises(HTTPException) as caught:
        await _graph_call(cast("Any", None), _raises(TypeError("boom")))
    assert caught.value.status_code == 500
