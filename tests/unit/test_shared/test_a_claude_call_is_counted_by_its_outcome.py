"""A host process's real `claude` calls are counted by how they ended (RN-1.0, the passive signal).

claude-bridge (AI chat) and agent-job-worker (host jobs) are the two processes on the Council
host that spawn the CLI. Until RN-1.0 nothing outside a job's own record said whether the CLI's
calls reached a model: a worker that polled its queue and failed every job looked alive to every
watcher (`knowledge/decision/e381965aaeac42fdbe4d442dd2ab48ec`, "blind spots").

What is pinned here, each against a registry of its own (the session's default registry is shared
by every test):

* every outcome's counter exists at 0 the moment a process is metered — Prometheus' `increase`
  cannot see the first increment of a series that is BORN at 1, so a process whose very first
  call failed would read clean (the same trap `JobNotPickedUp` paid for);
* a failure keeps ONE reason per process — a label that only ever grows would leave every old
  reason on the screen beside the current one;
* the address a call went to is shown without what could sign in to it: no userinfo, no query;
* an outcome the meter does not know is refused by name, not counted under a new label nobody reads.
"""

from __future__ import annotations

import pytest
from ai_council_shared.claude_cli_calls import (
    OUTCOMES,
    ClaudeCallMeter,
    ClaudeCliSeries,
    shown_address,
)
from prometheus_client import CollectorRegistry


def _meter(
    process: str = "agent-job-worker", now: float = 1_800_000_000.0,
) -> tuple[ClaudeCallMeter, CollectorRegistry]:
    registry = CollectorRegistry()
    return ClaudeCallMeter(process, series=ClaudeCliSeries(registry), clock=lambda: now), registry


def _calls(registry: CollectorRegistry, process: str, outcome: str) -> float | None:
    return registry.get_sample_value(
        "claude_cli_calls_total", {"process": process, "outcome": outcome},
    )


def _failure_series(registry: CollectorRegistry) -> list[dict[str, str]]:
    return [
        dict(sample.labels)
        for metric in registry.collect()
        if metric.name == "claude_cli_last_failure"
        for sample in metric.samples
    ]


def test_every_outcome_is_counted_from_zero_before_the_first_call() -> None:
    _, registry = _meter("claude-bridge")

    assert {outcome: _calls(registry, "claude-bridge", outcome) for outcome in OUTCOMES} == {
        outcome: 0.0 for outcome in OUTCOMES
    }


def test_a_process_nobody_metered_exports_nothing() -> None:
    """The series are labelled by process: a module importing this one publishes no zeros."""
    registry = CollectorRegistry()
    ClaudeCliSeries(registry)

    assert [sample for metric in registry.collect() for sample in metric.samples] == []


def test_an_answer_is_counted_with_its_time_its_address_and_who_answered() -> None:
    meter, registry = _meter(now=1_800_000_123.0)

    meter.record(
        "answered", answered_by=("deepseek-flash",),
        base_url="http://user:secret@gateway.corp:4000/v1?key=abc",
    )

    assert _calls(registry, "agent-job-worker", "answered") == 1.0
    assert registry.get_sample_value(
        "claude_cli_last_call_timestamp_seconds",
        {"process": "agent-job-worker", "outcome": "answered"},
    ) == 1_800_000_123.0
    assert registry.get_sample_value(
        "claude_cli_last_answer",
        {"process": "agent-job-worker", "base_url": "http://gateway.corp:4000/v1",
         "answered_by": "deepseek-flash"},
    ) == 1.0


def test_a_later_answer_replaces_the_address_and_the_model_it_showed() -> None:
    meter, registry = _meter()
    meter.record("answered", answered_by=("old-model",), base_url="http://a:1")

    meter.record("answered", answered_by=("new-model",), base_url="http://b:2")

    shown = [
        dict(sample.labels)
        for metric in registry.collect()
        if metric.name == "claude_cli_last_answer"
        for sample in metric.samples
    ]
    assert shown == [
        {"process": "agent-job-worker", "base_url": "http://b:2", "answered_by": "new-model"},
    ]


def test_a_failure_keeps_one_reason_per_process_and_the_latest_wins() -> None:
    meter, registry = _meter()
    meter.record("error_result", reason="API Error: 400 Model not exist.")

    meter.record("cli_failed", reason="claude exited 1 before the model said anything:\nboom")

    assert _calls(registry, "agent-job-worker", "error_result") == 1.0
    assert _calls(registry, "agent-job-worker", "cli_failed") == 1.0
    assert _failure_series(registry) == [{
        "process": "agent-job-worker", "outcome": "cli_failed",
        "reason": "claude exited 1 before the model said anything: boom",
    }]


def test_a_long_reason_is_cut_where_a_label_can_carry_it() -> None:
    meter, registry = _meter()

    meter.record("error_result", reason="x" * 5_000)

    (series,) = _failure_series(registry)
    assert len(series["reason"]) <= 300
    assert series["reason"].endswith("…")


def test_an_answer_does_not_erase_the_last_failure() -> None:
    """The screen says WHEN it last failed and why; an answer after it does not make it unsaid."""
    meter, registry = _meter()
    meter.record("error_result", reason="API Error: 529 overloaded")

    meter.record("answered", answered_by=("m",), base_url="")

    assert len(_failure_series(registry)) == 1


def test_an_outcome_the_meter_does_not_know_is_refused() -> None:
    meter, _ = _meter()

    with pytest.raises(ValueError, match="model_said_no"):
        meter.record("model_said_no")


@pytest.mark.parametrize(("raw", "shown"), [
    ("", ""),
    ("http://gateway:4000", "http://gateway:4000"),
    ("https://u:p@host.example/anthropic/?token=t#f", "https://host.example/anthropic/"),
    ("not a url", "not a url"),
])
def test_the_address_is_shown_without_what_signs_in_to_it(raw: str, shown: str) -> None:
    assert shown_address(raw) == shown
