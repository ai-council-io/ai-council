"""Authenticated adapter requests. OAuth and connection probes use separate endpoints."""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote_to_bytes, urlsplit

import httpx
from ai_council_shared.forge_destination import forge_origin
from ai_council_shared.outbound_url import OutboundUrlRefusedError, resolve_outbound_url

from forge_service.outbound_transport import ForgeOutboundTransport

_UNSAFE_LINK = re.compile(r"[\x00-\x20\x7f\\#]")
_UNSAFE_PATH = re.compile(rb"[\x00-\x1f\x7f\\]|(?:^|/)\.{1,2}(?:/|$)|%(?:25|2e|2f|5c)", re.I)


def _path(url: httpx.URL) -> bytes:
    raw = url.raw_path.partition(b"?")[0]
    # Encoded slashes are part of project IDs. Check decoded segments, compare raw paths.
    if _UNSAFE_PATH.search(unquote_to_bytes(raw)) or b"//" in raw:
        raise OutboundUrlRefusedError("Ambiguous forge API path")
    return raw


def _check_origin(base: httpx.URL, url: httpx.URL) -> None:
    if url.userinfo or url.fragment or (url.scheme, url.netloc) != (base.scheme, base.netloc):
        raise OutboundUrlRefusedError("Unexpected forge API origin")


def next_page(response: httpx.Response, link: str) -> httpx.URL:
    """A continuation can change the query of the current resource only."""
    current = response.request.url
    try:
        parts = urlsplit(link)
        if (
            _UNSAFE_LINK.search(link) or "@" in parts.netloc or parts.netloc.endswith(":")
            or (parts.scheme and not parts.netloc) or link.startswith("///")
        ):
            raise ValueError
        target = current.join(link)
    except (ValueError, httpx.InvalidURL):
        raise OutboundUrlRefusedError("Invalid forge API continuation") from None
    _check_origin(current, target)
    if _path(current) != _path(target) or target == current:
        raise OutboundUrlRefusedError("Unexpected forge API continuation")
    return target


@dataclass(frozen=True)
class _API:
    base: httpx.URL
    roots: tuple[bytes, ...]
    origin: str

    def check(self, request: httpx.Request) -> None:
        _check_origin(self.base, request.url)
        path = _path(request.url)
        if not any(path == root or path.startswith(root + b"/") for root in self.roots):
            raise OutboundUrlRefusedError("Unexpected forge API path")
        if (
            [h.lower() for h in request.headers.get_list("host")] != [self.base.netloc.decode("ascii").lower()]
            or "sni_hostname" in request.extensions or request.method == "CONNECT"
            or {"upgrade", "proxy-authorization"} & request.headers.keys()
        ):
            raise OutboundUrlRefusedError("Unexpected forge API request")


class _APITransport(httpx.AsyncBaseTransport):
    def __init__(self, api: _API, transport: httpx.AsyncBaseTransport | None) -> None:
        self.api = api
        if transport is not None and not isinstance(transport, httpx.MockTransport):
            raise ValueError("Only an in-memory test transport may replace the forge network")
        self.network = transport or ForgeOutboundTransport(api.base)

    async def before_auth(self, request: httpx.Request) -> None:
        self.api.check(request)
        if isinstance(self.network, ForgeOutboundTransport):
            await resolve_outbound_url(self.api.origin)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.api.check(request)
        response = await self.network.handle_async_request(request)
        if response.is_redirect:
            await response.aclose()
            raise OutboundUrlRefusedError("Forge API redirect refused")
        return response

    async def aclose(self) -> None:
        await self.network.aclose()


class _APIAuth(httpx.Auth):
    """Check before a token read and before a 401 can trigger a refresh."""

    def __init__(self, transport: _APITransport, auth: httpx.Auth) -> None:
        self._transport = transport
        self._auth = auth

    async def async_auth_flow(self, request: httpx.Request) -> AsyncGenerator[httpx.Request, httpx.Response]:
        await self._transport.before_auth(request)
        async with aclosing(self._auth.async_auth_flow(request)) as flow:
            prepared = await anext(flow)
            while True:
                response = yield prepared
                if response.status_code == httpx.codes.UNAUTHORIZED:
                    await self._transport.before_auth(prepared)
                try:
                    prepared = await flow.asend(response)
                except StopAsyncIteration:
                    return


class ForgeAPIClient(httpx.AsyncClient):
    """One pool per adapter binding. The owner retires the client when that binding changes."""

    def __init__(
        self, base_url: str, paths: tuple[str, ...], auth: httpx.Auth, *,
        timeout: float = 30.0, transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        try:
            origin, _ = forge_origin(base_url)
        except ValueError:
            raise OutboundUrlRefusedError("Invalid forge API base") from None
        base = httpx.URL(base_url)
        roots = tuple(_path(base).rstrip(b"/") + path.encode("ascii") for path in paths)
        self._api_transport = _APITransport(_API(base, roots, origin), transport)
        super().__init__(base_url=base, auth=auth, timeout=timeout, transport=self._api_transport, trust_env=False)

    async def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:  # noqa: ANN401
        if kwargs.pop("auth", httpx.USE_CLIENT_DEFAULT) is not httpx.USE_CLIENT_DEFAULT or self.auth is None:
            raise OutboundUrlRefusedError("Forge API authorization override refused")
        return await super().send(request, auth=_APIAuth(self._api_transport, self.auth), **kwargs)
