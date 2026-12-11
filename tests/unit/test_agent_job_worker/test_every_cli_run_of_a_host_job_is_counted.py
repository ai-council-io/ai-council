"""Every `claude` run of a host job is counted by how it ended (RN-1.0, the passive signal).

The worker's one spawn seam, `_spawn_agent`, already tells the endings apart: the model answered,
the CLI ended on an error result (the address's own words), the account is at its limit, or the
CLI never got as far as an answer. Until RN-1.0 that knowledge stayed in the job's own record, so
a worker failing every job looked alive to everything that watched it.

Driven against a real child process — a stand-in `claude` that prints a scripted stream — because
the stream is the boundary: an outcome classified from a dict a test built would only restate the
test's belief about what the CLI prints.
"""

from __future__ import annotations

import json
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from agent_job_worker import agent_runner
from ai_council_shared.claude_cli_calls import ClaudeCallMeter, ClaudeCliSeries
from ai_council_shared.host_claude import SETTINGS_PATH_ENV
from prometheus_client import CollectorRegistry
from temporalio.exceptions import ApplicationError

PROCESS = "agent-job-worker"

_FAKE_CLAUDE = """#!{python}
import json, os, sys
sys.stdin.read()
script = json.load(open(os.environ["FAKE_CLAUDE_SCRIPT"]))
for event in script["stdout"]:
    print(json.dumps(event))
sys.stderr.write(script.get("stderr", ""))
sys.exit(script.get("exit", 0))
"""


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[CollectorRegistry]:
    own = CollectorRegistry()
    monkeypatch.setattr(
        agent_runner, "_call_meter", ClaudeCallMeter(PROCESS, series=ClaudeCliSeries(own)),
    )
    yield own


def _fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: dict[str, object]) -> str:
    binary = tmp_path / "claude"
    binary.write_text(_FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    script_path = tmp_path / "script.json"
    script_path.write_text(json.dumps(script), encoding="utf-8")
    monkeypatch.setenv("FAKE_CLAUDE_SCRIPT", str(script_path))
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "http://proxy.corp:8317", "ANTHROPIC_AUTH_TOKEN": "sk-never-shown",
    }}), encoding="utf-8")
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(settings))
    return str(binary)


async def _spawn(binary: str, cwd: Path) -> agent_runner.AgentOutcome:
    return await agent_runner._spawn_agent(  # noqa: SLF001 — the one spawn seam is what this pins
        claude_binary=binary, model="m", cwd=str(cwd), prompt="hi", timeout_seconds=30,
    )


def _calls(registry: CollectorRegistry, outcome: str) -> float | None:
    return registry.get_sample_value(
        "claude_cli_calls_total", {"process": PROCESS, "outcome": outcome},
    )


def _labels(registry: CollectorRegistry, name: str) -> list[dict[str, str]]:
    return [
        dict(sample.labels)
        for metric in registry.collect()
        if metric.name == name
        for sample in metric.samples
    ]


async def test_an_answer_is_counted_with_the_address_and_the_model_that_said_it(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "assistant", "message": {"model": "gpt-5-codex", "content": []}},
        {"type": "result", "is_error": False, "result": "ok"},
    ]})

    outcome = await _spawn(binary, tmp_path)

    assert outcome.ok
    assert _calls(registry, "answered") == 1.0
    assert _labels(registry, "claude_cli_last_answer") == [{
        "process": PROCESS, "base_url": "http://proxy.corp:8317", "answered_by": "gpt-5-codex",
    }]


async def test_an_error_result_is_counted_with_the_words_the_cli_reported(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "result", "is_error": True, "result": "API Error: 400 Model not exist."},
    ]})

    outcome = await _spawn(binary, tmp_path)

    assert not outcome.ok
    assert _calls(registry, "error_result") == 1.0
    assert _calls(registry, "answered") == 0.0
    assert _labels(registry, "claude_cli_last_failure") == [{
        "process": PROCESS, "outcome": "error_result", "reason": "API Error: 400 Model not exist.",
    }]


async def test_a_stream_the_cli_wrote_alone_is_not_counted_as_an_answer(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`<synthetic>` is the CLI writing in the model's place (an unknown model, a refused request):
    counted as an answer, section 08 would read «the model answered» for a model nobody reached."""
    binary = _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "assistant", "message": {"model": "<synthetic>", "content": [
            {"type": "text", "text": "There's an issue with the selected model (qwen9)."},
        ]}},
        {"type": "result", "is_error": False,
         "result": "There's an issue with the selected model (qwen9)."},
    ]})

    await _spawn(binary, tmp_path)

    assert _calls(registry, "answered") == 0.0
    assert _calls(registry, "cli_failed") == 1.0
    (failure,) = _labels(registry, "claude_cli_last_failure")
    assert "issue with the selected model (qwen9)" in failure["reason"]


async def test_a_cli_that_died_before_the_model_is_counted_as_failed_with_its_stderr(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = _fake_claude(tmp_path, monkeypatch, {
        "stdout": [], "stderr": "error: unknown option '--json-schema'", "exit": 1,
    })

    await _spawn(binary, tmp_path)

    assert _calls(registry, "cli_failed") == 1.0
    (failure,) = _labels(registry, "claude_cli_last_failure")
    assert failure["outcome"] == "cli_failed"
    assert "unknown option '--json-schema'" in failure["reason"]


async def test_a_cli_that_cannot_start_is_counted_as_failed(
    registry: CollectorRegistry, tmp_path: Path,
) -> None:
    await _spawn(str(tmp_path / "no-such-claude"), tmp_path)

    assert _calls(registry, "cli_failed") == 1.0
    (failure,) = _labels(registry, "claude_cli_last_failure")
    assert "was not found" in failure["reason"]


async def test_the_accounts_limit_is_counted_and_still_stops_the_job(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "result", "is_error": True, "api_error_status": 429,
         "result": "Claude AI usage limit reached"},
    ]})

    with pytest.raises(ApplicationError):
        await _spawn(binary, tmp_path)

    assert _calls(registry, "account_limit") == 1.0
    assert _calls(registry, "error_result") == 0.0


async def test_the_token_never_reaches_a_series(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    binary = _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "assistant", "message": {"model": "m", "content": []}},
        {"type": "result", "is_error": False, "result": "ok"},
    ]})

    await _spawn(binary, tmp_path)

    exported = json.dumps([
        dict(sample.labels) for metric in registry.collect() for sample in metric.samples
    ])
    assert "sk-never-shown" not in exported


async def test_a_worker_with_no_meter_still_runs_its_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tests and tools that import the runner without starting a worker count nothing."""
    monkeypatch.setattr(agent_runner, "_call_meter", None)
    binary = _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "result", "is_error": False, "result": "ok"},
    ]})

    assert (await _spawn(binary, tmp_path)).ok
