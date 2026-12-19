"""Select an operator-configured route and tunnel to an already checked forge IP."""

from __future__ import annotations

import base64
import ssl
from dataclasses import dataclass

import httpcore
import httpx
from httpx._utils import URLPattern, get_environment_proxies


class ForgeProxyError(httpx.ProxyError):
    """The selected proxy configuration or CONNECT tunnel failed."""


def proxy_for_origin(origin: httpx.URL) -> httpx.Proxy | None:
    try:
        routes = sorted((URLPattern(pattern), url) for pattern, url in get_environment_proxies().items())
        for pattern, url in routes:
            if pattern.matches(origin):
                return _checked_proxy(url) if url else None
    except (ValueError, httpx.InvalidURL):
        raise ForgeProxyError("Invalid forge proxy configuration") from None
    return None


def _checked_proxy(url: str) -> httpx.Proxy:
    proxy = httpx.Proxy(url)
    address = proxy.url
    if (
        address.scheme not in {"http", "https"}
        or not address.raw_host
        or address.raw_path != b"/"
        or address.fragment
        or address.port == 0
    ):
        raise ForgeProxyError("Forge proxy must be an HTTP(S) endpoint supporting CONNECT")
    return proxy


@dataclass(frozen=True)
class ProxyTunnel:
    proxy: httpx.Proxy
    ssl_context: ssl.SSLContext

    async def open(
        self, backend: httpcore.AsyncNetworkBackend, host: str, port: int, timeout: float | None
    ) -> httpcore.AsyncNetworkStream:
        address = self.proxy.url
        origin = httpcore.Origin(
            address.raw_scheme, address.raw_host, address.port or (443 if address.scheme == "https" else 80)
        )
        try:
            stream = await backend.connect_tcp(address.raw_host.decode("ascii"), origin.port, timeout=timeout)
            return await self._handshake(stream, self._connect_request(origin, host, port, timeout), timeout)
        except (httpcore.NetworkError, httpcore.ProtocolError, httpcore.TimeoutException):
            raise ForgeProxyError("Forge proxy connection or CONNECT failed") from None

    async def _handshake(
        self, stream: httpcore.AsyncNetworkStream, request: httpcore.Request, timeout: float | None
    ) -> httpcore.AsyncNetworkStream:
        origin = request.url.origin
        try:
            if origin.scheme == b"https":
                stream = await stream.start_tls(self.ssl_context, origin.host.decode("ascii"), timeout)
            connection = httpcore.AsyncHTTP11Connection(origin, stream)
            response = await connection.handle_async_request(request)
            if not 200 <= response.status < 300:
                raise ForgeProxyError(f"Forge proxy refused CONNECT (HTTP {response.status})")
            return response.extensions["network_stream"]
        except BaseException:
            await stream.aclose()
            raise

    def _connect_request(
        self, origin: httpcore.Origin, host: str, port: int, timeout: float | None
    ) -> httpcore.Request:
        authority = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        target = authority.encode("ascii")
        headers = [(b"Host", target)]
        if self.proxy.raw_auth is not None:
            headers.append((b"Proxy-Authorization", b"Basic " + base64.b64encode(b":".join(self.proxy.raw_auth))))
        return httpcore.Request(
            method=b"CONNECT",
            url=httpcore.URL(scheme=origin.scheme, host=origin.host, port=origin.port, target=target),
            headers=headers,
            extensions={"timeout": {phase: timeout for phase in ("connect", "read", "write")}},
        )
