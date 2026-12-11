"""The one place a service's Postgres engine is built.

`gRPC channels only via shared helpers` (ADR-022) states the reason for the sibling
module `grpc_client.py`, and it is the same reason here: a transport concern must be
changeable in ONE place and reach every caller. Four services had byte-identical
copies of the constructor, so every such setting cost four edits and the memory that
there are four.

## What it does not do

It does not own the URL, the pool sizes or the timeouts — those are per-service
settings and each service still passes its own. It owns only what must be true
everywhere, and today that is exactly one thing.

## Why `pool_pre_ping` is the default and not an argument

A pooled connection outlives the server that accepted it. Postgres restarts on every
deploy of this stack — ADR-086's generation gate brings `postgres-preflight` up by
name and recreates the server — and SQLAlchemy hands the next caller a socket to a
process that is gone. The query raises `InterfaceError: connection is closed`, the
pool discards the connection, and the request after that succeeds.

So the failure is exactly one request per stale connection, on whichever route asks
first, reported as a 500 with no cause in it. Measured on the local stand
2026-09-09: `task-workspace-service` raised at 13:12:11.7019, the api-gateway answered
`GET /tasks/<id>/diff` 500 at 13:12:11.7027, and the same route answered 200 at
13:12:11.9642. It took an e2e leg going red to see it at all.

`pool_pre_ping` makes SQLAlchemy test the connection on CHECKOUT and transparently
replace a dead one. It is not offered as a parameter because a service that switched it
off would be choosing to serve a dead connection.

## What it does not close, stated here rather than in a report

**Checkout, not mid-request.** If the server goes away while a query is in flight, the
caller still gets the error and still answers 500, and no pool setting changes that —
only a retry at the call site, or an honest error, does. That window is not
hypothetical here: ADR-086 recreates Postgres on every deploy deliberately, so on a
stand carrying traffic somebody is in flight at that moment. What this helper removes
is the LATER cost — every request that would otherwise be handed an already-dead
connection, one per pooled connection, at whichever route asks first.

## What it costs

One extra round trip per checkout. Negligible against the query that follows it on a
local network, and named here because this module is declared the only door: a future
hot path would otherwise discover the price for itself instead of reading it.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

__all__ = ["create_service_engine"]


def create_service_engine(
    database_url: str,
    *,
    pool_size: int | None = None,
    max_overflow: int | None = None,
    pool_timeout: float | None = None,
) -> AsyncEngine:
    """An async engine that replaces a connection whose server has gone away.

    The pool arguments are optional so a caller with no opinion gets SQLAlchemy's
    defaults rather than this module's guess; every one that IS given is forwarded
    unchanged.

    There is deliberately no `**kwargs` passthrough. It would let a caller reach any
    constructor argument without this module knowing, which is the second door the
    gate exists to prevent — and all four callers today need exactly these three. A
    fifth setting is added here, once, when something actually needs it.
    """
    options: dict[str, object] = {
        # The reason this module exists. Stated as a literal rather than a parameter:
        # see the module docstring.
        "pool_pre_ping": True,
        # Every service passed this; kept here so the one caller that omits it does
        # not silently start logging every statement.
        "echo": False,
    }
    if pool_size is not None:
        options["pool_size"] = pool_size
    if max_overflow is not None:
        options["max_overflow"] = max_overflow
    if pool_timeout is not None:
        options["pool_timeout"] = pool_timeout
    return create_async_engine(database_url, **options)
