"""A `claude -p` run that ended on the ACCOUNT's limit measured nothing, and no bench may record it.

Both benches promise it ("a run that ended on one is not a measurement, so it is not recorded; the
runner waits and runs it again") and both kept the promise by matching the result's PROSE against a list
of phrases. The client's wording moved. On 2026-10-01 a session limit read

    You've hit your session limit · resets 5:30am (Europe/Volgograd)

— none of `usage limit`, `rate limit`, `429` in it — and seventeen v2b runs of the currency stand were
recorded as runs whose planted entry never reached the agent: four seconds each, one turn, cost 0. The
stream said what happened in fields, not words: the assistant event carried `error: rate_limit`, the
result `is_error: true` and `api_error_status: 429`. Those fields decide now; the prose is the fallback.

WHAT TURNS THESE RED: read only the prose again; read the assistant's `error` without the result's
status or the other way round; let a task's own error (a refused tool, a failed command) count as a limit.
"""

from __future__ import annotations

import json

import pytest
from ai_council_eval import cli_limits, cli_stream
from ai_council_eval.currency_bench import runner as currency_runner
from ai_council_eval.delivery_bench import runner as delivery_runner

SAID = "You've hit your session limit · resets 5:30am (Europe/Volgograd)"

#: The stream of one refused run, as the client wrote it on 2026-10-01 (Claude Code 2.1.286), trimmed to
#: the events that decide: init, the assistant's one message, the result.
REFUSED = [
    json.dumps({"type": "system", "subtype": "init", "session_id": "s", "model": "m",
                "claude_code_version": "2.1.286"}),
    json.dumps({"type": "assistant", "error": "rate_limit",
                "message": {"content": [{"type": "text", "text": SAID}]}}),
    json.dumps({"type": "result", "subtype": "success", "is_error": True, "result": SAID, "num_turns": 1,
                "total_cost_usd": 0, "api_error_status": 429, "session_id": "s"}),
]


def _result(text: str, *, is_error: bool, status: int | None = None) -> list[str]:
    event: dict[str, object] = {"type": "result", "subtype": "success", "is_error": is_error, "result": text,
                                "num_turns": 3, "total_cost_usd": 0.5, "session_id": "s"}
    if status is not None:
        event["api_error_status"] = status
    return [json.dumps(event)]


def test_the_observed_refusal_is_a_limit_and_names_itself() -> None:
    assert cli_limits.account_limit(REFUSED) == SAID


@pytest.mark.parametrize("lines", [
    [REFUSED[1]],                                                     # the assistant's own classification
    _result("Request rejected", is_error=True, status=429),           # the status, whatever the words
    _result("API Error: overloaded", is_error=True, status=529),
    _result("Claude AI usage limit reached|1790700000", is_error=True),  # an older client's prose
], ids=["assistant-error", "status-429", "status-529", "prose"])
def test_each_signal_of_a_limit_is_read(lines: list[str]) -> None:
    assert cli_limits.account_limit(lines)


@pytest.mark.parametrize("lines", [
    _result("The function is written.", is_error=False),
    _result("Tool permission denied: Edit", is_error=True),
    _result("You've hit your session limit", is_error=False),  # an ANSWER that mentions a limit is an answer
    ["not json", json.dumps(["a", "list"])],
], ids=["success", "task-error", "answer-mentions-a-limit", "noise"])
def test_an_ordinary_run_is_not_a_limit(lines: list[str]) -> None:
    assert cli_limits.account_limit(lines) == ""


def test_both_benches_read_the_limit_off_the_stream() -> None:
    """One reading, two runners: both parse the stream with `cli_stream`, which carries the limit it found.
    Two copies of the parse is how the two benches came to read the spend differently."""
    assert currency_runner.parse_stream is cli_stream.parse_stream
    assert delivery_runner.parse_stream is cli_stream.parse_stream
    assert cli_stream.parse_stream(REFUSED)["limit"] == SAID
    assert cli_stream.parse_stream(_result("done", is_error=False))["limit"] == ""
