"""Local Channel helper for council-agent (T3.5.b).

The repo-wide convention (``gRPC channels only via shared helpers``)
requires all production code to go through ``packages/shared/src/
ai_council_shared/grpc_client.py``.  council-agent deliberately does
NOT depend on ``ai-council-shared`` (knowledge entry ``council-agent-
deliberately-avoids-ai-council-shared-dep-t3-5-a`` explains the
trade-off: shared drags in OpenTelemetry + Anthropic + pybreaker +
Jinja2, none of which the agent needs for its reverse-connect +
subprocess duties, and every MB matters on arbitrary developer VMs).

To satisfy the convention's intent — "single place per service where
transport changes land" — this module vendors the minimal equivalent
of ``parse_address`` / ``create_channel`` for the agent only.  The
convention-enforcement test ``tests/unit/test_grpc_channel_convention.
py`` is updated to list this file in ``ALLOWED_FILES`` alongside the
shared helper.

If the agent ever needs TLS, connection pooling, or tracing
instrumentation on its one stream, all of it lands here.
"""
from __future__ import annotations

import inspect
import logging
import os
from typing import Protocol, TypeVar

from grpclib.client import Channel

logger = logging.getLogger(__name__)

T = TypeVar("T")


def _default_grpc_timeout() -> float | None:
    """Mirror of the shared helper's default per-call deadline.

    grpclib/betterproto apply NO deadline of their own, so a stub built bare
    waits forever on a half-open HTTP/2 connection. The agent has exactly one
    RPC today and it is a stream that must NOT carry a deadline — but a helper
    whose default is "no deadline" would hand that trap to the first unary call
    anyone adds here. So the default is finite and the stream opts out loudly.
    """
    raw = os.environ.get("AI_COUNCIL_GRPC_DEFAULT_TIMEOUT_S", "120").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        return 120.0
    return value if value > 0 else None


DEFAULT_GRPC_TIMEOUT_S: float | None = _default_grpc_timeout()


class ClosableChannel(Protocol):
    """Anything closable — satisfied by ``grpclib.client.Channel``.

    ``close()`` is declared as returning ``object`` on purpose: grpclib's own
    annotation says ``None`` while the implementation returns a coroutine, and
    a protocol that repeats the wrong promise is what let a bare
    ``channel.close()`` look correct at every call site.
    """

    def close(self) -> object: ...


def parse_address(address: str) -> tuple[str, int]:
    """Parse an address string ``host:port`` into ``(host, port)``."""
    host, sep, port_str = address.rpartition(":")
    if not sep or not host:
        raise ValueError(f"Invalid address: {address!r}, expected 'host:port'")
    return host, int(port_str)


def create_channel(address: str) -> Channel:
    """Create a grpclib Channel from a ``host:port`` string."""
    host, port = parse_address(address)
    return Channel(host=host, port=port)


async def close_channel_safely(channel: ClosableChannel | None) -> None:
    """Close a channel whether ``close()`` is sync or async in this grpclib.

    Newer grpclib returns a coroutine from ``close()``; calling it bare leaves
    the socket open and asyncio logs ``Unclosed connection: Channel(...)``.
    Mirrors the shared helper of the same name — vendored for the same reason
    the rest of this module is (see the module docstring), so the agent's
    reconnect loop does not leak a socket per session.
    """
    if channel is None:
        return
    try:
        result = channel.close()
    except Exception:
        logger.exception("close_channel_safely: synchronous close failed")
        return
    if inspect.isawaitable(result):
        try:
            await result
        except Exception:
            logger.exception("close_channel_safely: asynchronous close failed")


def create_stub(
    stub_class: type[T],
    address: str,
    *,
    timeout: float | None = DEFAULT_GRPC_TIMEOUT_S,
) -> tuple[T, Channel]:
    """Vendored counterpart of ``ai_council_shared.grpc_client.create_stub``.

    Same contract, including the part that is easy to get wrong: "no deadline"
    is expressible ONLY here, at construction. betterproto resolves a per-call
    ``timeout=None`` as "inherit the stub's default", so passing it on the call
    does the opposite of what it reads as (post-mortem 836b87d2 / b3e3e78c).

    Args:
        stub_class: A *ServiceStub class from proto-gen.
        address: Address in ``host:port`` format.
        timeout: Per-call deadline for every RPC through this stub. Pass
            ``None`` for a streaming RPC — a stub-level deadline would cut the
            stream short.

    Returns:
        ``(stub, channel)`` — the caller closes the channel.
    """
    channel = create_channel(address)
    stub = stub_class(channel, timeout=timeout)  # type: ignore[call-arg]
    return stub, channel
