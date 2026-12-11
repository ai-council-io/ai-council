"""Tests for geo-restriction checks."""

from __future__ import annotations

import asyncio
import logging
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from claude_bridge import geo_check
from claude_bridge.geo_check import (
    _clear_cache_for_tests,
    check_region,
    is_country_restricted,
    region_check_applies,
    targets_anthropic_api,
)


@pytest.fixture(autouse=True)
def _reset_geo_cache() -> None:
    """Drop the process-wide cache between tests so each starts cold.

    ``check_region`` memoises successful results for 5 minutes — without
    this fixture every test after the first would just see the previous
    test's cached country.
    """
    _clear_cache_for_tests()


class TestIsCountryRestricted:
    """Test country code checks against restricted list."""

    def test_restricted_countries(self) -> None:
        for code in ["CU", "IR", "KP", "SY", "RU", "BY"]:
            assert is_country_restricted(code), f"{code} should be restricted"

    def test_allowed_countries(self) -> None:
        for code in ["US", "DE", "GB", "JP", "FR", "NL", "UA", "KZ"]:
            assert not is_country_restricted(code), f"{code} should be allowed"

    def test_case_insensitive(self) -> None:
        assert is_country_restricted("ru")
        assert is_country_restricted("Ru")
        assert not is_country_restricted("us")

    def test_empty_or_none(self) -> None:
        assert not is_country_restricted("")
        assert not is_country_restricted("XX")


def _mock_client(response: MagicMock) -> AsyncMock:
    mock = AsyncMock()
    mock.get.return_value = response
    mock.__aenter__ = AsyncMock(return_value=mock)
    mock.__aexit__ = AsyncMock(return_value=False)
    return mock


def _mock_response(status_code: int, json_data: dict) -> MagicMock:
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    return resp


class TestCheckRegion:
    """Test the full geo-check flow with multi-provider fallback."""

    async def test_allowed_region(self) -> None:
        client = _mock_client(_mock_response(200, {
            "status": "success", "countryCode": "DE", "country": "Germany", "query": "1.2.3.4",
        }))
        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is True
        assert result.country_code == "DE"

    async def test_restricted_region_russia(self) -> None:
        client = _mock_client(_mock_response(200, {
            "status": "success", "countryCode": "RU", "country": "Russia", "query": "5.6.7.8",
        }))
        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is False
        assert result.country_code == "RU"
        assert "restricted" in result.reason.lower()

    async def test_restricted_region_iran(self) -> None:
        client = _mock_client(_mock_response(200, {
            "status": "success", "countryCode": "IR", "country": "Iran", "query": "9.10.11.12",
        }))
        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is False
        assert result.country_code == "IR"

    async def test_all_providers_network_error_rejects_fail_closed(self) -> None:
        """Fail-closed: when all providers are unreachable, REJECT the request.

        Audit finding N2 — the previous fail-open behavior contradicted
        the architecture's safe-default stance (see knowledge entry
        ``claude-code-bridge-architecture``).  A momentary outage of
        the 3rd-party geo APIs must not silently let a sanctioned
        region through.
        """
        client = AsyncMock()
        client.get.side_effect = Exception("Network error")
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is False
        assert result.country_code == ""
        # The reason names the cause so the UI banner is informative.
        assert "unavailable" in result.reason.lower()
        assert "fails closed" in result.reason.lower()

    async def test_client_follows_redirects(self) -> None:
        """The httpx client MUST follow redirects: providers move endpoints
        behind a 30x (freeipapi.com 302s ``/api/json``). Without this a
        reachable provider that redirects is mis-scored as down and — if it's
        the only one up — the check fails closed and locks the user out
        (2026-06-30 incident)."""
        captured: dict = {}

        def _factory(*_args: object, **kwargs: object) -> AsyncMock:
            captured.update(kwargs)
            return _mock_client(_mock_response(200, {
                "status": "success", "countryCode": "DE",
                "country": "Germany", "query": "1.2.3.4",
            }))

        with patch("claude_bridge.geo_check.httpx.AsyncClient", side_effect=_factory):
            result = await check_region()
        assert result.allowed is True
        assert captured.get("follow_redirects") is True

    async def test_first_provider_fails_fallback_succeeds(self) -> None:
        """If first provider fails, fallback providers are tried."""
        call_count = 0

        async def mock_get(url: str) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise Exception("First provider down")
            # Second provider succeeds (ipwho.is format)
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "success": True, "country_code": "DE", "country": "Germany", "ip": "1.2.3.4",
            }
            return resp

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is True
        assert result.country_code == "DE"
        assert call_count >= 2

    async def test_each_provider_attempt_is_logged(self, caplog) -> None:  # noqa: ANN001
        """Observability fix: a provider that fails must say WHY in the log.

        The 2026-06-30 confusion ("logs show one attempt, not three") came from
        a silent ``return None`` — a provider that raised before a response left
        no trace. Every attempt now logs at INFO, plus the aggregate WARNING."""
        client = AsyncMock()
        client.get.side_effect = Exception("Network error")
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with caplog.at_level(logging.INFO, logger="claude_bridge.geo_check"), \
             patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()

        assert result.allowed is False
        # One INFO line PER provider attempt (so the operator sees all of them).
        from claude_bridge.geo_check import _GEO_PROVIDERS
        failed_lines = [
            r for r in caplog.records if "request failed" in r.getMessage()
        ]
        assert len(failed_lines) == len(_GEO_PROVIDERS)
        # Plus the aggregate fail-closed WARNING.
        assert any(
            "rejecting (fail-closed)" in r.getMessage() and r.levelno == logging.WARNING
            for r in caplog.records
        )

    async def test_round_robin_rotates_starting_provider(self) -> None:
        """Successive LIVE checks must start at a DIFFERENT provider so we don't
        always hammer the same one first."""
        calls: list[str] = []

        async def mock_get(url: str) -> MagicMock:
            calls.append(url)
            raise Exception("down")  # force trying (and recording) every provider

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            await check_region(use_cache=False)
            first_started_with = calls[0]
            calls.clear()
            await check_region(use_cache=False)
            second_started_with = calls[0]

        assert first_started_with != second_started_with

    async def test_geojs_provider_format_parsed(self) -> None:
        """The added geojs provider ({"country","name","ip"}) is parsed; the
        check falls through earlier failures to reach it."""
        async def mock_get(url: str) -> MagicMock:
            if "geojs" in url:
                return _mock_response(200, {
                    "country": "FR", "name": "France", "ip": "1.2.3.4",
                })
            raise Exception("down")

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is True
        assert result.country_code == "FR"
        assert result.country_name == "France"

    async def test_code_only_provider_name_falls_back_to_code(self) -> None:
        """A provider with no country-name field (api.country.is / ipinfo) still
        yields a populated result — name falls back to the code."""
        async def mock_get(url: str) -> MagicMock:
            if "country.is" in url:
                return _mock_response(200, {"country": "DE", "ip": "1.2.3.4"})
            raise Exception("down")

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is True
        assert result.country_code == "DE"
        assert result.country_name == "DE"  # no name field → code

    async def test_all_providers_http_error_rejects_fail_closed(self) -> None:
        """All providers returning HTTP 5xx is the same "we don't know" state
        as a network outage — fail-closed too."""
        client = _mock_client(_mock_response(500, {}))
        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is False

    async def test_all_providers_fail_status_rejects_fail_closed(self) -> None:
        """Providers returning a fail status body (e.g. ip-api's
        ``status=fail``) are also "we don't know" — fail-closed."""
        client = _mock_client(_mock_response(200, {"status": "fail", "message": "reserved range"}))
        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()
        assert result.allowed is False

    async def test_successful_result_is_cached(self) -> None:
        """Audit finding N3 + N7: cache a successful result for the TTL
        so an active chat doesn't hit the 3rd-party APIs on every turn.

        The first call talks to the provider; the second is served from
        cache and does NOT increment the provider hit count.
        """
        call_count = 0

        async def mock_get(_url: str) -> MagicMock:
            nonlocal call_count
            call_count += 1
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "status": "success", "countryCode": "DE",
                "country": "Germany", "query": "1.2.3.4",
            }
            return resp

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            first = await check_region()
            second = await check_region()
            third = await check_region()

        assert first.country_code == "DE"
        assert second is first  # exact same object from cache
        assert third is first
        assert call_count == 1, (
            f"cache miss: provider was called {call_count} times "
            "(expected 1 — subsequent calls must be served from cache)"
        )

    async def test_use_cache_false_bypasses_cache(self) -> None:
        """``use_cache=False`` (periodic re-verification path) MUST always
        do a real round trip, even if a fresh cached value exists."""
        call_count = 0

        async def mock_get(_url: str) -> MagicMock:
            nonlocal call_count
            call_count += 1
            resp = MagicMock()
            resp.status_code = 200
            # Satisfy whichever provider round-robin starts at (ip-api needs
            # status, ipwho needs success, the no-status ones need a code) so each
            # forced refresh succeeds on its FIRST provider → deterministic count.
            resp.json.return_value = {
                "status": "success", "success": True,
                "countryCode": "DE", "country_code": "DE",
                "country": "Germany", "countryName": "Germany", "name": "Germany",
                "query": "1.2.3.4", "ip": "1.2.3.4", "ipAddress": "1.2.3.4",
            }
            return resp

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            await check_region()  # cache warms
            await check_region(use_cache=False)  # forced refresh
            await check_region(use_cache=False)

        assert call_count == 3

    async def test_failure_is_not_cached(self) -> None:
        """A fail-closed outcome MUST NOT be cached.  Otherwise a
        transient network blip would lock the user out for the whole
        TTL window — the very next attempt should try providers again."""
        client = AsyncMock()
        client.get.side_effect = Exception("transient")
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            first = await check_region()
            assert first.allowed is False
            # Subsequent call must hit the provider AGAIN — not return
            # the cached failure.  We can't measure that directly here
            # (we'd need to flip the side effect), but we can verify
            # the cache is empty by swapping the provider to success
            # and seeing the next call succeed.
        success_client = _mock_client(_mock_response(200, {
            "status": "success", "countryCode": "DE",
            "country": "Germany", "query": "1.2.3.4",
        }))
        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=success_client):
            second = await check_region()
            assert second.allowed is True
            assert second.country_code == "DE"


class TestRegionCheckApplies:
    """WHETHER the gate runs, which is a different question from its verdict.

    The gate enforces Anthropic's regional terms. A deployment pointed at its
    own Anthropic-compatible gateway never reaches Anthropic, so gating it
    blocks a correctly-configured customer and protects nothing (measured
    2026-09-02 on a live install).
    """

    @pytest.mark.parametrize("value", [
        None,
        "",
        "   ",
        "https://api.anthropic.com",
        "https://api.anthropic.com/v1",
        "http://api.anthropic.com",
        "https://API.Anthropic.COM/",
        "https://api.anthropic.com.",
        "api.anthropic.com",
        "anthropic.com",
        "https://claude.com/api",
        "https://eu.api.anthropic.com",
    ])
    def test_anthropic_endpoints_stay_gated(self, value: str | None) -> None:
        assert targets_anthropic_api(value) is True

    @pytest.mark.parametrize("value", [
        # The customer's real value, and the same host written the ways an
        # operator actually writes it.
        "https://api.aitunnel.ru",
        "https://api.aitunnel.ru/v1/messages",
        "api.aitunnel.ru",
        "https://api.aitunnel.ru:8443/v1",
        "http://llm.internal.example.test",
        "https://anthropic.com.evil.test",
        "https://not-anthropic.com",
    ])
    def test_third_party_gateways_are_not_gated(self, value: str) -> None:
        assert targets_anthropic_api(value) is False

    @pytest.mark.parametrize("value", [
        "://",
        "https://",
        "https://[not-an-ip",
        "not a url at all with spaces",
    ])
    def test_unparseable_values_fail_closed(self, value: str) -> None:
        """Unreadable is not evidence that somebody else serves the traffic."""
        assert targets_anthropic_api(value) is True

    def test_reads_the_env_var(self) -> None:
        assert region_check_applies({"ANTHROPIC_BASE_URL": "https://gw.test"}) is False
        assert region_check_applies({"ANTHROPIC_BASE_URL": ""}) is True
        assert region_check_applies({}) is True

    def test_defaults_to_the_process_environment(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("ANTHROPIC_BASE_URL", raising=False)
        assert region_check_applies() is True
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gw.test")
        assert region_check_applies() is False


class TestASlowLinkStillGetsAVerdict:
    """A provider that answers slowly is an answer, not an outage.

    2026-10-01, production (knowledge/note/c9b5fcc841b6459888c468ad8792f816): the host's egress
    went through a slow tunnel, geo-IP providers answered in 3.1-6.7 s, and the bridge gave each
    of them 2 s, one after another. No provider ever made it, and every turn without a cached
    verdict was rejected — 24 in one day — while the providers, and Anthropic itself, were
    reachable. Measured on the host: with a 2 s limit 0 of 6 answered, with 10 s 4 of 6.
    """

    async def test_the_client_waits_as_long_as_the_slow_link_took(self) -> None:
        captured: dict = {}

        def _factory(*_args: object, **kwargs: object) -> AsyncMock:
            captured.update(kwargs)
            return _mock_client(_mock_response(200, {
                "status": "success", "countryCode": "NL", "country": "Netherlands", "query": "1.2.3.4",
            }))

        with patch("claude_bridge.geo_check.httpx.AsyncClient", side_effect=_factory):
            await check_region()

        timeout = captured["timeout"]
        seconds = timeout.read if isinstance(timeout, httpx.Timeout) else float(timeout)
        assert seconds is not None and seconds >= 7.0, (
            f"the client cuts a provider off after {seconds} s; the slowest answer that arrived "
            "on production took 6.7 s"
        )

    async def test_a_provider_that_has_not_answered_does_not_hold_back_the_next(self) -> None:
        calls: list[str] = []
        hung_request_cancelled = asyncio.Event()

        async def mock_get(url: str) -> MagicMock:
            calls.append(url)
            if len(calls) == 1:
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    hung_request_cancelled.set()
                    raise
            return _mock_response(200, {
                "status": "success", "success": True, "countryCode": "NL", "country_code": "NL",
                "country": "Netherlands", "countryName": "Netherlands", "name": "Netherlands",
                "query": "1.2.3.4", "ip": "1.2.3.4", "ipAddress": "1.2.3.4",
            })

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        started = time.monotonic()
        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await asyncio.wait_for(check_region(), timeout=5)

        assert result.allowed is True and result.country_code == "NL"
        assert time.monotonic() - started < 5
        assert hung_request_cancelled.is_set(), "the request still in flight was left running"

    async def test_a_prompt_provider_is_the_only_one_asked(self) -> None:
        """Control: asking a second provider costs nothing when the first answers promptly."""
        calls: list[str] = []

        async def mock_get(url: str) -> MagicMock:
            calls.append(url)
            return _mock_response(200, {
                "status": "success", "success": True, "countryCode": "NL", "country_code": "NL",
                "country": "Netherlands", "countryName": "Netherlands", "name": "Netherlands",
                "query": "1.2.3.4", "ip": "1.2.3.4", "ipAddress": "1.2.3.4",
            })

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()

        assert result.allowed is True
        assert len(calls) == 1, calls

    async def test_nothing_usable_within_the_deadline_fails_closed_and_says_how_long_it_waited(
        self,
    ) -> None:
        async def mock_get(_url: str) -> MagicMock:
            await asyncio.sleep(60)
            raise AssertionError("unreachable")

        client = AsyncMock()
        client.get.side_effect = mock_get
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        started = time.monotonic()
        with (
            patch.object(geo_check, "_CHECK_DEADLINE_SECONDS", 0.3),
            patch.object(geo_check, "_HEDGE_AFTER_SECONDS", 0.05),
            patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client),
        ):
            result = await asyncio.wait_for(check_region(), timeout=5)

        assert result.allowed is False and result.country_code == ""
        assert time.monotonic() - started < 2, "the deadline did not bound the check"
        assert "within" in result.reason and "fails closed" in result.reason, result.reason

    async def test_a_provider_that_timed_out_is_logged_as_a_timeout(self, caplog) -> None:  # noqa: ANN001
        """httpx timeouts stringify to "", so the old line read "request failed ()" and nobody
        could tell a slow link from a refusal."""
        client = AsyncMock()
        client.get.side_effect = httpx.ReadTimeout("")
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=False)

        with caplog.at_level(logging.INFO, logger="claude_bridge.geo_check"), \
             patch("claude_bridge.geo_check.httpx.AsyncClient", return_value=client):
            result = await check_region()

        assert result.allowed is False
        failed = [r.getMessage() for r in caplog.records if "request failed" in r.getMessage()]
        assert failed and all("ReadTimeout" in line for line in failed), failed
