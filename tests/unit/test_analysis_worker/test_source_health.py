"""The external-source health probe exports verdicts a rule can trust (ADR-094).

The production failure it exists for: SonarQube refused Council's token for three weeks
and nothing on System Health said so. These tests pin the export's tri-state — a verdict,
"not configured" for a bundled analyzer, or NO series when the connection could not be
read — and that the probe is asked through the same door the scanner uses (the stored
token).
"""

from __future__ import annotations

import itertools

import httpx
import pytest
from ai_council_plugins.providers import ServerStatus
from ai_council_plugins.providers.connection import SourceConfig
from ai_council_plugins.providers.connection_store import ReadOutcome, StoredConnection
from analysis_worker.source_health import MALFORMED, NOT_CONFIGURED, probe_once
from prometheus_client import REGISTRY

_counter = itertools.count()


@pytest.fixture
def source() -> str:
    """A fresh source name per test, so the process-wide registry cannot leak state."""
    return f"src-{next(_counter)}"


def _verdict(source: str, verdict: str) -> float | None:
    return REGISTRY.get_sample_value(
        "ai_council_external_source_verdict", {"source": source, "verdict": verdict})


def _timestamp(source: str) -> float | None:
    return REGISTRY.get_sample_value(
        "ai_council_external_source_probe_timestamp_seconds", {"source": source})


def _found(source: str, token: str = "squ_stored") -> StoredConnection:
    return StoredConnection(
        source, ReadOutcome.FOUND, fingerprint="f",
        config=SourceConfig(source_id=source, url="http://sonar:9000", token=token, enabled=True))


class _Probe:
    def __init__(self, *statuses: str) -> None:
        self._statuses = list(statuses)
        self.tokens: list[str | None] = []

    async def __call__(self, url: str, *, http: httpx.AsyncClient, token: str | None = None) -> ServerStatus:
        self.tokens.append(token)
        status = self._statuses.pop(0)
        return ServerStatus(status=status, operational=status == "UP")


async def _once(stored: list[StoredConnection], probe: _Probe | None, *,
                bundled: dict[str, str] | None = None, at: float = 1000.0) -> dict[str, str | None]:
    async with httpx.AsyncClient() as http:
        probes = {c.source_id: probe for c in stored} if probe else {}
        return await probe_once(stored, bundled=bundled or {}, probes=probes, http=http, now=lambda: at)


async def test_a_refused_token_is_exported_as_its_verdict(source: str) -> None:
    probe = _Probe("UNAUTHORIZED")

    await _once([_found(source)], probe)

    assert _verdict(source, "UNAUTHORIZED") == 1
    assert _timestamp(source) == 1000.0
    assert probe.tokens == ["squ_stored"], "the probe must use the stored token — the scanner's door"


async def test_a_changed_verdict_removes_the_old_series(source: str) -> None:
    probe = _Probe("UNAUTHORIZED", "UP")

    await _once([_found(source)], probe, at=1000.0)
    await _once([_found(source)], probe, at=1300.0)

    assert _verdict(source, "UP") == 1
    assert _verdict(source, "UNAUTHORIZED") is None, "two verdicts at 1 would read as both"
    assert _timestamp(source) == 1300.0


async def test_an_unreadable_store_exports_no_verdict_and_keeps_the_old_timestamp(source: str) -> None:
    await _once([_found(source)], _Probe("UP"), at=1000.0)
    failures_before = REGISTRY.get_sample_value(
        "ai_council_external_source_read_failures_total", {"source": source}) or 0.0

    unreadable = StoredConnection(source, ReadOutcome.UNREADABLE, detail="UNAVAILABLE: down", transient=True)
    verdicts = await _once([unreadable], None, at=2000.0)

    assert verdicts == {source: None}
    assert _verdict(source, "UP") is None, "a stale UP must not stand in for 'could not look'"
    assert _timestamp(source) == 1000.0, "not judged, so not advanced"
    assert REGISTRY.get_sample_value(
        "ai_council_external_source_read_failures_total", {"source": source}) == failures_before + 1


async def test_a_bundled_source_without_a_connection_is_not_configured(source: str) -> None:
    absent = StoredConnection(source, ReadOutcome.ABSENT)

    await _once([absent], None, bundled={source: "http://sonar:9000"})

    assert _verdict(source, NOT_CONFIGURED) == 1
    assert REGISTRY.get_sample_value(
        "ai_council_external_source_bundled", {"source": source}) == 1


async def test_an_unshipped_source_without_a_connection_exports_nothing(source: str) -> None:
    absent = StoredConnection(source, ReadOutcome.ABSENT)

    verdicts = await _once([absent], None, bundled={})

    assert verdicts == {source: None}
    assert _verdict(source, NOT_CONFIGURED) is None
    assert _timestamp(source) is None


async def test_a_malformed_connection_is_exported_as_malformed(source: str) -> None:
    malformed = StoredConnection(source, ReadOutcome.MALFORMED, fingerprint="f", detail="bad")

    await _once([malformed], None, bundled={source: "http://sonar:9000"})

    assert _verdict(source, MALFORMED) == 1

