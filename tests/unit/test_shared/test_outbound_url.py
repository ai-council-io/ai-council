"""The server must not be talked into fetching its own network (AM-1.6.c-1).

Some outgoing URLs are supplied by a user: their GitLab origin
(`forge_credential.base_url`, ADR-062), their SonarQube. The server then fetches
that address to check it is reachable. Without a check on WHERE it points, an
authenticated user can aim it at `http://neo4j:7474`, at another service on the
docker network, or at `http://169.254.169.254` — the cloud metadata endpoint that
hands out credentials for the cloud account itself. The response code and error
text are enough to read the result back out.

The pieces existed: `claude-bridge/egress_policy.py` already classifies internal
addresses. They were never applied to the integrations that take a URL from a
user, which is exactly why the roadmap files item 116 as EXTEND rather than BUILD.

Two decisions shape these tests, both taken deliberately (user, 2026-08-13):

* **Internal is refused by default, with an explicit escape hatch.** A company
  whose GitLab genuinely lives on `10.x` opens its own range in configuration,
  once. Refusing by default and letting them opt in is the fail-closed order; the
  reverse leaves every install open so that a minority need not configure.
* **The cloud metadata address is never openable**, by any configuration. No
  forge, no scanner, no ticketing system has ever lived at `169.254.169.254`, so
  an allowlist entry naming it can only be an attack or a mistake.

The refusal has to explain itself, because the person who trips it most often is
not an attacker — it is an on-prem administrator whose legitimate GitLab is on a
private range, and a bare "refused" leaves them guessing.
"""

from __future__ import annotations

import asyncio
import socket
from threading import Event

import pytest
from ai_council_shared import outbound_url
from ai_council_shared.outbound_url import (
    METADATA_ADDRESSES,
    OutboundUrlRefusedError,
    OutboundUrlUnresolvedError,
    assert_fetchable,
    check_outbound_url,
)


def _resolver(mapping: dict[str, list[str]]):
    """Stand in for DNS. Checking the hostname text alone is not enough."""

    def resolve(host: str) -> list[str]:
        if host not in mapping:
            msg = f"unknown host {host}"
            raise OSError(msg)
        return mapping[host]

    return resolve


PUBLIC = _resolver({"gitlab.example.com": ["93.184.216.34"]})


# ---------------------------------------------------------------------------
# The happy path stays open
# ---------------------------------------------------------------------------


def test_a_public_forge_is_allowed() -> None:
    ok, reason = check_outbound_url("https://gitlab.example.com/api/v4", resolver=PUBLIC)
    assert ok, reason


def test_a_public_forge_on_a_custom_port_is_allowed() -> None:
    ok, _ = check_outbound_url("https://gitlab.example.com:8443/", resolver=PUBLIC)
    assert ok


# ---------------------------------------------------------------------------
# The address, not the text, is what gets judged
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "resolved"),
    [
        ("http://neo4j:7474", ["172.18.0.5"]),          # a sibling on the docker network
        ("http://10.0.0.5/api/v4", ["10.0.0.5"]),        # RFC1918 directly
        ("http://127.0.0.1:8000/", ["127.0.0.1"]),       # loopback
        ("http://[::1]:8000/", ["::1"]),                 # loopback, v6
        ("http://169.254.169.254/latest/meta-data/", ["169.254.169.254"]),
    ],
)
def test_internal_targets_are_refused_by_default(url: str, resolved: list[str]) -> None:
    host = url.split("//", 1)[1].split("/", 1)[0].rsplit(":", 1)[0].strip("[]")
    ok, reason = check_outbound_url(url, resolver=_resolver({host: resolved}))
    assert not ok
    assert reason, "a refusal with no reason leaves an on-prem admin guessing"


def test_a_public_name_resolving_to_a_private_address_is_still_refused() -> None:
    """The whole reason DNS has to be resolved rather than the name inspected.

    `internal.example.com` looks like an ordinary public hostname. Judging the
    text would let it through; judging the address it resolves to does not.
    """
    ok, reason = check_outbound_url(
        "https://internal.example.com/api/v4",
        resolver=_resolver({"internal.example.com": ["10.1.2.3"]}),
    )
    assert not ok
    assert "10.1.2.3" in reason, f"the refusal should name what it resolved to: {reason}"


def test_a_host_with_one_public_and_one_private_record_is_refused() -> None:
    """Refusing needs EVERY answer to be acceptable, not merely the first one.

    Checking `resolved[0]` would make the outcome depend on record order, which
    the person controlling the DNS also controls.
    """
    ok, _ = check_outbound_url(
        "https://split.example.com/",
        resolver=_resolver({"split.example.com": ["93.184.216.34", "10.0.0.9"]}),
    )
    assert not ok


def test_a_name_that_does_not_resolve_is_refused_not_allowed() -> None:
    """No evidence means no permission — the same rule the shell scripts follow."""
    ok, reason = check_outbound_url("https://nope.example.com/", resolver=_resolver({}))
    assert not ok
    assert "resolve" in reason.lower()


# ---------------------------------------------------------------------------
# The escape hatch, and its one hard limit
# ---------------------------------------------------------------------------


def test_an_allowlisted_private_range_is_permitted() -> None:
    """The on-prem case: a real GitLab on a real private network."""
    ok, reason = check_outbound_url(
        "https://gitlab.internal.corp/api/v4",
        allowed_internal=frozenset({"10.0.0.0/8"}),
        resolver=_resolver({"gitlab.internal.corp": ["10.4.5.6"]}),
    )
    assert ok, reason


def test_an_allowlisted_host_name_is_permitted() -> None:
    ok, _ = check_outbound_url(
        "https://gitlab.internal.corp/api/v4",
        allowed_internal=frozenset({"gitlab.internal.corp"}),
        resolver=_resolver({"gitlab.internal.corp": ["10.4.5.6"]}),
    )
    assert ok


def test_an_allowlist_entry_outside_its_range_does_not_leak_permission() -> None:
    ok, _ = check_outbound_url(
        "https://other.corp/",
        allowed_internal=frozenset({"10.0.0.0/8"}),
        resolver=_resolver({"other.corp": ["192.168.1.1"]}),
    )
    assert not ok


@pytest.mark.parametrize("metadata", sorted(METADATA_ADDRESSES))
def test_the_metadata_address_cannot_be_allowlisted(metadata: str) -> None:
    """The one rule no configuration may relax.

    Allowing a whole private range is a legitimate on-prem decision. Naming the
    cloud metadata endpoint is not a deployment shape — it is the one target whose
    only use is stealing the account's own credentials.
    """
    # An IPv6 literal has to be bracketed in a URL, or the port separator and the
    # address's own colons are indistinguishable.
    literal = f"[{metadata}]" if ":" in metadata else metadata
    ok, reason = check_outbound_url(
        f"http://{literal}/latest/meta-data/",
        allowed_internal=frozenset({metadata, "0.0.0.0/0", "169.254.0.0/16"}),
        resolver=_resolver({metadata: [metadata]}),
    )
    assert not ok, "an allowlist entry opened the cloud metadata endpoint"
    assert "metadata" in reason.lower()


def test_a_broad_allowlist_still_does_not_open_metadata_via_dns() -> None:
    """Same limit, reached by resolution rather than by literal address."""
    ok, _ = check_outbound_url(
        "https://harmless.example.com/",
        allowed_internal=frozenset({"0.0.0.0/0"}),
        resolver=_resolver({"harmless.example.com": ["169.254.169.254"]}),
    )
    assert not ok


# ---------------------------------------------------------------------------
# Shape of the URL itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    ["file:///etc/passwd", "gopher://x/", "ftp://x/", "://broken", "", "not a url"],
)
def test_only_http_and_https_are_fetchable(url: str) -> None:
    ok, reason = check_outbound_url(url, resolver=PUBLIC)
    assert not ok
    assert reason


# ---------------------------------------------------------------------------
# The raising form, for call sites that must not continue
# ---------------------------------------------------------------------------


def test_assert_fetchable_raises_with_a_reason_an_admin_can_act_on() -> None:
    with pytest.raises(OutboundUrlRefusedError) as exc:
        assert_fetchable(
            "https://gitlab.internal.corp/",
            resolver=_resolver({"gitlab.internal.corp": ["10.4.5.6"]}),
        )

    message = str(exc.value)
    assert "10.4.5.6" in message, "does not say what it resolved to"
    assert "AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL" in message, (
        "does not say where to permit it, so the admin cannot act on the refusal"
    )


def test_assert_fetchable_is_quiet_when_the_url_is_fine() -> None:
    assert_fetchable("https://gitlab.example.com/api/v4", resolver=PUBLIC)


@pytest.mark.asyncio
async def test_resolved_addresses_come_from_the_single_checked_answer() -> None:
    lookups: list[str] = []

    def resolve(host: str) -> list[str]:
        lookups.append(host)
        if len(lookups) > 1:
            return ["192.0.2.1"]
        return ["2606:4700:4700:0:0:0:0:1111", "8.8.8.8", "2606:4700:4700::1111"]

    addresses = await outbound_url.resolve_outbound_url(
        "https://forge.example.test:8443", allowed_internal=(), resolver=resolve,
    )

    assert lookups == ["forge.example.test"]
    assert [(ip.version, str(ip)) for ip in addresses] == [
        (6, "2606:4700:4700::1111"), (4, "8.8.8.8"),
    ]


@pytest.mark.asyncio
async def test_operator_can_allow_both_families_of_internal_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL", "10.0.0.0/8,fc00::/7")
    addresses = await outbound_url.resolve_outbound_url(
        "https://forge.internal.test",
        resolver=lambda _host: ["10.1.2.3", "fd12::1", "::ffff:10.1.2.3"],
    )
    assert [str(ip) for ip in addresses] == ["10.1.2.3", "fd12::1", "::ffff:a01:203"]


@pytest.mark.asyncio
async def test_system_lookup_preserves_the_scope_of_an_allowed_ipv6_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def getaddrinfo(host: str, port: None) -> list[tuple[int, int, int, str, tuple[str, int, int, int]]]:
        assert (host, port) == ("forge.internal.test", None)
        return [(socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("fe80::1", 0, 0, 3))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    addresses = await outbound_url.resolve_outbound_url(
        "https://forge.internal.test", allowed_internal=("forge.internal.test",),
    )
    assert [str(ip) for ip in addresses] == ["fe80::1%3"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ([], "no addresses"),
        (["8.8.8.8", "invalid"], "unusable address"),
        (["8.8.8.8", "fd12::1"], "internal address"),
        (["8.8.8.8", "::ffff:10.1.2.3"], "internal address"),
    ],
)
async def test_an_incomplete_or_disallowed_answer_yields_no_addresses(
    answer: list[str], reason: str,
) -> None:
    with pytest.raises(OutboundUrlRefusedError, match=reason) as caught:
        await outbound_url.resolve_outbound_url(
            "https://forge.example.test", allowed_internal=(), resolver=lambda _host: answer,
        )
    assert type(caught.value) is OutboundUrlRefusedError


@pytest.mark.parametrize(
    "answer", [*sorted(METADATA_ADDRESSES), "::ffff:169.254.169.254", "fd00:ec2::254%2"],
)
def test_metadata_is_refused_even_when_every_range_is_allowed(answer: str) -> None:
    with pytest.raises(OutboundUrlRefusedError, match="metadata"):
        assert_fetchable(
            "https://forge.example.test",
            allowed_internal=("0.0.0.0/0", "::/0"),
            resolver=lambda _host: ["8.8.8.8", answer],
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "error"),
    [(socket.EAI_AGAIN, OutboundUrlUnresolvedError), (socket.EAI_NONAME, OutboundUrlRefusedError)],
)
async def test_resolving_preserves_the_error_type(
    code: int, error: type[OutboundUrlRefusedError],
) -> None:
    def resolve(_host: str) -> list[str]:
        raise socket.gaierror(code, "controlled DNS error")

    with pytest.raises(error) as caught:
        await outbound_url.resolve_outbound_url("https://forge.example.test", resolver=resolve)
    assert type(caught.value) is error


@pytest.mark.asyncio
async def test_async_dns_wait_expires_while_the_resolver_is_still_running() -> None:
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = Event()

    def resolve(_host: str) -> list[str]:
        loop.call_soon_threadsafe(started.set)
        if not release.wait(5):
            pytest.fail("the resolver blocked the event loop")
        return ["8.8.8.8"]

    task = asyncio.create_task(outbound_url.resolve_outbound_url(
        "https://forge.example.test", resolver=resolve, timeout=0.5,
    ))
    try:
        with pytest.raises(OutboundUrlUnresolvedError, match="timed out"):
            await asyncio.wait_for(task, timeout=2)
        assert started.is_set(), "the test must reach the resolver before timing out"
    finally:
        release.set()
