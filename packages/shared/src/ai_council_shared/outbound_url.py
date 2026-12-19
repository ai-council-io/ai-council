"""Resolve and check destinations for outgoing HTTP(S) requests.

The check applies to one DNS answer. Callers must connect to a returned numeric
address to carry that decision into the connection. Request origin and TLS
identity remain the caller's responsibility.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlparse

__all__ = [
    "METADATA_ADDRESSES",
    "OutboundUrlRefusedError",
    "OutboundUrlUnresolvedError",
    "allowed_internal_from_env",
    "assert_fetchable",
    "check_outbound_url",
    "resolve_outbound_url",
]

#: Env var an operator uses to open specific internal hosts or ranges.
ALLOWLIST_ENV = "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"

#: Link-local addresses that cloud providers use to serve instance credentials.
#: These addresses are refused before applying the operator's allowlist.
METADATA_ADDRESSES = frozenset({
    "169.254.169.254",   # AWS, GCP, Azure, DigitalOcean, OpenStack
    "fd00:ec2::254",     # AWS IPv6
})

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_DEFAULT_RESOLUTION_TIMEOUT_S = 5.0

Resolver = Callable[[str], list[str]]
_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class OutboundUrlRefusedError(Exception):
    """Raised when a user-supplied URL must not be fetched.

    Carries the reason, because the person who trips this most often is not an
    attacker but an on-prem administrator whose GitLab is legitimately on a
    private range — and a bare refusal leaves them guessing.
    """

    def __init__(
        self, reason: str, *, code: str = "invalid", address: _IPAddress | None = None, host: str = "",
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.code = code
        self.address = str(address).split("%", 1)[0] if address is not None else ""
        self.host = host
        self.destination_role = ""


class OutboundUrlUnresolvedError(OutboundUrlRefusedError):
    """The resolver could not ANSWER — which says nothing about the address.

    A SUBCLASS on purpose. Every existing call site catches
    `OutboundUrlRefusedError`; a sibling class would silently stop being caught at
    each of them, and an uncaught exception on a fetch path fails OPEN in exactly
    the places this guard exists to close. The fetch is still refused — an address
    that could not be evaluated is never fetched — and the only thing the type buys
    is that a caller can tell "retry" from "your configuration points somewhere we
    refuse". Those are opposite instructions to whoever reads the error.

    Measured 2026-09-10: `ticket-source-poll` reported a Redmine source as
    UNREACHABLE on three sweeps of four because `getaddrinfo` returned EAI_AGAIN,
    while httpx resolved that same host successfully in the same second. The
    operator was told to fix an address that was never wrong.
    """


#: Resolver failures that are about the RESOLVER, not about the name it was given.
#: `EAI_AGAIN` is "Temporary failure in name resolution" — the query did not
#: complete. `EAI_NONAME` / `EAI_NODATA` are deliberately NOT here: those ARE
#: answers, and permanent ones, so telling an operator to retry them would be the
#: mirror-image lie of the one this set exists to stop.
_TEMPORARY_RESOLUTION_ERRNOS = frozenset(
    code for code in (getattr(socket, "EAI_AGAIN", None),) if code is not None
)


def _is_temporary_resolution_failure(exc: OSError) -> bool:
    """Whether the resolver failed to answer, rather than answering "no such host".

    Read off `gaierror.errno`, which carries the `EAI_*` code — never matched
    against the message, which is locale-dependent and would silently stop
    classifying on a differently-configured host.
    """
    return isinstance(exc, socket.gaierror) and exc.errno in _TEMPORARY_RESOLUTION_ERRNOS


def _default_resolver(host: str) -> list[str]:
    addresses: list[str] = []
    for _, _, _, _, sockaddr in socket.getaddrinfo(host, None):
        address = str(sockaddr[0])
        if len(sockaddr) == 4 and sockaddr[3]:
            address = f"{address.split('%', 1)[0]}%{sockaddr[3]}"
        addresses.append(address)
    return addresses


def allowed_internal_from_env(env: dict[str, str] | None = None) -> frozenset[str]:
    """Read the operator's allowlist: comma-separated hosts and/or CIDRs."""
    raw = (env or os.environ).get(ALLOWLIST_ENV, "")
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def _is_internal(ip: _IPAddress) -> bool:
    return (
        ip.is_loopback
        or ip.is_private       # RFC1918 and IPv6 fc00::/7; also covers 0.0.0.0
        or ip.is_link_local    # 169.254/16, fe80::/10
        or ip.is_reserved
        or ip.is_multicast
    )


def _covered_by_allowlist(
    ip: _IPAddress,
    policy_ip: _IPAddress,
    host: str,
    allowed: Iterable[str],
) -> bool:
    for entry in allowed:
        if entry.lower() == host.lower():
            return True
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue  # a hostname entry that did not match; not a CIDR
        if ip in network or policy_ip in network:
            return True
    return False


def _checked_host(url: str) -> str:
    try:
        parsed = urlparse(url)
        host = parsed.hostname
    except ValueError:
        raise OutboundUrlRefusedError("invalid outbound URL") from None
    if parsed.scheme not in _ALLOWED_SCHEMES:
        raise OutboundUrlRefusedError(
            f"only http and https may be fetched, got "
            f"{parsed.scheme or 'no scheme'!r} in {url!r}"
        )
    if not host:
        raise OutboundUrlRefusedError(f"no host in {url!r}")
    return host


def _temporary_resolution_error(host: str, reason: str) -> OutboundUrlUnresolvedError:
    return OutboundUrlUnresolvedError(
        f"could not resolve {host!r} right now ({reason}). This is a TEMPORARY "
        "name-resolution failure. Retry rather than changing the configuration."
    )


def _lookup(host: str, resolver: Resolver | None) -> list[str]:
    resolve = resolver if resolver is not None else _default_resolver
    try:
        return resolve(host)
    except TimeoutError:
        raise _temporary_resolution_error(host, "DNS lookup timed out") from None
    except OSError as exc:
        if _is_temporary_resolution_failure(exc):
            raise _temporary_resolution_error(host, str(exc)) from None
        raise OutboundUrlRefusedError(f"could not resolve {host!r} ({exc})", code="dns_name") from None


def _check_address(host: str, ip: _IPAddress, allowed: frozenset[str]) -> None:
    policy_ip = ip
    if isinstance(ip, ipaddress.IPv6Address):
        policy_ip = ip.ipv4_mapped or ipaddress.IPv6Address(int(ip))
    if str(policy_ip) in METADATA_ADDRESSES:
        raise OutboundUrlRefusedError(
            f"{host!r} resolves to {ip}, the cloud metadata endpoint. This is "
            f"refused unconditionally and cannot be permitted through "
            f"{ALLOWLIST_ENV} — it serves credentials for the whole account.",
            code="metadata", address=ip, host=host,
        )
    if _is_internal(policy_ip) and not _covered_by_allowlist(ip, policy_ip, host, allowed):
        raise OutboundUrlRefusedError(
            f"{host!r} resolves to {ip}, an internal address, and the server "
            f"does not fetch internal addresses by default. If this host is "
            f"genuinely yours (an on-prem forge, for example), add it or its "
            f"range to {ALLOWLIST_ENV} — e.g. "
            f"{ALLOWLIST_ENV}={host} or {ALLOWLIST_ENV}=10.0.0.0/8.",
            code="internal", address=ip, host=host,
        )


def _checked_addresses(
    host: str,
    addresses: list[str],
    allowed_internal: Iterable[str] | None,
) -> tuple[_IPAddress, ...]:
    if not addresses:
        raise OutboundUrlRefusedError(f"could not resolve {host!r} (no addresses)", code="dns_name")
    allowed = (
        frozenset(allowed_internal) if allowed_internal is not None else allowed_internal_from_env()
    )
    checked: dict[_IPAddress, None] = {}
    internal: OutboundUrlRefusedError | None = None
    for raw in addresses:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            raise OutboundUrlRefusedError(
                f"{host!r} resolved to an unusable address {raw!r}"
            ) from None
        if ip not in checked:
            try:
                _check_address(host, ip, allowed)
            except OutboundUrlRefusedError as exc:
                # A later metadata address overrides any suggestion to grant access.
                if exc.code != "internal":
                    raise
                internal = exc
            checked[ip] = None
    if internal is not None:
        raise internal
    return tuple(checked)


async def resolve_outbound_url(
    url: str,
    *,
    allowed_internal: Iterable[str] | None = None,
    resolver: Resolver | None = None,
    timeout: float = _DEFAULT_RESOLUTION_TIMEOUT_S,
) -> tuple[_IPAddress, ...]:
    """Return all checked IPs in resolver order, with duplicates removed.

    The timeout bounds the caller's DNS wait in seconds. A system lookup already
    running in a worker thread may finish after the caller has stopped waiting.
    """
    host = _checked_host(url)
    try:
        addresses = await asyncio.wait_for(asyncio.to_thread(_lookup, host, resolver), timeout)
    except TimeoutError:
        raise _temporary_resolution_error(host, "DNS lookup timed out") from None
    return _checked_addresses(host, addresses, allowed_internal)


def check_outbound_url(
    url: str,
    *,
    allowed_internal: Iterable[str] | None = None,
    resolver: Resolver | None = None,
) -> tuple[bool, str]:
    """Decide whether the server may fetch ``url``.

    Returns ``(ok, reason)``. ``reason`` is empty when allowed and otherwise names
    what was refused, what it resolved to, and where an operator may permit it.

    A caller that must tell a temporary resolver outage from a rejected address uses
    :func:`assert_fetchable`, which raises the narrower
    :class:`OutboundUrlUnresolvedError` for the first. This function keeps its
    two-value shape so no existing caller changes.
    """
    try:
        assert_fetchable(url, allowed_internal=allowed_internal, resolver=resolver)
    except OutboundUrlRefusedError as exc:
        return False, exc.reason
    return True, ""


def assert_fetchable(
    url: str,
    *,
    allowed_internal: Iterable[str] | None = None,
    resolver: Resolver | None = None,
) -> None:
    """Raise :class:`OutboundUrlRefusedError` unless the server may fetch ``url``."""
    host = _checked_host(url)
    _checked_addresses(host, _lookup(host, resolver), allowed_internal)
