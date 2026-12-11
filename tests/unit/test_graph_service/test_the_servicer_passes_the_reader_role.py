"""The hop between the wire and the producer, on the input where it discriminates.

`get_conventions_for_path` accepted an `audiences` parameter and had no caller
that could set it: the request message carried no field, so the servicer had
nothing to pass and every delivery answered with the authoring rulebook. The
producer's own gate recorded exactly this trap — its M4 mutation (accept the
parameter and throw it away) was green on every test but one, because with the
DEFAULT a producer that reads the parameter and one that ignores it are
byte-identical.

So the discriminating input here is a request that ASKS, and the assertion is on
what reached the domain — not on what came back.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import ConventionsForPathRequest
from graph_service.domain import conventions
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError


def _servicer() -> GraphServiceImpl:
    servicer = GraphServiceImpl(repository=MagicMock())
    return servicer


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Records what actually reached the producer."""
    calls: list[dict[str, Any]] = []

    async def _spy(*args: object, **kwargs: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        calls.append(kwargs)
        return []

    monkeypatch.setattr(conventions, "get_conventions_for_path", _spy)
    return calls


@pytest.mark.asyncio
async def test_a_review_reader_reaches_the_producer_as_the_review_set(
    delivered: list[dict[str, Any]],
) -> None:
    """The input the default cannot express."""
    await _servicer().get_conventions_for_path(ConventionsForPathRequest(
        project_id="p", file_path="a.py", reader_audience="review",
    ))

    assert delivered[0]["audiences"] == conventions.REVIEW_DELIVERY_AUDIENCES


@pytest.mark.asyncio
async def test_a_caller_that_says_nothing_still_gets_the_authoring_set(
    delivered: list[dict[str, Any]],
) -> None:
    """Every caller predating the field, unchanged to the letter."""
    await _servicer().get_conventions_for_path(ConventionsForPathRequest(
        project_id="p", file_path="a.py",
    ))

    assert delivered[0]["audiences"] == conventions.AUTHORING_DELIVERY_AUDIENCES


@pytest.mark.asyncio
async def test_an_unknown_role_is_the_callers_fault_and_reads_nothing(
    delivered: list[dict[str, Any]],
) -> None:
    """Refused BEFORE the read, and as INVALID_ARGUMENT.

    Left bare, a ValueError reaches the wire as UNKNOWN, which the gateway reads
    as "upstream is broken" — a status that invites a retry nothing will change
    the outcome of. And the refusal has to come first: a read that ran and then
    raised would have spent the round trip to answer a question nobody can use.
    """
    with pytest.raises(GRPCError) as caught:
        await _servicer().get_conventions_for_path(ConventionsForPathRequest(
            project_id="p", file_path="a.py", reader_audience="both",
        ))

    assert caught.value.status.name == "INVALID_ARGUMENT"
    assert "not who a reader is" in (caught.value.message or "")
    assert delivered == [], "the producer was asked a question the caller got wrong"


@pytest.mark.asyncio
async def test_the_context_rpc_refuses_a_role_it_does_not_serve() -> None:
    """The shared message, and the omission made loud.

    `GetContextForPath` takes the same request type, so `reader_audience` is
    expressible on it — and `context.get_context_for_path` asks for the authoring
    audiences unconditionally, because it IS the Read/Edit hooks' channel. A
    review runner sending "review" would get the authoring rulebook back with
    nothing saying so: the "field exists and is unused" shape this project has
    already paid for once, when `check_freshness` held a `branch` it never
    passed.
    """
    with pytest.raises(GRPCError) as caught:
        await _servicer().get_context_for_path(ConventionsForPathRequest(
            project_id="p", file_path="a.py", reader_audience="review",
        ))

    assert caught.value.status.name == "INVALID_ARGUMENT"
    assert "GetContextForPath serves the authoring channel" in (
        caught.value.message or "")


@pytest.mark.asyncio
async def test_the_context_rpc_is_unaffected_when_nobody_asks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The positive control for the refusal above.

    Without it a refusal that fired on every call would satisfy the test above
    and would have silently broken the hooks' channel — the one surface that
    reads this RPC on every Read and every Edit.
    """
    from graph_service.domain import context as context_domain

    monkeypatch.setattr(
        context_domain, "get_context_for_path", AsyncMock(return_value={}))

    response = await _servicer().get_context_for_path(ConventionsForPathRequest(
        project_id="p", file_path="a.py",
    ))

    assert response.json_payload == "{}"
