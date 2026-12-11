"""The request-capture middleware, and the fact that it is actually installed.

Under mcp 1.x the incoming Starlette request was read straight out of the SDK's
own ``mcp.server.lowlevel.server.request_ctx`` ContextVar. mcp 2.x removed
ambient request state entirely, so the request now reaches us only because
:class:`RequestCaptureMiddleware` is registered on the server and publishes it
into a ContextVar this project owns.

That makes the wiring load-bearing and invisible: drop the middleware from
``MCPServer(...)`` and nothing raises. ``incoming_request()`` simply returns
``None`` forever, which means the caller's ``Authorization`` header stops being
forwarded to api-gateway (every tool call attributed to the shared server token
instead of the real user) and telemetry session ids silently degrade to the
anonymous per-process hash. Both are quiet, both are wrong, and neither shows up
in a health check — hence a test for the registration itself.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest
from mcp_server.incoming import _REQUEST, RequestCaptureMiddleware, incoming_request

if TYPE_CHECKING:
    from mcp.server.context import ServerRequestContext


class _Ctx:
    """Stand-in for the SDK's ServerRequestContext — only ``.request`` is read."""

    def __init__(self, request: Any) -> None:
        self.request = request


def _as_ctx(obj: object) -> ServerRequestContext[dict[str, Any], Any]:
    """Hand a stand-in to the middleware under the SDK's declared type.

    The middleware deliberately reads ``.request`` with ``getattr`` and must
    survive a context that lacks it, so these tests pass objects the SDK type
    does not describe. Casting once, here, states that intent — rather than
    scattering ``type: ignore`` over the call sites, where it would also mask a
    real signature change.
    """
    return cast("ServerRequestContext[dict[str, Any], Any]", obj)


class TestRequestCaptureMiddleware:
    @pytest.mark.asyncio
    async def test_the_request_is_visible_inside_the_call(self) -> None:
        seen: list[Any] = []
        sentinel = object()

        async def call_next(_ctx: Any) -> dict[str, Any]:
            seen.append(incoming_request())
            return {"ok": True}

        assert await RequestCaptureMiddleware()(_as_ctx(_Ctx(sentinel)), call_next) == {"ok": True}
        assert seen == [sentinel]

    @pytest.mark.asyncio
    async def test_it_resets_afterwards(self) -> None:
        """No leakage between calls sharing a task."""

        async def call_next(_ctx: Any) -> None:
            return None

        await RequestCaptureMiddleware()(_as_ctx(_Ctx(object())), call_next)
        assert incoming_request() is None

    @pytest.mark.asyncio
    async def test_it_resets_even_when_the_handler_raises(self) -> None:
        async def boom(_ctx: Any) -> None:
            raise RuntimeError("tool blew up")

        with pytest.raises(RuntimeError):
            await RequestCaptureMiddleware()(_as_ctx(_Ctx(object())), boom)
        assert incoming_request() is None

    @pytest.mark.asyncio
    async def test_a_context_without_a_request_is_not_fatal(self) -> None:
        """The middleware must never be the reason a tool call fails."""

        class _Bare:
            pass

        async def call_next(_ctx: Any) -> dict[str, Any]:
            return {"ok": True}

        assert await RequestCaptureMiddleware()(_as_ctx(_Bare()), call_next) == {"ok": True}

    def test_the_variable_defaults_to_none_outside_a_call(self) -> None:
        assert _REQUEST.get() is None


class TestItIsActuallyInstalled:
    def test_the_server_registers_it(self) -> None:
        """The whole point: without this the two paths above go quietly dead."""
        from mcp_server.server import mcp

        assert any(
            isinstance(m, RequestCaptureMiddleware) for m in mcp.middleware
        ), (
            "RequestCaptureMiddleware is not registered on the MCPServer. "
            "incoming_request() will return None for every tool call: the "
            "caller's Authorization header stops reaching api-gateway and "
            "telemetry session ids fall back to the anonymous hash — both "
            "silently. Restore middleware=[RequestCaptureMiddleware()]."
        )
