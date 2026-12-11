"""Guard for outgoing URLs that a user supplied (SSRF, roadmap tier E item 116).

Several integrations fetch an address the user typed: their GitLab origin
(`forge_credential.base_url`, ADR-062), their SonarQube, their ticketing system.
The server then makes a request to it — which means the user chooses where the
server's own network stack points. Aimed at `http://neo4j:7474`, at a sibling on
the docker network, or at `http://169.254.169.254`, the response status and error
text are enough to read the answer back out, and the metadata endpoint hands out
credentials for the whole cloud account.

`claude-bridge.egress_policy` already classifies internal addresses for the
agent's egress allowlist. This module is the same judgement asked in the other
direction — "may the server fetch this?" — and it lives in `shared` because three
services need it. The two are deliberately separate: egress policy answers what an
AGENT may reach and is a product feature; this answers what the SERVER may be
talked into reaching and is a security boundary.

## The policy

Internal addresses are refused by default, and an operator may open specific ones
through `AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL`. That order is deliberate (user
decision, 2026-08-13): an on-prem GitLab on `10.x` is a legitimate deployment, so
the escape hatch has to exist — but making every install permissive so that a
minority need not configure anything is the wrong way round.

The cloud metadata addresses are the one thing no configuration may open. Allowing
a private range is a deployment shape; naming the metadata endpoint is not, and an
allowlist entry that covers it can only be an attack or an accident.

## Two things that are easy to get wrong

**Judge the address, not the text.** `internal.example.com` is an ordinary-looking
public hostname that can resolve to `10.1.2.3`. The name has to be resolved and
the resulting addresses judged.

**Judge every answer, not the first.** A host may return one public and one
private record. Accepting on `resolved[0]` makes the outcome depend on record
order — which whoever controls that DNS also controls.

Neither closes DNS rebinding: the name can resolve differently between this check
and the request. Fixing that requires pinning the checked address into the
connection itself, which is a bigger change than this guard; the guard raises the
cost of the attack from "type a URL" to "control a DNS server and win a race", and
that limit is stated here rather than left for someone to assume away.
"""

from __future__ import annotations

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
]

#: Env var an operator uses to open specific internal hosts or ranges.
ALLOWLIST_ENV = "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL"

#: Link-local addresses that cloud providers use to serve instance credentials.
#: Never openable — see the module docstring.
METADATA_ADDRESSES = frozenset({
    "169.254.169.254",   # AWS, GCP, Azure, DigitalOcean, OpenStack
    "fd00:ec2::254",     # AWS IPv6
})

_ALLOWED_SCHEMES = frozenset({"http", "https"})

Resolver = Callable[[str], list[str]]


class OutboundUrlRefusedError(Exception):
    """Raised when a user-supplied URL must not be fetched.

    Carries the reason, because the person who trips this most often is not an
    attacker but an on-prem administrator whose GitLab is legitimately on a
    private range — and a bare refusal leaves them guessing.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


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
    # getaddrinfo's sockaddr is (host, port) for v4 and a 4-tuple for v6; the
    # first element is the address in both, and it is typed as str | int.
    return [str(info[4][0]) for info in socket.getaddrinfo(host, None)]


def allowed_internal_from_env(env: dict[str, str] | None = None) -> frozenset[str]:
    """Read the operator's allowlist: comma-separated hosts and/or CIDRs."""
    raw = (env or os.environ).get(ALLOWLIST_ENV, "")
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def _is_metadata(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return str(ip) in METADATA_ADDRESSES


def _is_internal(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip.is_loopback
        or ip.is_private       # RFC1918 and IPv6 fc00::/7; also covers 0.0.0.0
        or ip.is_link_local    # 169.254/16, fe80::/10
        or ip.is_reserved
        or ip.is_multicast
    )


def _covered_by_allowlist(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    host: str,
    allowed: Iterable[str],
) -> bool:
    for entry in allowed:
        if entry.lower() == host.lower():
            return True
        try:
            if ip in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue  # a hostname entry that did not match; not a CIDR
    return False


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
    ok, reason, _temporary = _evaluate(
        url, allowed_internal=allowed_internal, resolver=resolver,
    )
    return ok, reason


def _evaluate(
    url: str,
    *,
    allowed_internal: Iterable[str] | None = None,
    resolver: Resolver | None = None,
) -> tuple[bool, str, bool]:
    """``(ok, reason, temporary)`` — the third value is decided HERE, once.

    It travels as a field rather than being recovered later by inspecting
    ``reason``: a substring standing in for a field is a defect this repository has
    paid for repeatedly, and a refusal's wording is exactly the kind of text somebody
    improves without knowing anyone parses it.

    ``temporary`` is True for exactly one thing — the resolver did not answer. Every
    other refusal is a statement about the ADDRESS and is permanent until a human
    changes something.
    """
    allowed = frozenset(allowed_internal) if allowed_internal is not None else allowed_internal_from_env()
    resolve = resolver or _default_resolver

    parsed = urlparse(url)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        return False, (
            f"only http and https may be fetched, got "
            f"{parsed.scheme or 'no scheme'!r} in {url!r}"
        ), False
    host = parsed.hostname
    if not host:
        return False, f"no host in {url!r}", False

    try:
        addresses = resolve(host)
    except OSError as exc:
        # No evidence means no permission: an unresolvable name is refused rather
        # than passed through to fail later, where the failure would be reported
        # as an outage instead of a rejected address.
        #
        # WHICH refusal matters, because the two ask for opposite actions. A name
        # that does not exist is a configuration error somebody must fix; a resolver
        # answering "try again" is our own outage they must wait out. Reporting the
        # second as the first sent an operator to check a Redmine URL that was
        # correct all along (2026-09-10, ticket-source-poll).
        if _is_temporary_resolution_failure(exc):
            return False, (
                f"could not resolve {host!r} right now ({exc}). This is a TEMPORARY "
                f"name-resolution failure: the resolver did not answer, which says "
                f"nothing about the address itself. The fetch is refused because an "
                f"address that could not be evaluated is never fetched — retry "
                f"rather than changing the configuration."
            ), True
        return False, f"could not resolve {host!r} ({exc})", False
    if not addresses:
        return False, f"could not resolve {host!r} (no addresses)", False

    for raw in addresses:
        try:
            ip = ipaddress.ip_address(raw.split("%", 1)[0])  # strip zone id
        except ValueError:
            return False, f"{host!r} resolved to an unusable address {raw!r}", False

        if _is_metadata(ip):
            return False, (
                f"{host!r} resolves to {ip}, the cloud metadata endpoint. This is "
                f"refused unconditionally and cannot be permitted through "
                f"{ALLOWLIST_ENV} — it serves credentials for the whole account."
            ), False
        if _is_internal(ip) and not _covered_by_allowlist(ip, host, allowed):
            return False, (
                f"{host!r} resolves to {ip}, an internal address, and the server "
                f"does not fetch internal addresses by default. If this host is "
                f"genuinely yours (an on-prem forge, for example), add it or its "
                f"range to {ALLOWLIST_ENV} — e.g. "
                f"{ALLOWLIST_ENV}={host} or {ALLOWLIST_ENV}=10.0.0.0/8."
            ), False

    return True, "", False


def assert_fetchable(
    url: str,
    *,
    allowed_internal: Iterable[str] | None = None,
    resolver: Resolver | None = None,
) -> None:
    """Raise :class:`OutboundUrlRefusedError` unless the server may fetch ``url``."""
    ok, reason, temporary = _evaluate(
        url, allowed_internal=allowed_internal, resolver=resolver,
    )
    if ok:
        return
    raise (OutboundUrlUnresolvedError if temporary else OutboundUrlRefusedError)(reason)
