"""Resolve real client IP from peer address + X-Forwarded-For header."""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

IpNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_trusted_networks(spec: str) -> list[IpNetwork]:
    """Parse a comma-separated CIDR list into network objects.

    Empty / whitespace entries are skipped. Invalid entries raise ``ValueError``.
    """
    networks: list[IpNetwork] = []
    for raw in spec.split(","):
        cidr = raw.strip()
        if not cidr:
            continue
        networks.append(ipaddress.ip_network(cidr, strict=False))
    return networks


def _is_trusted(peer_ip: str, trusted: Iterable[IpNetwork]) -> bool:
    try:
        addr = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    return any(addr in net for net in trusted)


def extract_client_ip(
    peer_ip: str,
    forwarded_for: str | None,
    trusted_networks: Iterable[IpNetwork],
) -> str:
    """Return the real client IP, honoring X-Forwarded-For from trusted peers.

    If ``peer_ip`` matches one of the trusted networks and ``forwarded_for``
    is set, the leftmost entry of XFF (the original client) is returned.
    Otherwise the peer IP is returned unchanged.
    """
    if not forwarded_for or not _is_trusted(peer_ip, trusted_networks):
        return peer_ip
    for raw in forwarded_for.split(","):
        candidate = raw.strip()
        if candidate:
            return candidate
    return peer_ip
