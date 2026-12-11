"""Where the operator-profile AI Chat may send a MUTATING request.

The chat's ``claude`` runs UNSANDBOXED as the host bridge user, on a machine that
can reach the Council's own internal network (api-gateway, Neo4j, Temporal, the
databases). The operator profile lets the model POST / PUT / DELETE, which is the
whole point — create a Jira ticket, fire a webhook — but a mutating request aimed
at ``http://localhost:8000`` or ``http://10.x`` would be the model driving OUR
services with the bridge's ambient network position. That matters because the
chat ingests untrusted text (``WebFetch`` / ``curl`` pull external pages), so the
attacker who controls that text controls the request.

Hence: mutating requests are allowed only to hosts that are provably NOT internal.
Read-only fetches are unaffected — they may still reach internal URLs, exactly as
``WebFetch`` always could.

An administrator can re-open specific internal hosts via
``AI_COUNCIL_BRIDGE_OPERATOR_ALLOWED_INTERNAL_HOSTS`` (``host`` or ``host:port``),
which is how a Jira reached through an SSH tunnel on ``localhost:8080`` keeps
working.

RESIDUAL RISK — read before relying on this
-------------------------------------------
The guard inspects the URL's host **literal**. It does not resolve DNS, so a
public name that resolves to ``10.0.0.5`` passes, and DNS rebinding between this
check and curl's own connect is not addressed. Integer / hex / octal encodings of
loopback are normalised, but this is still a string-level filter. It is the same
"best-effort guardrail over a cooperative model, not an OS sandbox" posture the
Bash gate documents. The real boundary is an egress proxy or a network namespace
with an allow-list — this module only removes the trivially-reachable internal
surface.
"""
from __future__ import annotations

import ipaddress
import re
from typing import Final
from urllib.parse import urlsplit

_HTTP_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})

# A token is a URL candidate only with an explicit http(s) scheme. Bare
# ``example.com`` is deliberately NOT a URL here: the operator gate must be able
# to prove a mutating request's destination, and a scheme-less token cannot be
# told apart from a header value or a form field.
_URL_RE: Final[re.Pattern[str]] = re.compile(r"^https?://", re.IGNORECASE)

# Decimal (``2130706433``), hex (``0x7f000001``) and octal (``017700000001``)
# spellings of an IPv4 address. curl and the resolver accept all three, so a
# host-literal filter that only understands dotted-quad is trivially bypassed.
_DECIMAL_HOST_RE: Final[re.Pattern[str]] = re.compile(r"^\d+$")
_HEX_HOST_RE: Final[re.Pattern[str]] = re.compile(r"^0x[0-9a-f]+$", re.IGNORECASE)
_OCTAL_HOST_RE: Final[re.Pattern[str]] = re.compile(r"^0[0-7]+$")

_MAX_IPV4: Final[int] = 0xFFFFFFFF


def looks_like_url(token: str) -> bool:
    """True iff ``token`` is an http(s) URL — the shape the gate can reason about."""
    return bool(_URL_RE.match(token))


def _host_as_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse ``host`` as an IP literal, including the non-dotted IPv4 spellings.

    Returns ``None`` when the host is a DNS name (which this module cannot
    resolve — see the module docstring's residual-risk note).
    """
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    as_int: int | None = None
    # Octal is checked before decimal: ``017700000001`` matches BOTH patterns,
    # and reading it as decimal yields a number above the IPv4 range, which would
    # silently classify loopback as "not an IP" and let it through.
    if _OCTAL_HOST_RE.match(host):
        as_int = int(host, 8)
    elif _DECIMAL_HOST_RE.match(host):
        as_int = int(host, 10)
    elif _HEX_HOST_RE.match(host):
        as_int = int(host, 16)
    if as_int is None or not 0 <= as_int <= _MAX_IPV4:
        return None
    return ipaddress.IPv4Address(as_int)


def _is_internal_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Loopback, RFC1918 / unique-local, link-local (incl. cloud metadata), and
    the unspecified / reserved / multicast ranges — everything that can only
    address this host or this network."""
    return (
        ip.is_loopback
        or ip.is_private          # RFC1918 + IPv6 fc00::/7; also covers 0.0.0.0
        or ip.is_link_local       # 169.254/16 (169.254.169.254), fe80::/10
        or ip.is_unspecified
        or ip.is_reserved
        or ip.is_multicast
    )


def is_external_url(url: str, allowed_internal: frozenset[str] = frozenset()) -> bool:
    """True iff a mutating request to ``url`` may leave this host.

    Fail closed: a non-http(s) scheme, an unparseable URL, or a missing host all
    return ``False``. ``allowed_internal`` entries (``host`` or ``host:port``,
    compared case-insensitively) override the internal-range deny — a ``host``
    entry matches on any port, a ``host:port`` entry only on that port.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() not in _HTTP_SCHEMES:
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        return False

    if allowed_internal:
        allowed = {entry.strip().lower() for entry in allowed_internal if entry.strip()}
        if host in allowed:
            return True
        try:
            port = parts.port
        except ValueError:
            return False  # malformed port → cannot reason → fail closed
        if port is not None and f"{host}:{port}" in allowed:
            return True

    if host == "localhost" or host.endswith(".localhost"):
        return False
    ip = _host_as_ip(host)
    if ip is not None:
        return not _is_internal_ip(ip)
    # A DNS name we cannot resolve here. Treated as external — see the module
    # docstring: resolving would not close the rebinding hole anyway.
    return True


__all__ = ["is_external_url", "looks_like_url"]
