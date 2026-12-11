"""A stand-in for the MCP server's gateway client that cannot answer by accident.

**What it does NOT do.** It guards the client's METHODS and nothing else: a road
that reads an attribute rather than calling a method still gets a mock, and the
refusal fires when a method is CALLED, so a road that never reaches the call
passes whatever it would have asked for. It proves what a road DOES ask, never
what it SHOULD ask. And a method the real client loses makes a declared answer
fail loudly here — the right direction, but it is a failure in the double, not in
the road.

## Why a bare ``AsyncMock`` is not a weaker double but a different one

Measured 2026-09-08:

    client = AsyncMock()
    payload = await client.find_similar_knowledge(...)   # -> AsyncMock, NOT a dict
    payload.get("results", [])                           # -> coroutine, and TRUTHY

A child of an ``AsyncMock`` is an ``AsyncMock``, and so is the value it resolves
to. So the payload's every ``.get()`` answers with a live coroutine: the road
reads "the key is present and non-empty" for every key it asks about, and the
coroutine is never awaited. That is where all seven producer sites in
``tests/unit/test_mcp_server`` + ``tests/unit/test_mcp`` came from — they are
``.get()`` lines, not call lines, which is why stubbing the METHOD that was
noticed never reached the class.

Where such a value is then stringified the result is not a crash but plausible
data: ``_observed_branch`` turned one into the branch NAME
``'<coroutine object AsyncMockMixin._execute_mock_call at 0x…>'`` — non-empty, so
the tests ran the road opposite to the one they were written for.

## What this gives instead

Each named answer is returned as itself — a REAL dict, list or string — so
``.get()`` downstream is a real dict method. Every other method of
``AsyncHTTPClient`` refuses BY NAME.

The refusal is a ``BaseException`` on purpose. Three of the seven sites sit inside
``try: ... except Exception: pass`` best-effort blocks, which is precisely where
this class hides: an ``AssertionError`` there would be swallowed and the test
would take the degraded road in silence, which is the defect wearing the fix's
clothes. That posture is the majority one — 24 ``except Exception`` sites across
13 mcp-server modules.

## Where the exception class buys nothing, and what stands in for it

``asyncio.gather(..., return_exceptions=True)`` captures a ``BaseException`` as a
VALUE. So on the repo's recurring idiom — gather, then ``isinstance(result,
BaseException)``, then log and continue with ``[]`` — a wider class is not a
stronger refusal but a more certain capture, and the caller reads honest emptiness.
Found by `ai-council-4f`, who also found the shape of the answer: the project has
already solved this once, in ``rag_service.enforcement.gather_sections``, which
returns ``(sections, degraded)`` so a failure travels as its own marker instead of
as an absence.

Measured here 2026-09-08: mcp-server has exactly ONE such site,
``gateway_client.get_reflection_context`` (``:960``), and it is itself a method of
``AsyncHTTPClient`` — so this double refuses it BY NAME before its body can run,
and the blind spot is unreachable on every road these two directories drive. That
is an accident of where the gather happens to live, not a property anybody chose,
and moving it into a tool would open the hole silently.

So the refusal also travels on a road of its own: every refusal is recorded on a
module-level ledger BEFORE it is raised, and ``undeclared_gateway_calls_are_failures``
— autouse in both directories' ``conftest`` — fails the test at teardown if the
ledger is not empty. A road that swallows the exception cannot swallow the record.
A test that means to provoke a refusal says so with
``@pytest.mark.expects_undeclared_gateway_call`` and asserts the ledger itself.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import AsyncMock

import pytest
from mcp_server.gateway_client import AsyncHTTPClient

__all__ = [
    "UndeclaredGatewayCall",
    "gateway_double",
    "refusals_recorded",
    "undeclared_gateway_calls_are_failures",
]

#: Every refusal this module has raised since the running test began. Module-level
#: rather than attached to the client, because the point is to survive a road that
#: never lets the client's own object reach the assertion — and the autouse fixture
#: below clears it per test, so nothing leaks between them.
_REFUSALS: list[str] = []


def refusals_recorded() -> tuple[str, ...]:
    """What the double refused during this test, swallowed by the road or not."""
    return tuple(_REFUSALS)


class UndeclaredGatewayCall(BaseException):
    """A road asked the gateway something the test did not answer.

    Deliberately NOT an ``Exception``: the call sites this guards are wrapped in
    ``except Exception``, so an ordinary error would be absorbed by the very
    best-effort handling that makes the class invisible.
    """


def _refusal(name: str) -> Any:
    def refuse(*_args: object, **_kwargs: object) -> Any:
        # Recorded BEFORE the raise: this is the half that survives a caller which
        # captures the exception as a value and answers with an empty list.
        _REFUSALS.append(name)
        raise UndeclaredGatewayCall(
            f"the road called gateway.{name}(), which this test did not answer; "
            f"declare it — gateway_double({name}=...) — with the value the real "
            f"gateway returns. A bare AsyncMock would have answered it with a "
            f"truthy coroutine instead, which is the defect this double exists "
            f"to make impossible."
        )

    return refuse


def gateway_double(**answers: object) -> AsyncMock:
    """A gateway client answering exactly *answers* and refusing everything else.

    Each value is returned AS ITSELF from the awaited call, so a payload built
    here is a real dict and its ``.get()`` is a real dict method. Pass an
    exception instance to make a method fail — a best-effort road's degraded
    branch has to be asked for, not inherited from a mock that answers anything.
    """
    client = AsyncMock(spec=AsyncHTTPClient)
    for name in dir(AsyncHTTPClient):
        if name.startswith("_") or name in answers:
            continue
        attr = getattr(AsyncHTTPClient, name, None)
        if callable(attr):
            getattr(client, name).side_effect = _refusal(name)
    for name, value in answers.items():
        method = getattr(client, name)          # AttributeError here = a typo,
        if isinstance(value, BaseException):    # caught by the spec, not by us
            method.side_effect = value
        else:
            method.return_value = value
    return client


@pytest.fixture(autouse=True)
def undeclared_gateway_calls_are_failures(
    request: pytest.FixtureRequest,
) -> Iterator[None]:
    """Fail a test whose road asked the gateway something it did not answer.

    The refusal itself may never arrive: a caller using
    ``gather(..., return_exceptions=True)`` captures it as a value and continues
    with an empty list, which is indistinguishable from an honest empty answer.
    The ledger does not travel through the code under test, so it says so anyway.

    Opt out with ``@pytest.mark.expects_undeclared_gateway_call`` when provoking a
    refusal IS the subject; such a test should assert ``refusals_recorded()``
    itself rather than merely being excused.
    """
    _REFUSALS.clear()
    yield
    recorded = tuple(_REFUSALS)
    _REFUSALS.clear()
    if recorded and not request.node.get_closest_marker(
        "expects_undeclared_gateway_call"
    ):
        pytest.fail(
            "the road called gateway methods this test did not answer: "
            f"{', '.join(sorted(set(recorded)))}. The refusal was raised and then "
            "absorbed on the way out — a best-effort handler, or a "
            "gather(return_exceptions=True) that turned it into an empty list. "
            "Declare each one with gateway_double(<name>=...), or mark the test "
            "expects_undeclared_gateway_call if provoking it is the point."
        )
