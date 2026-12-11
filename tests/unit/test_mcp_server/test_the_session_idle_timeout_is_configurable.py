"""The telemetry session's idle timeout and scan interval come from the environment.

The production values are the old constants — a session ends after 30 minutes of silence, checked
every 60 seconds — and nothing changes for an install that sets nothing. The knobs exist for the
e2e leg that proves a knowledge write still finds its branch AFTER telemetry renames a paused
session to `<id>-resumed-N`: nobody waits half an hour in a smoke run, and a leg that cannot produce
the rename on the live stack cannot be seen red on the code that had the defect.

Both telemetry modes are checked, because both build a detector: with telemetry off the detector
still exists (it is what the tool wrapper asks), and a knob honoured by only one of the two
constructors is a knob that silently does nothing half of the time.
"""

from __future__ import annotations

import importlib
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

#: The MODULE. `from mcp_server.telemetry import startup` yields the package's re-exported
#: `startup()` coroutine function instead, which shares the name.
startup: Any = importlib.import_module("mcp_server.telemetry.startup")


@pytest.fixture(autouse=True)
def _no_runtime_left_behind() -> Iterator[None]:
    yield
    startup._runtime = None  # noqa: SLF001 — build_runtime publishes a module-level singleton


@pytest.mark.parametrize("telemetry_enabled", ["true", "false"])
def test_the_environment_sets_both(monkeypatch: pytest.MonkeyPatch, telemetry_enabled: str) -> None:
    monkeypatch.setenv("AI_COUNCIL_TELEMETRY_ENABLED", telemetry_enabled)
    monkeypatch.setenv("AI_COUNCIL_MCP_SESSION_IDLE_TIMEOUT_S", "5")
    monkeypatch.setenv("AI_COUNCIL_MCP_SESSION_SCAN_INTERVAL_S", "0.5")

    detector = startup.build_runtime().session_detector

    assert detector._heartbeat_timeout == timedelta(seconds=5)  # noqa: SLF001
    assert detector._scan_interval == 0.5  # noqa: SLF001


def test_nothing_set_keeps_the_production_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_COUNCIL_MCP_SESSION_IDLE_TIMEOUT_S", raising=False)
    monkeypatch.delenv("AI_COUNCIL_MCP_SESSION_SCAN_INTERVAL_S", raising=False)

    detector = startup.build_runtime().session_detector

    assert detector._heartbeat_timeout == timedelta(minutes=30)  # noqa: SLF001
    assert detector._scan_interval == 60.0  # noqa: SLF001


@pytest.mark.parametrize(
    ("idle", "scan"),
    [("soon", "often"), ("-1", "0"), ("", "  ")],
)
def test_a_value_that_is_not_a_duration_keeps_the_default(
    monkeypatch: pytest.MonkeyPatch, idle: str, scan: str,
) -> None:
    """A zero idle timeout is allowed (the in-process test uses it); a zero scan interval is not —
    it would turn the scanner into a busy loop on the server's event loop."""
    monkeypatch.setenv("AI_COUNCIL_MCP_SESSION_IDLE_TIMEOUT_S", idle)
    monkeypatch.setenv("AI_COUNCIL_MCP_SESSION_SCAN_INTERVAL_S", scan)

    detector = startup.build_runtime().session_detector

    assert detector._heartbeat_timeout == timedelta(minutes=30)  # noqa: SLF001
    assert detector._scan_interval == 60.0  # noqa: SLF001


def test_a_zero_idle_timeout_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_COUNCIL_MCP_SESSION_IDLE_TIMEOUT_S", "0")

    detector = startup.build_runtime().session_detector

    assert detector._heartbeat_timeout == timedelta(0)  # noqa: SLF001
