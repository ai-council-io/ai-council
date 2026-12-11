"""Health probes, and what each of the three is allowed to claim.

## What readiness does NOT prove

A successful connect to the gRPC port says the listener accepts connections. It
says nothing about graph-service answering, Temporal being reachable, or a review
being able to run. That is deliberate: those failures are downstream of a RUN,
they already surface with their own named reasons, and a readiness probe that
turned a graph outage into "this service is not ready" would take a service that
can still serve `GetReviewState` out of rotation for a fault it does not have.

## Why the gRPC port is the right door

Every caller arrives over gRPC on `settings.grpc_port`; this HTTP surface carries
health and metrics and nothing else. `main()` starts both servers under one
`asyncio.gather`, so HTTP answers from the moment uvicorn binds — before, and
independently of, the gRPC server binding.

Until 2026-09-02 readiness was `return {"status": "ok"}`. A constant cannot report
a failure, so it reported success through that whole window and would have gone on
reporting it had the gRPC bind failed outright. That is the shape the
`a-readiness-verdict-is-produced-by-the-operation-it-vouches-for` MUST names: a
verdict set by a call that cannot see the state it is asked about.

Measured across the tree the same day: ten services check something real, six —
this one among them — answered with a constant. Being in the majority was not the
argument; being unable to say no was.
"""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter

from review_service.config import settings

router = APIRouter(tags=["health"])

#: A connect to a listener on the same host either completes or refuses almost at
#: once; anything slower is a filtered port or a wedged stack. Bounded because a
#: probe that HANGS is worse than one that lies — an orchestrator waiting on it
#: reads the hang as neither ready nor failed.
_CONNECT_TIMEOUT_SECONDS = 2.0


async def readiness_for_port(port: int, host: str = "127.0.0.1") -> dict[str, str]:
    """Whether the gRPC listener accepts a connection.

    Split from the route so the check can be exercised against a real socket in
    both directions — a probe nobody has watched refuse is a claim, not a check.
    """
    writer: asyncio.StreamWriter | None = None
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=_CONNECT_TIMEOUT_SECONDS,
        )
    except (TimeoutError, OSError) as exc:
        # Both arms are the same verdict and different causes, so the cause
        # travels: "refused" sends the reader to the startup log, "timed out"
        # to the network between them and us.
        reason = "timed out" if isinstance(exc, TimeoutError) else str(exc)
        return {
            "status": "error",
            "detail": f"the gRPC listener on port {port} is not accepting "
                      f"connections: {reason}",
        }
    finally:
        if writer is not None:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
    return {"status": "ok"}


@router.get("/health/live")
async def liveness() -> dict[str, str]:
    """Liveness probe — the process is running.

    Deliberately a constant. Liveness asks whether the PROCESS should be
    restarted; tying it to the gRPC port would make a slow bind look like a hung
    process and restart a service that was starting normally.
    """
    return {"status": "ok"}


@router.get("/health/ready")
async def readiness() -> dict[str, str]:
    """Readiness probe — can a caller reach this service the way callers do."""
    return await readiness_for_port(settings.grpc_port)


@router.get("/health/startup")
async def startup() -> dict[str, str]:
    """Startup probe — initialization complete.

    Same question as readiness while this service has no initialisation of its
    own to wait on: the stub, the judge and the servicer are all constructed
    before either server starts, so "started" and "reachable" coincide. Kept as
    its own route because an orchestrator treats the two differently, and split
    here rather than aliased so that giving startup a longer budget later is a
    one-line change instead of a refactor.
    """
    return await readiness_for_port(settings.grpc_port)
