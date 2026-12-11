"""Resolve the public ``(scheme, host)`` the operator reached Council at.

Shared by every bootstrap one-liner the gateway hands out (Developer VMs in
``routes/vms.py``, hooks install at ``routes/profile.py``) so the snippet's
download URL points back at the SAME origin that served the UI.

Sourcing the origin from a static ``ui_base_url`` proved fragile — it shipped
as ``localhost`` in at least one deployment, so snippet fetches hit
``https://localhost/...`` even though the operator was on a real FQDN. Reading
the request's forwarded host makes the snippet self-configuring for any domain
(incl. multi-domain / preview deployments) with no env var to get wrong.

Lives at the top level (not under ``routes/``) so callers don't import the
heavyweight ``routes/vms.py`` (orchestrator/state protos) just for this.
"""
from __future__ import annotations

from fastapi import Request

from api_gateway.config import Settings


def host_is_loopback(host: str) -> bool:
    """True when ``host`` denotes the local machine.

    Drives the ``http`` scheme default for local docker-compose smokes while
    every real FQDN deployment stays on ``https`` — matching
    ``install-council-agent.sh``'s contract (https is the production default;
    http is a local-only escape hatch). Tolerates an attached ``:port`` and
    bracketed IPv6 (``[::1]:8080``).
    """
    h = host.strip().lower()
    if h.startswith("["):  # [::1]:8080 → ::1
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:  # bare host:port → host (not unbracketed IPv6)
        h = h.split(":", 1)[0]
    if h in {"localhost", "127.0.0.1", "0.0.0.0", "::1"}:
        return True
    if h.startswith("127."):
        return True
    return h.endswith(".localhost") or h.endswith(".local")


def resolve_council_origin(request: Request) -> tuple[str, str]:
    """Derive the ``(scheme, host)`` the operator used to reach Council.

    Host precedence: ``X-Forwarded-Host`` (first hop) → ``Host`` header →
    Starlette's parsed netloc. Scheme is ``https`` unless the host is
    loopback/local, because the UI's reverse proxy terminates TLS and rewrites
    ``X-Forwarded-Proto`` to its own upstream (http) — trusting it would
    mislabel every FQDN deployment as http.

    Returns ``("", "")`` when no host can be determined; the caller then falls
    back to ``settings.ui_base_url`` (see :func:`council_origin`) and finally a
    placeholder.
    """
    fwd_host = request.headers.get("x-forwarded-host", "")
    host = fwd_host.split(",", 1)[0].strip() if fwd_host else ""
    if not host:
        host = (request.headers.get("host") or "").strip()
    if not host:
        host = (request.url.netloc or request.url.hostname or "").strip()
    if not host:
        return "", ""
    scheme = "http" if host_is_loopback(host) else "https"
    return scheme, host


def council_origin(request: Request, settings: Settings) -> tuple[str, str]:
    """:func:`resolve_council_origin` with the ``ui_base_url`` fallback applied.

    Request-derived wins (the static setting is what drifted to localhost); the
    setting is only used when the request carries no host. An empty result
    leaves the caller to render a ``<COUNCIL_HOST>`` placeholder.
    """
    scheme, host = resolve_council_origin(request)
    if not host and settings.ui_base_url:
        base = settings.ui_base_url.rstrip("/")
        scheme, host = base.split("://", 1) if "://" in base else ("https", base)
    return scheme, host
