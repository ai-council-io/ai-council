"""Utilities for running a grpclib server alongside FastAPI/uvicorn."""
from __future__ import annotations

import functools
import gc
import logging
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from grpclib.const import Handler
from grpclib.server import Server

from ai_council_shared.blind_reading import blind_in_metadata, reading_blind
from ai_council_shared.rpc_tracing import trace_handler

if TYPE_CHECKING:
    from grpclib import GRPCError

logger = logging.getLogger(__name__)

#: Translates a service-specific exception into the gRPC status that describes
#: it. Returns ``None`` for anything it does not recognise, leaving the
#: exception to propagate untouched.
ExceptionMapper = Callable[[BaseException], "GRPCError | None"]


def _wrap_handler(func: Callable[..., Any], mapper: ExceptionMapper) -> Callable[..., Any]:
    @functools.wraps(func)
    async def wrapper(stream: Any) -> Any:  # noqa: ANN401 — grpclib passes its own stream type
        try:
            return await func(stream)
        except Exception as exc:
            mapped = mapper(exc)
            if mapped is None:
                raise
            raise mapped from exc

    return wrapper


class _MappedService:
    """A betterproto service whose handlers translate known failures.

    grpclib turns any exception that is not a :class:`GRPCError` into
    ``UNKNOWN: Internal Server Error`` — a status that says nothing and a
    message that says less. Every caller downstream then classifies blind: a
    Neo4j deadlock (worth an immediate replay) and a transaction that exceeded
    the memory pool (never worth replaying unchanged) arrive identically, and
    the operator reading a failed job sees neither cause.

    Mapping belongs here rather than in each RPC: a service has dozens of them,
    they all reach the same store, and a rule enforced per-method is a rule
    that lapses on the next method someone adds.
    """

    def __init__(self, service: Any, mapper: ExceptionMapper) -> None:  # noqa: ANN401 — any betterproto ServiceBase
        self._service = service
        self._mapper = mapper

    def __mapping__(self) -> dict[str, Handler]:
        return {
            name: handler._replace(func=_wrap_handler(handler.func, self._mapper))
            for name, handler in self._service.__mapping__().items()
        }


class _TracedService:
    """A service whose every handler runs inside a server span that continues the caller's trace.

    Applied OUTSIDE :class:`_MappedService`, so the span records the status the caller actually
    receives: inside the mapper it would see the raw driver exception and report ``UNKNOWN`` for a
    failure the mapper had already named.
    """

    def __init__(self, service: Any) -> None:  # noqa: ANN401 — any betterproto ServiceBase
        self._service = service

    def __mapping__(self) -> dict[str, Handler]:
        return {
            name: handler._replace(func=trace_handler(name, handler.func))
            for name, handler in self._service.__mapping__().items()
        }


class _PosturedService:
    """A service whose every handler reads with the posture its caller sent (``blind_reading``).

    The far half of ``create_channel``'s: the caller's posture arrives as metadata, the handler runs
    inside it, and every call the handler makes onward carries it again. Restored per request and
    reset after it, so one request's posture never reaches the next.
    """

    def __init__(self, service: Any) -> None:  # noqa: ANN401 — any betterproto ServiceBase
        self._service = service

    def __mapping__(self) -> dict[str, Handler]:
        return {
            name: handler._replace(func=_postured(handler.func))
            for name, handler in self._service.__mapping__().items()
        }


def _postured(func: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(func)
    async def postured(stream: Any) -> Any:  # noqa: ANN401 — grpclib passes its own stream type
        with reading_blind(blind_in_metadata(stream.metadata)):
            return await func(stream)

    return postured


def _freeze_the_start() -> int:
    """Move every object the start created into the collector's permanent generation (ADR-190).

    A full collection walks every object the collector tracks, and nothing yields while it runs:
    the event loop that serves every RPC of the service stops for its duration. A service's start
    leaves ~180 000 such objects that live as long as the process — modules, proto classes, the
    driver. Measured 2026-09-30 in a process serving graph-service's servicer while an analysis
    wrote: the longest step of its loop was one full collection, 96–205 ms. Frozen, they are no
    longer walked; a full collection walks only what was created since.

    What this does NOT do: free a cycle among the frozen objects — refcounting still frees
    everything else, and the start's cycles are the process's own structures. Objects created
    after the server started (lazy imports, caches) are collected as before. Returns how many
    objects are frozen.
    """
    gc.freeze()
    return gc.get_freeze_count()


async def serve_grpc(
    services: Sequence[Any],
    host: str = "0.0.0.0",
    port: int = 50051,
    exception_mapper: ExceptionMapper | None = None,
) -> None:
    """Start a grpclib Server with the given services.

    Every RPC of every service runs inside a server span (``rpc_tracing.trace_handler``) and with
    the reading posture its caller sent (``blind_reading``) — this function is where every gRPC
    service in the repository starts, so none can be left out of either.

    Args:
        services: List of *ServiceBase instances (betterproto).
        host: Address to listen on.
        port: gRPC port.
        exception_mapper: Optional translator from a service-specific
            exception to a :class:`GRPCError`. Applied to every RPC of every
            service; exceptions it does not recognise (and ``GRPCError``\\ s
            raised deliberately by a handler) propagate unchanged.
    """
    handlers: list[Any] = list(services)
    if exception_mapper is not None:
        handlers = [_MappedService(svc, exception_mapper) for svc in handlers]
    handlers = [_PosturedService(_TracedService(svc)) for svc in handlers]
    server = Server(handlers)
    await server.start(host, port)
    frozen = _freeze_the_start()
    logger.info(
        "gRPC server started on %s:%d (%d startup objects frozen out of garbage collection)",
        host, port, frozen,
    )
    try:
        await server.wait_closed()
    finally:
        server.close()
        await server.wait_closed()
