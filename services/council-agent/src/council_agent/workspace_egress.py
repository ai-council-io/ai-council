"""Council-egress translation for the in-container worker (Model B).

The worker runs inside the task's sysbox container, so every Council address it
was handed on the VM host has to survive a change of network namespace. Two
distinct things can go wrong there, and this module owns both:

* **loopback** — an address given as ``localhost``/``127.0.0.1`` (the
  local-dogfood case where Council is co-located on the VM) means the container
  itself once it crosses the boundary. :func:`rewrite_localhost` rewrites it to
  ``host.docker.internal``.
* **name resolution** — a container inherits neither the host's ``/etc/hosts``
  nor, in general, its resolver: dockerd replaces a loopback stub resolver with
  its upstreams. So a Council hostname the HOST maps to a LAN address can resolve
  to something else entirely (or to nothing) inside the container, and the
  connection fails before a packet ever reaches Council.
  :func:`container_host_entries` closes that by mirroring the host's own answer
  into the container as ``--add-host`` entries.

Mirroring the ANSWER rather than rewriting the URL is deliberate: substituting an
IP into the URL would break TLS SNI and certificate validation. The name stays;
only what it resolves to is carried across.

Both helpers are pure given an injected resolver — unit-tested without docker.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

# Hostnames that mean "this host" and therefore don't resolve from inside a
# container. Rewritten to the docker host-gateway alias.
_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
HOST_GATEWAY_ALIAS = "host.docker.internal"
#: Docker's magic ``--add-host`` value for "the host this container runs on".
#: Docker Engine does NOT provide ``host.docker.internal`` on Linux unless it is
#: asked to (Docker Desktop does) — without an explicit entry the alias
#: :func:`rewrite_localhost` produces resolves to nothing at all.
HOST_GATEWAY_VALUE = "host-gateway"


def to_container_host(host: str) -> str:
    """Map a loopback host to ``host.docker.internal``; leave anything else.

    A bare host (no port). For ``council_host`` style ``host:port`` use
    :func:`rewrite_localhost` on the whole string instead.
    """
    return HOST_GATEWAY_ALIAS if host.strip().lower() in _LOOPBACK_HOSTS else host


# Match a loopback host only when it's a URL/authority host: preceded by ``//``,
# ``@``, whitespace, ``"`` or ``=``, and followed by ``:``/``/``/quote/EOL — so
# we never touch it mid-identifier (e.g. ``localhostage``) or inside a path.
_LOOPBACK_URL_RE = re.compile(
    r"(?P<pre>//|@|[\s\"'=])(?P<host>localhost|127\.0\.0\.1)(?P<post>[:/\"'\s]|$)",
)


def rewrite_localhost(text: str) -> str:
    """Rewrite loopback hosts in URLs/authorities to ``host.docker.internal``.

    Conservative: only rewrites a loopback token that sits in URL/authority
    position (after ``//``/``@``/quote/``=``/space), so JSON like
    ``"url": "http://localhost:8090/mcp"`` becomes
    ``"url": "http://host.docker.internal:8090/mcp"`` while ordinary text and
    paths are untouched. Idempotent (``host.docker.internal`` has no loopback
    token to match again).
    """
    return _LOOPBACK_URL_RE.sub(
        lambda m: f"{m.group('pre')}{HOST_GATEWAY_ALIAS}{m.group('post')}",
        text,
    )


#: Resolves a hostname the way the VM HOST resolves it — ``/etc/hosts``, nsswitch,
#: whatever resolver systemd hands the box. Returns ``None`` when the name has no
#: answer. Injected in tests; the default does real I/O, so callers run it off the
#: event loop.
Resolver = Callable[[str], "str | None"]


def resolve_on_host(host: str) -> str | None:
    """The host's own answer for ``host``, IPv4 preferred, or ``None``."""
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except OSError:
        return None
    for family in (socket.AF_INET, socket.AF_INET6):
        for info in infos:
            if info[0] == family:
                addr = info[4][0]
                if isinstance(addr, str) and addr:
                    return addr
    return None


def host_of(value: str) -> str:
    """The bare host of a URL, an ``host:port`` authority, or a bare host.

    Returns ``""`` when nothing host-shaped is there. Tolerant on purpose: the
    inputs are operator-written config values, and one unparseable entry must
    never cost the container its other host mappings.
    """
    text = value.strip()
    if not text:
        return ""
    if "//" in text:
        try:
            host = urlsplit(text).hostname
        except ValueError:
            return ""
        return host or ""
    # Bare authority. rpartition so an IPv6 literal without brackets does not
    # get chopped at its first colon by a naive split.
    if text.startswith("["):
        return text.partition("]")[0].lstrip("[")
    head, sep, tail = text.rpartition(":")
    if sep and tail.isdigit():
        return head
    return text


def is_loopback_host(host: str) -> bool:
    """Whether ``host`` names this machine — by name or by literal address."""
    text = host.strip().lower()
    if not text:
        return False
    return text in _LOOPBACK_HOSTS or _is_loopback_ip(text)


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _is_loopback_ip(addr: str) -> bool:
    try:
        return ipaddress.ip_address(addr).is_loopback
    except ValueError:
        return False


def container_host_entries(
    values: Iterable[str],
    *,
    resolver: Resolver | None = None,
) -> list[str]:
    """``--add-host`` entries that give the container the HOST's view of Council.

    ``values`` are URLs or ``host[:port]`` authorities the worker will call from
    inside the container (its MCP endpoint, the convention hooks' REST base).
    Each hostname is resolved HERE, on the VM host, and returned as
    ``name:address`` so docker writes it into the container's ``/etc/hosts``. The
    container then reaches exactly what the mentor reaches, whether the host's
    answer comes from ``/etc/hosts``, a split-horizon resolver, or plain DNS.

    ``host.docker.internal:host-gateway`` is ALWAYS first: it is the only thing
    :func:`rewrite_localhost` emits, and Docker Engine on Linux does not provide
    that alias unless asked.

    Skipped, never fatal:

    * IP literals — nothing to resolve, and an entry would be a no-op;
    * loopback NAMES (``localhost``) — mapping those inside a container would
      break its own loopback; :func:`rewrite_localhost` already handles them;
    * names with no answer on the host — the host cannot reach them either, so
      there is no view to mirror and inventing one would hide the real fault.

    A name that the host resolves to a LOOPBACK address means "Council is
    co-located on this VM", so it is mapped to the host gateway rather than to
    127.0.0.1, which inside the container would point at the container itself.

    Order is stable and the first answer for a name wins, so the result is
    deterministic for a given config — a container recreated with the same
    config gets the same argv.
    """
    # Looked up here, not bound as a default argument: a default is captured at
    # import time, which would silently pin the real resolver in place.
    resolve = resolver if resolver is not None else resolve_on_host
    entries = [f"{HOST_GATEWAY_ALIAS}:{HOST_GATEWAY_VALUE}"]
    seen = {HOST_GATEWAY_ALIAS}
    for value in values:
        host = host_of(value or "")
        if not host or host in seen:
            continue
        lowered = host.lower()
        if lowered in _LOOPBACK_HOSTS or _is_ip_literal(host):
            seen.add(host)
            continue
        address = resolve(host)
        seen.add(host)
        if not address:
            continue
        if _is_loopback_ip(address):
            address = HOST_GATEWAY_VALUE
        entries.append(f"{host}:{address}")
    return entries
