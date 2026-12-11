"""Tests for api_gateway.origin — shared council-origin resolution.

These helpers moved out of routes/vms.py (so routes/profile.py can reuse them
without importing the heavyweight VM router); covering them directly here.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import cast

from api_gateway.config import Settings
from api_gateway.origin import council_origin, host_is_loopback, resolve_council_origin
from fastapi import Request


def _req(headers: dict[str, str], *, netloc: str = "", hostname: str = "") -> Request:
    stub = SimpleNamespace(
        headers=headers,
        url=SimpleNamespace(netloc=netloc, hostname=hostname),
    )
    return cast(Request, stub)


def _settings(ui_base_url: str) -> Settings:
    return cast(Settings, SimpleNamespace(ui_base_url=ui_base_url))


class TestHostIsLoopback:
    def test_loopback_hosts(self) -> None:
        for h in (
            "localhost", "127.0.0.1", "0.0.0.0", "::1", "127.5.5.5",
            "[::1]:8080", "localhost:8080", "foo.localhost", "bar.local",
        ):
            assert host_is_loopback(h) is True, h

    def test_fqdn_and_lan_hosts(self) -> None:
        for h in ("council.example.com", "example.com", "10.0.0.5", "192.168.1.1:443"):
            assert host_is_loopback(h) is False, h


class TestResolveCouncilOrigin:
    def test_forwarded_host_is_https(self) -> None:
        assert resolve_council_origin(
            _req({"x-forwarded-host": "council.example.com"}),
        ) == ("https", "council.example.com")

    def test_forwarded_host_takes_first_hop(self) -> None:
        assert resolve_council_origin(
            _req({"x-forwarded-host": "a.example.com, b.example.com"}),
        ) == ("https", "a.example.com")

    def test_falls_back_to_host_header(self) -> None:
        assert resolve_council_origin(
            _req({"host": "h.example.com"}),
        ) == ("https", "h.example.com")

    def test_falls_back_to_url_netloc(self) -> None:
        assert resolve_council_origin(
            _req({}, netloc="n.example.com"),
        ) == ("https", "n.example.com")

    def test_loopback_uses_http(self) -> None:
        assert resolve_council_origin(
            _req({"x-forwarded-host": "localhost:8080"}),
        ) == ("http", "localhost:8080")

    def test_no_host_returns_empty(self) -> None:
        assert resolve_council_origin(_req({})) == ("", "")


class TestCouncilOrigin:
    def test_request_wins_over_setting(self) -> None:
        assert council_origin(
            _req({"x-forwarded-host": "council.example.com"}),
            _settings("https://fallback.example.com"),
        ) == ("https", "council.example.com")

    def test_ui_base_url_fallback_when_no_host(self) -> None:
        assert council_origin(
            _req({}),
            _settings("https://fallback.example.com"),
        ) == ("https", "fallback.example.com")

    def test_ui_base_url_without_scheme_defaults_https(self) -> None:
        assert council_origin(
            _req({}),
            _settings("fallback.example.com"),
        ) == ("https", "fallback.example.com")

    def test_no_host_no_fallback(self) -> None:
        assert council_origin(_req({}), _settings("")) == ("", "")
