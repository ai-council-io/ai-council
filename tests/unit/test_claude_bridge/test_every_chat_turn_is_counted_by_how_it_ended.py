"""Every AI-chat turn is counted by how it ended (RN-1.0, the passive signal).

claude-bridge spawns the CLI for every chat turn, and until RN-1.0 nothing outside the chat
itself said whether those turns reached a model: the bridge is not in compose and nothing scraped
it, so a dead proxy behind it was visible only to the person typing.

Driven through the real `_handle_user_message`; the runner (the vendor CLI) is the one stand-in,
as in `test_the_chat_runs_the_projects_model.py`. The outcomes are the meter's
(`ai_council_shared.claude_cli_calls`): the chat's error frame without output is the turn's own
error result, a runner that raised or printed nothing never got as far as an answer.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_shared.claude_cli_calls import ClaudeCallMeter, ClaudeCliSeries
from claude_bridge import main as bridge_main
from prometheus_client import CollectorRegistry

from tests.unit.test_claude_bridge.test_the_chat_runs_the_projects_model import (
    _Choice,
    _RecordingRunner,
    _send,
    _server,
)

PROCESS = "claude-bridge"


class _ScriptedRunner(_RecordingRunner):
    last_stderr = ""

    def __init__(self, events: list[dict[str, Any]], *, raises: Exception | None = None) -> None:
        super().__init__()
        self._events = events
        self._raises = raises

    async def run_turn(self, **kwargs: Any) -> Any:  # noqa: ANN401
        del kwargs
        if self._raises is not None:
            raise self._raises
        for event in self._events:
            yield event


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> CollectorRegistry:
    own = CollectorRegistry()
    monkeypatch.setattr(
        bridge_main, "_turn_meter", ClaudeCallMeter(PROCESS, series=ClaudeCliSeries(own)),
    )
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://proxy.corp:8317")
    return own


def _calls(registry: CollectorRegistry, outcome: str) -> float | None:
    return registry.get_sample_value(
        "claude_cli_calls_total", {"process": PROCESS, "outcome": outcome},
    )


def _failure(registry: CollectorRegistry) -> dict[str, str]:
    (labels,) = [
        dict(sample.labels)
        for metric in registry.collect()
        if metric.name == "claude_cli_last_failure"
        for sample in metric.samples
    ]
    return labels


@pytest.mark.asyncio
async def test_a_turn_the_model_answered_is_counted_with_its_address(
    registry: CollectorRegistry,
) -> None:
    runner = _ScriptedRunner([{"type": "text_delta", "text": "ok"}, {"type": "turn_complete"}])

    await _send(_server(_Choice()), runner)

    assert _calls(registry, "answered") == 1.0
    assert registry.get_sample_value(
        "claude_cli_last_answer",
        {"process": PROCESS, "base_url": "http://proxy.corp:8317", "answered_by": ""},
    ) == 1.0


@pytest.mark.asyncio
async def test_a_turn_that_ended_on_its_own_error_is_counted_with_those_words(
    registry: CollectorRegistry,
) -> None:
    runner = _ScriptedRunner([{"type": "error", "message": "API Error: 401 invalid x-api-key"}])

    await _send(_server(_Choice()), runner)

    assert _calls(registry, "error_result") == 1.0
    assert _calls(registry, "answered") == 0.0
    assert _failure(registry)["reason"] == "API Error: 401 invalid x-api-key"


@pytest.mark.asyncio
async def test_a_turn_whose_cli_printed_nothing_is_counted_as_failed(
    registry: CollectorRegistry,
) -> None:
    await _send(_server(_Choice()), _ScriptedRunner([]))

    assert _calls(registry, "cli_failed") == 1.0
    assert "no output" in _failure(registry)["reason"]


@pytest.mark.asyncio
async def test_a_turn_whose_runner_raised_is_counted_as_failed(
    registry: CollectorRegistry,
) -> None:
    runner = _ScriptedRunner([], raises=RuntimeError("claude binary went away"))

    await _send(_server(_Choice()), runner)

    assert _calls(registry, "cli_failed") == 1.0
    assert "claude binary went away" in _failure(registry)["reason"]


@pytest.mark.asyncio
async def test_a_turn_refused_before_the_cli_runs_counts_nothing(
    registry: CollectorRegistry,
) -> None:
    """A stale model choice stops the turn before `claude` starts: no call was made."""
    runner = _ScriptedRunner([{"type": "text_delta", "text": "ok"}, {"type": "turn_complete"}])

    await _send(_server(_Choice({"chat": {"model": "gone-model"}})), runner)

    assert sum(
        _calls(registry, outcome) or 0.0
        for outcome in ("answered", "error_result", "account_limit", "cli_failed")
    ) == 0.0
