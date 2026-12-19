"""HTTP/1.1 transport for a single forge origin. Callers enforce role and path before auth."""

from __future__ import annotations

import asyncio
import ssl
from collections.abc import AsyncIterable, Iterable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from ipaddress import IPv4Address, IPv6Address, ip_address
from typing import cast

import httpcore
import httpx
from ai_council_shared.outbound_url import OutboundUrlRefusedError, OutboundUrlUnresolvedError, resolve_outbound_url
from httpx._transports.default import AsyncResponseStream, map_httpcore_exceptions

from .outbound_proxy import ForgeProxyError, ProxyTunnel, proxy_for_origin

_Address = IPv4Address | IPv6Address
_DEFAULT_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=5.0)
_DEFAULT_CONNECT_TIMEOUT = 5.0


def _origin_key(url: httpx.URL) -> tuple[str, str, int]:
    if url.scheme not in {"http", "https"} or not url.raw_host or url.userinfo or url.port == 0:
        raise OutboundUrlRefusedError("Invalid forge HTTP origin")
    host = url.raw_host.decode("ascii")
    with suppress(ValueError):
        host = str(ip_address(host))
    return url.scheme, host, url.port or (443 if url.scheme == "https" else 80)


@dataclass
class _RequestConnection:
    timeout: float
    deadline: float | None = None
    checked_stream: _CheckedStream | None = None

    def time_left(self) -> float:
        now = asyncio.get_running_loop().time()
        if self.deadline is None:
            self.deadline = now + self.timeout
        remaining = self.deadline - now
        if remaining <= 0:
            raise httpcore.ConnectTimeout("Forge connection timed out")
        return remaining


_request_connection: ContextVar[_RequestConnection] = ContextVar("forge_request_connection")


async def _checked_addresses(origin: httpx.URL) -> tuple[_Address, ...]:
    try:
        async with asyncio.timeout(_request_connection.get().time_left()):
            return await resolve_outbound_url(str(origin))
    except TimeoutError:
        raise OutboundUrlUnresolvedError("Forge DNS lookup exceeded the connection budget") from None


class _CheckedStream(httpcore.AsyncNetworkStream):
    def __init__(self, stream: httpcore.AsyncNetworkStream, origin: httpx.URL, address: _Address) -> None:
        self._stream = stream
        self._origin = origin
        self._address = address

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        request = _request_connection.get()
        if request.checked_stream is not self:
            if self._address not in await _checked_addresses(self._origin):
                # HTTPcore closes this socket and retries on a new one. No request bytes were sent.
                raise httpcore.ConnectionNotAvailable()
            request.checked_stream = self
        await self._stream.write(buffer, timeout)

    async def start_tls(
        self, ssl_context: ssl.SSLContext, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore.AsyncNetworkStream:
        try:
            self._stream = await self._stream.start_tls(
                ssl_context, server_hostname, _request_connection.get().time_left()
            )
        except BaseException:
            await self.aclose()
            raise
        return self

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._stream.read(max_bytes, timeout)

    async def aclose(self) -> None:
        await self._stream.aclose()

    def get_extra_info(self, info: str) -> object:
        return self._stream.get_extra_info(info)


class _CheckedNetwork(httpcore.AsyncNetworkBackend):
    def __init__(self, origin: httpx.URL, network: httpcore.AsyncNetworkBackend, tunnel: ProxyTunnel | None) -> None:
        self._origin = origin
        self._network = network
        self._tunnel = tunnel

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if (host, port) != (self._origin.raw_host.decode("ascii"), _origin_key(self._origin)[2]):
            raise OutboundUrlRefusedError("Forge socket does not match the selected origin")
        return await self._connect_approved(port)

    async def _connect_approved(self, port: int) -> httpcore.AsyncNetworkStream:
        addresses = await _checked_addresses(self._origin)
        remaining_attempts = len(addresses)
        tried: set[_Address] = set()
        while True:
            address = next((candidate for candidate in addresses if candidate not in tried), None)
            if address is None:
                raise httpcore.ConnectError("No remaining approved addresses for the forge")
            try:
                stream = await self._dial(address, port)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                remaining_attempts -= 1
                if remaining_attempts == 0:
                    raise
                tried.add(address)
                addresses = await _checked_addresses(self._origin)
            else:
                checked = _CheckedStream(stream, self._origin, address)
                _request_connection.get().checked_stream = checked
                return checked

    async def _dial(self, address: _Address, port: int) -> httpcore.AsyncNetworkStream:
        timeout = _request_connection.get().time_left()
        if self._tunnel is None:
            return await self._network.connect_tcp(str(address), port, timeout=timeout)
        if isinstance(address, IPv6Address) and address.scope_id is not None:
            raise ForgeProxyError("Forge proxy cannot tunnel a scoped IPv6 address")
        try:
            async with asyncio.timeout(timeout):
                return await self._tunnel.open(self._network, str(address), port, timeout)
        except TimeoutError:
            raise ForgeProxyError("Forge proxy tunnel exceeded the connection budget") from None

    async def sleep(self, seconds: float) -> None:
        if seconds >= _request_connection.get().time_left():
            raise httpcore.ConnectTimeout("Forge connection timed out before retry")
        await self._network.sleep(seconds)


class ForgeOutboundTransport(httpx.AsyncBaseTransport):
    """Use with redirects and automatic proxy mounts disabled in the owning HTTPX client."""

    def __init__(
        self,
        origin: httpx.URL,
        *,
        retries: int = 0,
        limits: httpx.Limits = _DEFAULT_LIMITS,
        network: httpcore.AsyncNetworkBackend | None = None,
    ) -> None:
        self._origin_key = _origin_key(origin)
        origin = origin.copy_with(raw_path=b"/", fragment=None)
        context = httpx.create_ssl_context()
        proxy = proxy_for_origin(origin)
        tunnel = ProxyTunnel(proxy, httpx.create_ssl_context()) if proxy is not None else None
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=context,
            max_connections=limits.max_connections,
            max_keepalive_connections=limits.max_keepalive_connections,
            keepalive_expiry=limits.keepalive_expiry,
            retries=retries,
            network_backend=_CheckedNetwork(origin, network or _anyio_backend(), tunnel),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._check_request(request)
        timeouts = request.extensions.get("timeout", {})
        timeout = timeouts.get("connect")
        state = _request_connection.set(_RequestConnection(_DEFAULT_CONNECT_TIMEOUT if timeout is None else timeout))
        try:
            with map_httpcore_exceptions():
                response = await self._pool.handle_async_request(self._request(request, timeouts))
                if 300 <= response.status < 400:
                    await response.aclose()
                    raise OutboundUrlRefusedError("Forge HTTP redirect refused")
        finally:
            _request_connection.reset(state)
        assert isinstance(response.stream, AsyncIterable)
        return httpx.Response(
            response.status,
            headers=response.headers,
            stream=AsyncResponseStream(response.stream),
            extensions={"http_version": response.extensions["http_version"]},
        )

    def _check_request(self, request: httpx.Request) -> None:
        if _origin_key(request.url) != self._origin_key:
            raise OutboundUrlRefusedError("Forge HTTP request does not match the selected origin")
        if [host.lower() for host in request.headers.get_list("host")] != [request.url.netloc.decode("ascii").lower()]:
            raise OutboundUrlRefusedError("Forge HTTP Host does not match the selected origin")
        if request.method == "CONNECT" or {"upgrade", "proxy-authorization"} & request.headers.keys():
            raise OutboundUrlRefusedError("Unsupported forge HTTP request")
        if "sni_hostname" in request.extensions:
            raise OutboundUrlRefusedError("Forge TLS server name override refused")

    @staticmethod
    def _request(request: httpx.Request, timeouts: dict[str, float | None]) -> httpcore.Request:
        assert isinstance(request.stream, httpx.AsyncByteStream)
        return httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions={"timeout": timeouts},
        )

    async def aclose(self) -> None:
        with map_httpcore_exceptions():
            await self._pool.aclose()


def _anyio_backend() -> httpcore.AsyncNetworkBackend:
    # HTTPcore also exports a placeholder for installations without AnyIO, which HTTPX requires.
    return cast(httpcore.AsyncNetworkBackend, httpcore.AnyIOBackend())
