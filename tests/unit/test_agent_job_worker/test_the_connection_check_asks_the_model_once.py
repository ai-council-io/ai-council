"""«Check now» on System health asks the model once, through the road every host job takes (RN-1.0).

`run_claude_connection_check` is one no-tools `claude -p` through `agent_runner.run_agent` — the
readiness-verdict rule: the check exercises the operation it vouches for, not an adjacent one. What
it may call "answered" is the address returning a message a MODEL wrote; a CLI that printed only its
own messages, an error result, a CLI that died before the model, and the account's limit are each a
verdict with the words that ended the run, never an exception that turns the check into an outage.

Driven against a real child process — a stand-in `claude` printing a scripted stream — because the
stream is the boundary: a verdict judged from a dict a test built would restate the test's belief
about what the CLI prints.
"""

from __future__ import annotations

import json
import stat
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.activities import connection_check
from agent_job_worker.config import settings
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_CONTRACT_VERSION,
    CONNECTION_CHECK_VERDICTS,
    ConnectionCheckInput,
)
from ai_council_shared.claude_cli_calls import ClaudeCallMeter, ClaudeCliSeries
from ai_council_shared.host_claude import SETTINGS_PATH_ENV
from prometheus_client import CollectorRegistry
from temporalio.exceptions import ApplicationError

_FAKE_CLAUDE = """#!{python}
import json, os, sys
script = json.load(open(os.environ["FAKE_CLAUDE_SCRIPT"]))
if "--version" in sys.argv[1:]:
    print(script.get("version", ""))
    sys.exit(script.get("version_exit", 0))
with open(os.environ["FAKE_CLAUDE_SCRIPT"] + ".argv", "a") as seen:
    seen.write(json.dumps(sys.argv[1:]) + "\\n")
sys.stdin.read()
for event in script["stdout"]:
    print(json.dumps(event))
sys.stderr.write(script.get("stderr", ""))
sys.exit(script.get("exit", 0))
"""

_ANSWERED = [
    {"type": "assistant", "message": {"model": "gpt-5-codex", "content": [
        {"type": "text", "text": "OK"},
    ]}},
    {"type": "result", "is_error": False, "result": "OK"},
]


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[CollectorRegistry]:
    own = CollectorRegistry()
    monkeypatch.setattr(
        agent_runner, "_call_meter",
        ClaudeCallMeter("agent-job-worker", series=ClaudeCliSeries(own)),
    )
    yield own


def _fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: dict[str, object]) -> Path:
    binary = tmp_path / "claude"
    binary.write_text(_FAKE_CLAUDE.format(python=sys.executable), encoding="utf-8")
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    script_path = tmp_path / "script.json"
    script_path.write_text(json.dumps({"version": "2.1.281 (Claude Code)", **script}), encoding="utf-8")
    monkeypatch.setenv("FAKE_CLAUDE_SCRIPT", str(script_path))
    claude_settings = tmp_path / "settings.json"
    claude_settings.write_text(json.dumps({"env": {
        "ANTHROPIC_BASE_URL": "http://user:sk-never-shown@proxy.corp:8317/?key=sk-never-shown",
        "ANTHROPIC_AUTH_TOKEN": "sk-never-shown",
    }}), encoding="utf-8")
    monkeypatch.setenv(SETTINGS_PATH_ENV, str(claude_settings))
    monkeypatch.setattr(settings, "claude_binary", str(binary))
    return script_path


async def _check() -> connection_check.ConnectionCheckResult:
    return await connection_check.run_claude_connection_check(ConnectionCheckInput())


async def test_an_answer_names_who_answered_where_and_which_cli(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_claude(tmp_path, monkeypatch, {"stdout": _ANSWERED})

    result = await _check()

    assert result.verdict == "answered"
    assert result.reason == ""
    assert result.answered_by == ["gpt-5-codex"]
    assert result.base_url == "http://proxy.corp:8317/"
    assert result.cli_version == "2.1.281 (Claude Code)"
    assert result.cli_version_problem == ""
    assert result.seconds > 0


async def test_the_check_is_counted_like_every_other_call_of_the_worker(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Section 08 reads the meter: after a check its row shows the ending the button did."""
    _fake_claude(tmp_path, monkeypatch, {"stdout": _ANSWERED})

    await _check()

    assert registry.get_sample_value(
        "claude_cli_calls_total", {"process": "agent-job-worker", "outcome": "answered"},
    ) == 1.0


async def test_the_check_runs_once_with_no_tools(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One call: a check that corrects itself would report the second attempt, not the address."""
    script = _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "result", "is_error": False, "result": ""},
    ]})

    await _check()

    runs = [json.loads(line) for line in Path(f"{script}.argv").read_text().splitlines()]
    assert len(runs) == 1
    assert "--allowedTools" not in runs[0]


async def test_an_error_result_is_not_an_answer_and_carries_the_address_s_words(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "result", "is_error": True, "result": "API Error: 401 invalid token"},
    ]})

    result = await _check()

    assert result.verdict == "not_answered"
    assert "API Error: 401 invalid token" in result.reason
    assert result.cli_version == "2.1.281 (Claude Code)"


async def test_a_stream_with_only_the_cli_s_own_message_is_not_an_answer(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`<synthetic>` is the CLI writing in the model's place; no model said anything."""
    _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "assistant", "message": {"model": "<synthetic>", "content": [
            {"type": "text", "text": "Not logged in"},
        ]}},
        {"type": "result", "is_error": False, "result": "Not logged in"},
    ]})

    result = await _check()

    assert result.verdict == "not_answered"
    assert result.answered_by == []
    assert "no model" in result.reason


async def test_a_cli_that_died_before_the_model_names_its_stderr(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_claude(tmp_path, monkeypatch, {
        "stdout": [], "stderr": "error: unknown option '--strict-mcp-config'", "exit": 1,
    })

    result = await _check()

    assert result.verdict == "not_answered"
    assert "unknown option '--strict-mcp-config'" in result.reason


async def test_the_account_s_limit_is_a_verdict_not_an_outage(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every job fails on the limit; the check REPORTS it — the address and the CLI are fine."""
    _fake_claude(tmp_path, monkeypatch, {"stdout": [
        {"type": "result", "is_error": True, "api_error_status": 429,
         "result": "Claude AI usage limit reached"},
    ]})

    result = await _check()

    assert result.verdict == "account_limit"
    assert "usage limit reached" in result.reason


async def test_a_cli_whose_version_cannot_be_read_says_why_and_still_asks_the_model(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_claude(tmp_path, monkeypatch, {"stdout": _ANSWERED, "version": "", "version_exit": 3})

    result = await _check()

    assert result.cli_version == ""
    assert "exited 3" in result.cli_version_problem
    assert result.verdict == "answered"


async def test_a_missing_cli_is_named_in_both_halves(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_claude(tmp_path, monkeypatch, {"stdout": _ANSWERED})
    monkeypatch.setattr(settings, "claude_binary", str(tmp_path / "no-such-claude"))

    result = await _check()

    assert result.verdict == "not_answered"
    assert result.cli_version == ""
    assert "no-such-claude" in result.cli_version_problem


async def test_the_token_never_leaves_the_worker(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_claude(tmp_path, monkeypatch, {"stdout": _ANSWERED})

    result = await _check()

    assert "sk-never-shown" not in json.dumps(result.__dict__)


async def test_a_job_from_a_newer_orchestrator_is_refused_by_name(
    registry: CollectorRegistry, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_claude(tmp_path, monkeypatch, {"stdout": _ANSWERED})

    with pytest.raises(ApplicationError, match="run_claude_connection_check"):
        await connection_check.run_claude_connection_check(
            ConnectionCheckInput(contract_version=AGENT_JOB_CONTRACT_VERSION + 1),
        )


def test_every_verdict_the_check_mints_is_one_the_contract_names() -> None:
    assert set(CONNECTION_CHECK_VERDICTS) == {"answered", "not_answered", "account_limit"}
