"""Bounded retry helper for idempotent gRPC reads.

Background
----------
After the post-mortem 2026-05-01 (ADR-023) the gateway's stub proxy
self-heals its underlying channel on transport failure: the *next*
RPC call rebuilds it, but the call that *triggered* the rebuild
still surfaces the original transport error to the route. For
idempotent reads (UI polling, auth-middleware token validation) we
can absorb that one-shot failure with a tiny retry.

What it does not cover: a peer that is restarting. A call refused at the
connection, or to a name that does not resolve, is not repeated here —
half a second of retries does not outlast a restart, and an unresolvable
name costs the resolver's timeout per attempt. The proxy waits those out,
for any route, when the caller declares it will wait
(``ai_council_shared.peer_wait``; measurements: defect b1646087).

Constraints
-----------
* Reads only. At-least-once retries on writes (POST/PATCH/DELETE)
  are unsafe without idempotency keys — that's a larger design
  problem deliberately not solved here.
* Retry only on **transient** signals:
  :func:`ai_council_shared.grpc_client.is_upstream_fault_or_connection_error`.
  In particular UNAUTHENTICATED, PERMISSION_DENIED, NOT_FOUND, and
  INVALID_ARGUMENT must not be retried — that would mask real bad-
  credential or bad-input cases as transient blips.
* Bounded total wait: 3 attempts, 0.05 s → 0.5 s exponential.
  A poll-every-second UI tolerates ~150 ms of grace on a single
  request before the user notices any latency.
"""
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any, TypeVar

from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error, never_sent
from grpclib import GRPCError
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from api_gateway.grpc_clients import UpstreamUnavailableError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

T = TypeVar("T")

logger = logging.getLogger(__name__)


def _is_transient(exc: BaseException) -> bool:
    """A failure worth one more quick attempt.

    The proxy raises a transport failure as ``UpstreamUnavailableError`` with
    ``transport_failure`` set — the typed form of the raw transport error this ladder was
    written for, so it is retried, unless the call never left (see the module docstring).
    An open breaker is not: it stays open for its reset timeout, and three attempts inside
    half a second only add latency.
    """
    if isinstance(exc, UpstreamUnavailableError):
        return exc.transport_failure and not exc.never_sent
    return is_upstream_fault_or_connection_error(exc) and not never_sent(exc)


@retry(
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=0.05, max=0.5),
    retry=retry_if_exception(_is_transient),
    reraise=True,
)
async def _execute(call: Callable[[], Awaitable[Any]]) -> Any:  # noqa: ANN401 — generic dispatcher; caller's TypeVar is preserved by retry_idempotent_grpc
    """One-shot tenacity-wrapped call dispatcher.

    Defined at module scope (rather than re-built per invocation) so
    the tenacity machinery is constructed exactly once when the
    module is imported.
    """
    return await call()


async def retry_idempotent_grpc(call: Callable[[], Awaitable[T]]) -> T:
    """Run a zero-arg async gRPC closure with bounded retry on
    transient transport / upstream-fault failures.

    Example::

        resp = await retry_idempotent_grpc(
            lambda: grpc_pool.state.list_projects(req),
        )

    The closure form keeps the call site readable and avoids
    accidentally retrying multi-step composite logic.
    """
    return await _execute(call)


async def graph_json_read(
    call: Callable[[], Awaitable[Any]], *, what: str,
) -> Any:  # noqa: ANN401 — the payload's shape is the domain's, not this helper's
    """Run an idempotent domain read and unwrap its ``DomainJsonResponse``.

    Lives here rather than in a route module because it existed twice already — once in
    ``routes/knowledge.py`` and once in ``routes/conventions.py`` — and the two had **drifted**:
    only one mapped ``GRPCError`` through :func:`grpc_error_to_http`. On the other, a service
    that answered INVALID_ARGUMENT with a sentence explaining what was wrong reached the user as
    a bare 500 "Internal server error", and the sentence was thrown away at the boundary. That
    is the failure mode a duplicated error handler always has: the copies stay plausible while
    only one of them stays right.

    ``what`` names the read in the server log. It never reaches the client — a 500 body says
    nothing specific, deliberately.
    """
    # Imported here: `grpc_errors` imports FastAPI, and this module is also used by
    # non-HTTP callers that should not pull the web framework in to make a gRPC call.
    from fastapi import HTTPException, status

    from api_gateway.grpc_errors import grpc_error_to_http

    try:
        resp = await retry_idempotent_grpc(call)
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("%s gRPC read failed", what)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc


async def graph_json_write(
    coro: Awaitable[Any], *, what: str,
) -> Any:  # noqa: ANN401 — the payload's shape is the domain's, not this helper's
    """Run a domain MUTATION and unwrap its ``DomainJsonResponse``.

    The twin of :func:`graph_json_read`, and it exists for the same reason that
    one does. The mutation path was the copy that had NOT adopted
    :func:`grpc_error_to_http`, so every gRPC status — a duplicate name, a
    refused argument, a precondition — reached the caller as a bare
    ``500 "Internal server error"``. That status says the server is broken,
    which invites a retry that cannot succeed, and it discards the sentence the
    domain had already written for a human.

    **No retry, deliberately.** A read may be re-run; a write may not, because
    at-least-once delivery with no idempotency key trades silent loss for silent
    duplication. Hence a coroutine rather than a factory: there is nothing here
    to re-create.

    ``what`` names the call in the server log and never reaches the client.
    """
    from fastapi import HTTPException, status

    from api_gateway.grpc_errors import grpc_error_to_http

    try:
        resp = await coro
        return json.loads(resp.json_payload)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    except GRPCError as exc:
        raise grpc_error_to_http(exc) from exc
    except Exception as exc:
        logger.exception("%s gRPC write failed", what)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error",
        ) from exc
