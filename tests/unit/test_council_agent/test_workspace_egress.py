"""Unit tests for Council-egress rewrites (Model B in-container worker)."""
from __future__ import annotations

import pytest
from council_agent.workspace_egress import (
    HOST_GATEWAY_ALIAS,
    HOST_GATEWAY_VALUE,
    container_host_entries,
    host_of,
    is_loopback_host,
    rewrite_localhost,
    to_container_host,
)

_GATEWAY_ENTRY = f"{HOST_GATEWAY_ALIAS}:{HOST_GATEWAY_VALUE}"


def _resolver(answers: dict[str, str]):  # noqa: ANN202
    return lambda host: answers.get(host)


@pytest.mark.parametrize(("host", "expected"), [
    ("localhost", HOST_GATEWAY_ALIAS),
    ("127.0.0.1", HOST_GATEWAY_ALIAS),
    ("::1", HOST_GATEWAY_ALIAS),
    ("LOCALHOST", HOST_GATEWAY_ALIAS),  # case-insensitive
    ("gitlab.example.com", "gitlab.example.com"),  # remote → unchanged
    ("10.0.0.5", "10.0.0.5"),
])
def test_to_container_host(host: str, expected: str) -> None:
    assert to_container_host(host) == expected


def test_rewrite_mcp_url() -> None:
    src = '{ "mcpServers": { "ai-council": { "url": "http://localhost:8090/mcp" } } }'
    out = rewrite_localhost(src)
    assert "http://host.docker.internal:8090/mcp" in out
    assert "localhost" not in out


def test_rewrite_hooks_api_url() -> None:
    src = '{ "api_url": "http://127.0.0.1:8000", "api_token": "x" }'
    out = rewrite_localhost(src)
    assert "http://host.docker.internal:8000" in out
    assert "127.0.0.1" not in out


def test_remote_host_unchanged() -> None:
    src = '{ "url": "https://gitlab.example.com:8090/mcp" }'
    assert rewrite_localhost(src) == src


def test_does_not_touch_mid_identifier_or_paths() -> None:
    # 'localhostage' must not be rewritten; a /localhost path segment is left.
    assert rewrite_localhost("localhostage = 5") == "localhostage = 5"
    assert rewrite_localhost("path=/var/localhost/x") == "path=/var/localhost/x"


def test_idempotent() -> None:
    once = rewrite_localhost('{ "url": "http://localhost:8090/mcp" }')
    assert rewrite_localhost(once) == once


@pytest.mark.parametrize(("value", "expected"), [
    ("https://council.example.com/mcp", "council.example.com"),
    ("http://council.example.com:8090/mcp", "council.example.com"),
    ("http://user:pw@council.example.com:8090/mcp", "council.example.com"),
    ("10.0.3.1:50100", "10.0.3.1"),      # council_host authority
    ("council.example.com", "council.example.com"),
    ("[::1]:8090", "::1"),
    ("", ""),
    ("   ", ""),
])
def test_host_of(value: str, expected: str) -> None:
    assert host_of(value) == expected


@pytest.mark.parametrize(("host", "expected"), [
    ("localhost", True), ("127.0.0.1", True), ("127.0.1.5", True), ("::1", True),
    ("council.example.com", False), ("10.0.0.5", False), ("", False),
])
def test_is_loopback_host(host: str, expected: bool) -> None:
    assert is_loopback_host(host) is expected


class TestContainerHostEntries:
    """The container inherits neither the host's /etc/hosts nor its resolver, so
    the host's OWN answer is carried in as ``--add-host``."""

    def test_host_gateway_is_always_present_and_first(self) -> None:
        # Without it the alias rewrite_localhost emits resolves to nothing on
        # Linux — Docker Engine does not provide it unless asked.
        assert container_host_entries([], resolver=_resolver({}))[0] == _GATEWAY_ENTRY

    def test_name_carries_the_hosts_own_answer(self) -> None:
        entries = container_host_entries(
            ["https://council.example.com/mcp"],
            resolver=_resolver({"council.example.com": "192.168.56.104"}),
        )
        assert entries == [_GATEWAY_ENTRY, "council.example.com:192.168.56.104"]

    def test_several_values_may_share_one_name(self) -> None:
        entries = container_host_entries(
            ["https://c.example/mcp", "https://c.example"],
            resolver=_resolver({"c.example": "10.0.0.5"}),
        )
        assert entries == [_GATEWAY_ENTRY, "c.example:10.0.0.5"]

    def test_ip_literal_needs_no_entry(self) -> None:
        # Nothing to resolve — an entry would be a no-op, and inventing one
        # would only hide a routing problem behind a name.
        entries = container_host_entries(
            ["http://192.168.56.104:8090/mcp"], resolver=_resolver({}),
        )
        assert entries == [_GATEWAY_ENTRY]

    def test_loopback_name_is_left_to_the_url_rewrite(self) -> None:
        # Mapping `localhost` inside a container would break its own loopback.
        entries = container_host_entries(
            ["http://localhost:8090/mcp"], resolver=_resolver({"localhost": "127.0.0.1"}),
        )
        assert entries == [_GATEWAY_ENTRY]

    def test_a_name_the_host_maps_to_loopback_becomes_the_gateway(self) -> None:
        # Co-located Council reached through a hosts-file alias: 127.0.0.1 inside
        # the container is the container, so it has to be the host gateway.
        entries = container_host_entries(
            ["http://council.local/mcp"], resolver=_resolver({"council.local": "127.0.0.1"}),
        )
        assert entries == [_GATEWAY_ENTRY, f"council.local:{HOST_GATEWAY_VALUE}"]

    def test_unresolvable_name_is_skipped_not_fatal(self) -> None:
        # The host cannot reach it either — there is no view to mirror.
        entries = container_host_entries(["http://nope.invalid/mcp"], resolver=_resolver({}))
        assert entries == [_GATEWAY_ENTRY]

    def test_empty_and_unparseable_values_are_survivable(self) -> None:
        entries = container_host_entries(
            ["", "   ", "://", "https://good.example/mcp"],
            resolver=_resolver({"good.example": "10.0.0.9"}),
        )
        assert entries == [_GATEWAY_ENTRY, "good.example:10.0.0.9"]

    def test_order_is_stable_and_first_answer_wins(self) -> None:
        answers = iter(["10.0.0.1", "10.0.0.2"])
        entries = container_host_entries(
            ["http://a.example/mcp", "http://a.example:8000"],
            resolver=lambda _h: next(answers),
        )
        assert entries == [_GATEWAY_ENTRY, "a.example:10.0.0.1"]
