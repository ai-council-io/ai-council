"""Egress guard: which URLs may receive a MUTATING request from the AI Chat."""
from __future__ import annotations

import pytest
from claude_bridge.egress_policy import is_external_url

# The allow-list only ever matters for hosts the guard would otherwise refuse —
# i.e. internal literals. A DNS name the guard cannot resolve is external anyway
# (see the module's residual-risk note), so listing one would be a no-op.
_ALLOWED: frozenset[str] = frozenset({"localhost:8080", "10.1.2.3"})


@pytest.mark.parametrize("url", [
    "https://jira.example.com/rest/api/2/issue",
    "http://api.github.com/repos/x/y/issues",
    "https://8.8.8.8/health",
    "https://[2606:4700:4700::1111]/x",
    "https://example.com:8443/hook",
])
def test_public_hosts_are_external(url: str) -> None:
    assert is_external_url(url) is True, url


@pytest.mark.parametrize("url", [
    # loopback, by name and by literal
    "http://localhost:8000/api/v1/projects",
    "http://LOCALHOST/x",
    "http://localhost./x",
    "http://api.localhost/x",
    "http://127.0.0.1:7474/db",
    "http://127.1.2.3/x",
    "http://[::1]:8080/x",
    # RFC1918
    "http://10.0.0.5/x",
    "http://172.16.3.4/x",
    "http://172.31.255.255/x",
    "http://192.168.1.1/x",
    # link-local + cloud metadata
    "http://169.254.169.254/latest/meta-data/",
    "http://[fe80::1]/x",
    # unique-local IPv6
    "http://[fd00::1]/x",
    # unspecified
    "http://0.0.0.0:8000/x",
    "http://[::]/x",
])
def test_internal_hosts_are_not_external(url: str) -> None:
    assert is_external_url(url) is False, url


@pytest.mark.parametrize("url", [
    # Integer / hex-encoded 127.0.0.1 — a classic SSRF filter bypass.
    "http://2130706433/x",
    "http://0x7f000001/x",
    "http://017700000001/x",
])
def test_obfuscated_loopback_literals_are_not_external(url: str) -> None:
    assert is_external_url(url) is False, url


@pytest.mark.parametrize("url", [
    "ftp://example.com/x",
    "file:///etc/passwd",
    "gopher://example.com/",
    "not a url",
    "",
    "https://",
])
def test_non_http_or_unparseable_is_not_external(url: str) -> None:
    """Fail closed: anything we cannot prove is an external http(s) URL."""
    assert is_external_url(url) is False, url


def test_admin_allow_list_overrides_internal_deny() -> None:
    """A Jira reached through a tunnel on localhost is why the allow-list exists."""
    assert is_external_url("http://localhost:8080/rest/api/2/issue", _ALLOWED) is True


def test_allow_list_entry_with_port_does_not_match_other_ports() -> None:
    assert is_external_url("http://localhost:9090/x", _ALLOWED) is False


def test_allow_list_is_case_insensitive() -> None:
    assert is_external_url("http://LOCALHOST:8080/x", _ALLOWED) is True


def test_allow_list_host_entry_matches_any_port() -> None:
    assert is_external_url("http://10.1.2.3/x", _ALLOWED) is True
    assert is_external_url("https://10.1.2.3:8443/x", _ALLOWED) is True


def test_unlisted_internal_host_still_denied_with_allow_list_present() -> None:
    assert is_external_url("http://127.0.0.1:8080/x", _ALLOWED) is False
    assert is_external_url("http://10.9.9.9/x", _ALLOWED) is False


def test_url_looking_token_detection() -> None:
    from claude_bridge.egress_policy import looks_like_url

    assert looks_like_url("https://x.com/y") is True
    assert looks_like_url("http://x.com") is True
    assert looks_like_url("-X") is False
    assert looks_like_url("Authorization: Bearer x") is False
    assert looks_like_url("example.com") is False
