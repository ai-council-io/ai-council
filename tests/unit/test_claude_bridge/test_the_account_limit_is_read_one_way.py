"""One reading of «this `claude -p` run ended on the account's limit», in two homes.

The product reads it in its runner core (`claude_bridge.cli_limits`), where every host job judges a
run; the eval harness keeps a copy because it takes no dependencies (`ai_council_eval.cli_limits`).
Two copies of one rule drift while each stays green on its own tests, so both are driven here over
one corpus and must give the same answer — the answer each case names.

The corpus starts from the stream the client wrote on 2026-10-01 (Claude Code 2.1.286) when the
account hit its session limit: the assistant event carried `error: rate_limit`, the result
`is_error: true` and `api_error_status: 429`, and the words named no limit the earlier phrase list
knew. The case that keeps the two honest the other way is the retried overload: a call that failed
on the way and a run that then ANSWERED is an answer, not a limit.

WHAT TURNS THIS RED: either copy reading prose only, reading an earlier event over the final result,
counting a task's own error as a limit, or the two copies parting on any case.
"""

from __future__ import annotations

import json

import pytest
from ai_council_eval import cli_limits as eval_limits
from claude_bridge import cli_limits as product_limits

SAID = "You've hit your session limit · resets 8:30pm (Europe/Volgograd)"


def _assistant(text: str, *, error: str = "") -> str:
    event: dict[str, object] = {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
    if error:
        event["error"] = error
    return json.dumps(event)


def _result(text: str, *, is_error: bool, status: int | None = None) -> str:
    event: dict[str, object] = {"type": "result", "subtype": "success", "is_error": is_error, "result": text,
                                "num_turns": 1, "total_cost_usd": 0, "session_id": "s"}
    if status is not None:
        event["api_error_status"] = status
    return json.dumps(event)


_INIT = json.dumps({"type": "system", "subtype": "init", "session_id": "s", "model": "m"})

#: (name, stream, what the reading must answer).
CORPUS: list[tuple[str, list[str], str]] = [
    ("observed-session-limit",
     [_INIT, _assistant(SAID, error="rate_limit"), _result(SAID, is_error=True, status=429)], SAID),
    ("assistant-error-and-no-result", [_INIT, _assistant(SAID, error="rate_limit")], SAID),
    ("status-429", [_result("Request rejected", is_error=True, status=429)], "Request rejected"),
    ("status-529", [_result("API Error: overloaded", is_error=True, status=529)], "API Error: overloaded"),
    ("older-client-prose",
     [_result("Claude AI usage limit reached|1790700000", is_error=True)],
     "Claude AI usage limit reached|1790700000"),
    ("flagged-assistant-then-unworded-error",
     [_assistant(SAID, error="rate_limit"), _result("", is_error=True)], SAID),
    ("success", [_INIT, _assistant("done"), _result("The function is written.", is_error=False)], ""),
    ("task-error", [_result("Tool permission denied: Edit", is_error=True)], ""),
    ("answer-mentions-a-limit", [_result("You've hit your session limit", is_error=False)], ""),
    ("overload-retried-then-answered",
     [_assistant("API Error: overloaded", error="overloaded"), _assistant("the answer"),
      _result("the answer", is_error=False)], ""),
    ("noise", ["not json", json.dumps(["a", "list"]), ""], ""),
]


@pytest.mark.parametrize(("name", "stream", "expected"), CORPUS, ids=[c[0] for c in CORPUS])
def test_both_copies_answer_the_case_as_it_is_named(name: str, stream: list[str], expected: str) -> None:
    del name
    assert product_limits.account_limit(stream) == expected
    assert eval_limits.account_limit(stream) == expected


def test_the_corpus_holds_both_answers() -> None:
    """A corpus of limits only would let a copy that says «limit» to everything pass."""
    answers = {bool(expected) for _, _, expected in CORPUS}
    assert answers == {True, False}


def test_the_two_copies_read_the_same_signals() -> None:
    """The two copies' signal lists, compared by value: a status or a word added to one only is
    the drift this file exists to catch before a stream shows it."""
    assert product_limits.LIMIT_STATUSES == eval_limits.LIMIT_STATUSES
    assert product_limits.LIMIT_ERRORS == eval_limits.LIMIT_ERRORS
    assert product_limits.LIMIT_TEXT.pattern == eval_limits.LIMIT_TEXT.pattern
