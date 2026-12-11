from __future__ import annotations

import hashlib
import ipaddress
from typing import TYPE_CHECKING

from slowapi import Limiter

from api_gateway.config import proxy_networks, settings

if TYPE_CHECKING:
    from starlette.requests import HTTPConnection

_TRUSTED_PROXIES = proxy_networks(settings.trusted_proxy_networks)


def client_address(request: HTTPConnection) -> str:
    """The address of the client a request is from, as far as the gateway can tell it.

    Behind the UI's nginx every request arrives from the ``ui`` container (one address for
    everybody — 172.30.1.15 on the stand), so a peer in ``trusted_proxy_networks`` is asked for
    ``X-Real-IP``, which nginx sets from the address it was reached from and overwrites when a
    client sends one. ``X-Forwarded-For`` is not read: its left part is whatever the client wrote.

    What this does not do: see past a further proxy in front of nginx — that proxy's address is
    what nginx passes on.
    """
    peer = request.client.host if request.client else ""
    if peer and _is_trusted(peer):
        real = (request.headers.get("x-real-ip") or "").strip()
        try:
            return str(ipaddress.ip_address(real))
        except ValueError:
            pass
    return peer or "unknown"


def _is_trusted(peer: str) -> bool:
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return any(address in network for network in _TRUSTED_PROXIES)


# Rate limiter keyed on the client's address (``client_address``).
#
# NOTE: ``default_limits`` bind only to routes that are actually DECORATED with
# ``@limiter.limit(...)`` (or to everything, if ``SlowAPIMiddleware`` is added —
# it is not). For a long time nothing was decorated at all, so this limiter and
# the ``RateLimitExceeded`` handler in ``main.py`` were decorative: the exception
# could never be raised. That is how one browser tab reached ~166 req/s against
# ``/auth/refresh`` on 2026-08-10. Decorate the endpoints that need a bound.
limiter = Limiter(
    key_func=client_address,
    default_limits=[f"{settings.rate_limit_per_minute}/minute"],
)


def refresh_rate_limit_key(request: HTTPConnection) -> str:
    """Bucket ``/auth/refresh`` per SESSION, not per source address.

    The gateway sits behind the UI's nginx, so the peer address is the nginx
    container's for every user — one shared bucket. Under a per-IP
    limit, a single spinning tab would have thrown 429 at everyone else, turning
    one broken client into an outage. Observed in the 2026-08-10 logs: 4 706
    refresh attempts in 30 s all arriving from ``172.30.1.31``, the UI container.

    The refresh cookie is per-session by construction, so keying on it throttles
    exactly the offender. It is HASHED: this key reaches the limiter's storage and
    its error paths, and a refresh token is a credential.

    A caller with NO cookie falls back to its client address (``client_address``) —
    which is the storm's own shape (it had none), and without a fallback every
    cookieless caller would share one bucket and lock each other out.
    """
    raw = request.cookies.get("refresh_token")
    if raw:
        return "rt:" + hashlib.sha256(raw.encode()).hexdigest()[:32]
    return "ip:" + client_address(request)
