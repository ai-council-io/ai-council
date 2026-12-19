"""Clients for short, non-streaming connection operations. Adapter pagination has its own lifecycle."""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections import OrderedDict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
from ai_council_shared.forge_destination import forge_origin
from ai_council_shared.outbound_url import OutboundUrlRefusedError, Resolver, resolve_outbound_url

from forge_service.outbound_proxy import proxy_for_origin
from forge_service.outbound_transport import ForgeOutboundTransport

if TYPE_CHECKING:
    from forge_service.user_scoped import ForgeInstance

_TIMEOUT = httpx.Timeout(30.0, connect=60.0)
_MAX_IDLE = 20


def _base(value: str) -> tuple[str, str]:
    try:
        return forge_origin(value)
    except ValueError:
        raise OutboundUrlRefusedError("Invalid forge base") from None


def check_bases(at: ForgeInstance) -> None:
    web = _base(at.instance_url)
    fixed = at.edition.fixed_web_url
    if fixed and web != _base(fixed):
        raise OutboundUrlRefusedError("Unexpected forge web base")
    _base(at.api_base_url)


async def check_connection(at: ForgeInstance, resolver: Resolver | None = None) -> None:
    check_bases(at)
    roles = {_base(at.instance_url)[0]: "web"}
    roles.setdefault(_base(at.api_base_url)[0], "api")
    for origin, role in roles.items():
        try:
            await resolve_outbound_url(origin, resolver=resolver)
        except OutboundUrlRefusedError as exc:
            exc.destination_role = role
            raise
        proxy_for_origin(httpx.URL(origin))


def binding(at: ForgeInstance, user_id: str, client_id: str = "") -> str:
    check_bases(at)
    fields = (
        user_id, at.dialect.provider, at.edition.name, "oauth_app" if client_id else "personal_token",
        _base(at.instance_url), _base(at.api_base_url), client_id,
    )
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


@dataclass(frozen=True)
class Endpoint:
    base: str
    method: str
    paths: tuple[str, ...]

    def check(self, request: httpx.Request) -> None:
        url = request.url
        path = url.raw_path.partition(b"?")[0]
        base = httpx.URL(self.base)
        expected = {base.raw_path.rstrip(b"/") + suffix.encode("ascii") for suffix in self.paths}
        if (
            request.method != self.method or url.userinfo or url.fragment or path not in expected
            or (url.scheme, url.netloc) != (base.scheme, base.netloc)
            or [host.lower() for host in request.headers.get_list("host")] != [base.netloc.decode("ascii").lower()]
            or "sni_hostname" in request.extensions
        ):
            raise OutboundUrlRefusedError("Unexpected forge connection endpoint")


class _BoundTransport(httpx.AsyncBaseTransport):
    def __init__(self, endpoint: Endpoint, transport: ForgeOutboundTransport) -> None:
        self._endpoint = endpoint
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self._endpoint.check(request)
        return await self._transport.handle_async_request(request)


class _EndpointClient(httpx.AsyncClient):
    """Check before HTTPX runs auth. The transport checks the result again."""

    def __init__(self, endpoint: Endpoint, pool: ForgeOutboundTransport) -> None:
        super().__init__(transport=_BoundTransport(endpoint, pool), timeout=_TIMEOUT, trust_env=False)
        self._endpoint = endpoint

    async def send(self, request: httpx.Request, **kwargs: Any) -> httpx.Response:  # noqa: ANN401
        # Forward HTTPX options unchanged, including its private default sentinels.
        self._endpoint.check(request)
        return await super().send(request, **kwargs)


class ForgeHTTP:
    """Lend a pool to one operation at a time. Never share cookies between users."""

    def __init__(self) -> None:
        self._idle: OrderedDict[str, list[ForgeOutboundTransport]] = OrderedDict()
        self._slots = asyncio.Semaphore(100)
        self.is_closed = False

    @asynccontextmanager
    async def client(self, endpoint: Endpoint) -> AsyncIterator[httpx.AsyncClient]:
        origin = _base(endpoint.base)[0]
        try:
            async with asyncio.timeout(_TIMEOUT.pool):
                await self._slots.acquire()
        except TimeoutError:
            raise httpx.PoolTimeout("Forge connection pool exhausted") from None
        try:
            pool = self._take(origin)
            try:
                async with _EndpointClient(endpoint, pool) as client:
                    yield client
            finally:
                await self._release(origin, pool)
        finally:
            self._slots.release()

    def _take(self, origin: str) -> ForgeOutboundTransport:
        if self.is_closed:
            raise RuntimeError("Forge client is closed")
        if origin in self._idle:
            return self._pop(origin)
        limits = httpx.Limits(max_connections=1, max_keepalive_connections=1, keepalive_expiry=5)
        return ForgeOutboundTransport(httpx.URL(origin), retries=2, limits=limits)

    def _pop(self, origin: str) -> ForgeOutboundTransport:
        pools = self._idle[origin]
        pool = pools.pop()
        if not pools:
            del self._idle[origin]
        return pool

    async def _release(self, origin: str, pool: ForgeOutboundTransport) -> None:
        if self.is_closed:
            await pool.aclose()
            return
        self._idle.setdefault(origin, []).append(pool)
        self._idle.move_to_end(origin)
        if sum(map(len, self._idle.values())) > _MAX_IDLE:
            await self._pop(next(iter(self._idle))).aclose()

    async def aclose(self) -> None:
        self.is_closed = True
        while self._idle:
            await self._pop(next(iter(self._idle))).aclose()


@asynccontextmanager
async def connection_client(
    owner: ForgeHTTP | httpx.AsyncClient, endpoint: Endpoint,
) -> AsyncIterator[httpx.AsyncClient]:
    """The injected HTTPX client belongs to the caller, which supplies the test transport."""
    if isinstance(owner, ForgeHTTP):
        async with owner.client(endpoint) as client:
            yield client
    else:
        yield owner
