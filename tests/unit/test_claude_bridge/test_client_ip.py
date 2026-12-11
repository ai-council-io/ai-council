"""Tests for X-Forwarded-For-aware client IP resolution."""

from __future__ import annotations

import pytest
from claude_bridge.client_ip import extract_client_ip, parse_trusted_networks


class TestParseTrustedNetworks:
    def test_default_private_ranges(self) -> None:
        nets = parse_trusted_networks(
            "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
        )
        assert len(nets) == 4

    def test_skips_blank_entries(self) -> None:
        nets = parse_trusted_networks(" 10.0.0.0/8 , , 192.168.0.0/16 ,")
        assert len(nets) == 2

    def test_empty_string_returns_empty(self) -> None:
        assert parse_trusted_networks("") == []
        assert parse_trusted_networks("   ") == []

    def test_invalid_cidr_raises(self) -> None:
        with pytest.raises(ValueError):
            parse_trusted_networks("not-a-cidr")

    def test_single_host_cidr(self) -> None:
        nets = parse_trusted_networks("192.168.1.5/32")
        assert len(nets) == 1


class TestExtractClientIp:
    @pytest.fixture
    def trusted(self) -> list:
        return parse_trusted_networks("127.0.0.0/8,172.16.0.0/12,192.168.0.0/16")

    def test_no_xff_returns_peer(self, trusted: list) -> None:
        assert extract_client_ip("172.18.0.20", None, trusted) == "172.18.0.20"

    def test_empty_xff_returns_peer(self, trusted: list) -> None:
        assert extract_client_ip("172.18.0.20", "", trusted) == "172.18.0.20"

    def test_trusted_peer_uses_xff(self, trusted: list) -> None:
        # nginx in Docker network → real client IP from XFF
        assert extract_client_ip("172.18.0.20", "203.0.113.5", trusted) == "203.0.113.5"

    def test_loopback_peer_uses_xff(self, trusted: list) -> None:
        assert extract_client_ip("127.0.0.1", "8.8.8.8", trusted) == "8.8.8.8"

    def test_untrusted_peer_ignores_xff(self, trusted: list) -> None:
        # Public peer cannot be trusted to set XFF — keep its real address
        assert extract_client_ip("8.8.8.8", "1.2.3.4", trusted) == "8.8.8.8"

    def test_xff_chain_uses_leftmost(self, trusted: list) -> None:
        # XFF can be a chain "client, proxy1, proxy2" — leftmost is the original
        assert (
            extract_client_ip("172.18.0.20", "203.0.113.5, 10.0.0.1, 172.18.0.20", trusted)
            == "203.0.113.5"
        )

    def test_xff_with_whitespace(self, trusted: list) -> None:
        assert extract_client_ip("172.18.0.20", "  203.0.113.5  ", trusted) == "203.0.113.5"

    def test_xff_only_commas_falls_back(self, trusted: list) -> None:
        assert extract_client_ip("172.18.0.20", " , , ", trusted) == "172.18.0.20"

    def test_unknown_peer_string_treated_as_untrusted(self, trusted: list) -> None:
        # ws.remote_address can be None → "unknown" sentinel; never treat as trusted
        assert extract_client_ip("unknown", "1.2.3.4", trusted) == "unknown"

    def test_no_trusted_networks_never_uses_xff(self) -> None:
        assert extract_client_ip("172.18.0.20", "1.2.3.4", []) == "172.18.0.20"
