"""A host job's run is logged with what it spent in tokens, by model and kind — never a price (owner
decision 2026-10-28).

The stream is one the client itself wrote (CLI 2.1.312, `test_claude_bridge/cli_streams/`): a background
subagent and two result events. A worker run is one `claude -p` process, so the last result event's
`modelUsage` is the whole run, every agent included.
"""
from __future__ import annotations

import json
from pathlib import Path

from agent_job_worker.agent_runner import run_spend

STREAM = Path(__file__).parents[1] / "test_claude_bridge" / "cli_streams" / "mode5-two-turns-background-subagent.ndjson"


def _first_process_turn() -> str:
    """The stream up to the subagent's return: what a one-shot run's stdout looks like."""
    lines = STREAM.read_text(encoding="utf-8").splitlines()
    results = [i for i, line in enumerate(lines) if line.strip() and json.loads(line).get("type") == "result"]
    return "\n".join(lines[: results[1] + 1])


def test_names_every_model_with_its_kinds_from_the_run_total() -> None:
    stdout = _first_process_turn()
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    last = [e for e in events if e.get("type") == "result"][-1]
    (model, usage), = last["modelUsage"].items()
    line = run_spend(stdout)
    assert model in line
    assert f"out {usage['outputTokens']:,}" in line
    assert f"cache write {usage['cacheCreationInputTokens']:,}" in line
    assert f"cache read {usage['cacheReadInputTokens']:,}" in line
    assert "$" not in line and "cost" not in line


def test_a_run_without_a_result_event_is_unmeasured_not_zero() -> None:
    assert "not measured" in run_spend('{"type": "system"}')
    assert "0" not in run_spend("")


def test_a_result_without_model_usage_says_its_tokens_are_unknown() -> None:
    line = run_spend(json.dumps({"type": "result", "duration_ms": 1200, "num_turns": 2}))
    assert "took 1.2 s over 2 turn(s)" in line and "tokens unknown" in line
