"""Readiness must be able to say no, and it must be about the gRPC port.

The probe this replaces was `return {"status": "ok"}` — a constant, which is the
exact grep-signature the `a-readiness-verdict-is-produced-by-the-operation-it-
vouches-for` MUST names: *a verdict field named ready set from a call that cannot
401, cannot 403, and cannot see the state it is asked about.*

## Why the gRPC port, and not HTTP, the graph, or Temporal

Every caller of this service arrives over gRPC on `settings.grpc_port`; the HTTP
surface carries health and metrics and nothing else. So "the door callers use" is
the gRPC listener, and that is the only thing readiness is allowed to speak for.

`main()` starts both servers under one `asyncio.gather`, so HTTP answers from the
moment uvicorn binds — before, and independently of, the gRPC server binding. A
constant therefore reported `ok` throughout that window, and would have gone on
reporting it had the gRPC bind failed outright.

## What this verdict does NOT claim, stated where it is read

A TCP connect proves the listener accepts connections. It does not prove
graph-service answers, that Temporal is reachable, or that a review would
succeed — and it deliberately does not try. Those are downstream of a run, they
fail with their own named reasons, and a readiness probe that turned a graph
outage into "this service is not ready" would take out of rotation a service that
can still serve `GetReviewState` for a fault it does not have.

That is rule 4 of the convention: say the smaller true thing rather than the
larger useful one.
"""

from __future__ import annotations

import asyncio

import pytest
from review_service import health


async def _listener() -> tuple[asyncio.AbstractServer, int]:
    """A real socket, because the subject is whether a real connect succeeds."""

    async def _handle(_r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        w.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


@pytest.mark.asyncio
async def test_a_closed_grpc_port_is_reported_as_not_ready() -> None:
    """The discriminating case, and the one a constant could never produce.

    A port nobody listens on is exactly the startup window and exactly the
    bind-failure case. This assertion passing against the old implementation
    would mean it measures nothing.
    """
    server, port = await _listener()
    server.close()
    await server.wait_closed()

    answer = await health.readiness_for_port(port)

    assert answer["status"] == "error"
    assert "grpc" in answer["detail"].lower(), (
        "the reason must name the door that is shut; a bare 'not ready' sends "
        "the reader to the wrong half of the service"
    )


@pytest.mark.asyncio
async def test_an_open_grpc_port_is_ready() -> None:
    """The positive control.

    Without it an implementation that always errors satisfies the case above and
    takes the service permanently out of rotation — the false red the convention
    warns is the price of curing a false green carelessly.
    """
    server, port = await _listener()
    try:
        answer = await health.readiness_for_port(port)
    finally:
        server.close()
        await server.wait_closed()

    assert answer == {"status": "ok"}


@pytest.mark.asyncio
async def test_liveness_stays_a_constant_and_that_is_correct() -> None:
    """Liveness answers a different question, and conflating them is a defect.

    Liveness asks whether the PROCESS should be restarted. Tying it to the gRPC
    port would make a slow bind look like a hung process and restart a service
    that was starting normally.
    """
    assert await health.liveness() == {"status": "ok"}


@pytest.mark.asyncio
async def test_a_connect_that_never_answers_is_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A readiness probe that blocks is worse than one that lies.

    An orchestrator waiting on a hung probe reads the hang as neither ready nor
    failed. The property is that the probe is BOUNDED, and it is asserted by
    making the connect hang — not by naming an address and hoping the network
    behaves.

    **The first version of this test did name one** (`192.0.2.1:9`, RFC 5737
    TEST-NET-1, chosen because it should be unroutable) and it came back `ok`:
    something on this machine ACCEPTS that connection. The test was measuring the
    network rather than the code, and it happened to fail here — on a machine
    where it passed, it would have proved nothing while looking rigorous.
    """
    async def _never_answers(*_a: object, **_k: object) -> object:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    monkeypatch.setattr(health.asyncio, "open_connection", _never_answers)

    answer = await asyncio.wait_for(health.readiness_for_port(50064), timeout=10.0)

    assert answer["status"] == "error"
    assert "timed out" in answer["detail"]


@pytest.mark.asyncio
async def test_the_route_asks_about_its_own_configured_port() -> None:
    """The wiring, which the helper tests cannot see.

    A correct helper reached with the wrong port probes somebody else's door —
    the adjacent-check failure this convention is about, one layer in.
    """
    from review_service.config import settings

    seen: list[tuple[int, str]] = []

    async def _spy(port: int, host: str = "127.0.0.1") -> dict[str, str]:
        seen.append((port, host))
        return {"status": "ok"}

    original = health.readiness_for_port
    health.readiness_for_port = _spy  # type: ignore[assignment]
    try:
        await health.readiness()
    finally:
        health.readiness_for_port = original  # type: ignore[assignment]

    assert seen == [(settings.grpc_port, "127.0.0.1")]
