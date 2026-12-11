"""A `claude -p` stream's spend is every agent's, of the whole session — one reading for both benches.

The client's result event carries three different counts, and two benches read the wrong one:

- `usage` — the MAIN agent only, and only this process's last segment. A subagent's tokens are not in it.
- `modelUsage` and `total_cost_usd` — every agent (subagents of any depth, background ones), the
  thinking, the compaction call, CUMULATIVE over the session: after `--resume` they hold the earlier
  calls too.
- `model_usage_since_last_result` — this segment only, every agent.

With a background subagent one process writes SEVERAL result events (the main agent ends a turn, the
subagent's return starts another), the last of which may be empty. Measured 2026-10-28 on Claude Code
2.1.312 (`knowledge/note/f54ff5921c6f4d29a70e99ac64668712`).

The streams under `cli_streams/` were written by the real client, not by hand, and trimmed to the
events a reader reads (init; assistant, its blocks' types and names only; result, whole), with the
session id replaced. Recorded with Sonnet in a scratch directory holding four `.txt` files:

    claude -p --output-format stream-json --verbose --strict-mcp-config --mcp-config '{"mcpServers": {}}' \\
      --model sonnet --allowedTools "Agent,Task,Read,Glob,Bash(ls:*)"   # call-1: a background subagent counts them
    claude -p --resume <session> ...                                    # call-2: "the same number plus one"

WHAT TURNS THESE RED: read `usage` instead of `modelUsage`; read the first result event instead of the
last, or the last one's empty text as the answer; add the costs of resumed calls instead of subtracting
them; report zeros where the client gave no `modelUsage`.
"""

from __future__ import annotations

import json
from pathlib import Path

from ai_council_eval import cli_stream

STREAMS = Path(__file__).parent / "cli_streams" / "background-subagent-then-resume"


def _lines(name: str) -> list[str]:
    return (STREAMS / name).read_text(encoding="utf-8").splitlines()


def _results(name: str) -> list[dict]:
    return [e for e in map(json.loads, _lines(name)) if e.get("type") == "result"]


def test_the_recorded_streams_are_the_shape_these_tests_are_about() -> None:
    """The fixture's own premise, read off the client's events: several results, one subagent, a resume."""
    first, second = _results("call-1.ndjson"), _results("call-2.ndjson")
    assert len(first) > 1, "a background subagent makes one process write several result events"
    assert first[-1]["result"] == "", "the last result event of the process carries no text"
    assert first[-1]["subagent_stats"]["spawned"] == 1
    reads = [sum(m["cacheReadInputTokens"] for m in r[-1]["modelUsage"].values()) for r in (first, second)]
    assert reads[1] > reads[0], "the resumed call's total is cumulative"


def test_the_spend_is_every_agent_not_the_main_one() -> None:
    results = _results("call-1.ndjson")
    final = results[-1]["modelUsage"]
    got = cli_stream.parse_stream(_lines("call-1.ndjson"))
    spend = got["spend"]
    assert isinstance(spend, dict)
    main_only = sum(r["usage"]["cache_read_input_tokens"] for r in results)
    assert spend["total"]["cache_read_input_tokens"] > main_only, "the subagent's reads are in the spend"
    for client_key, key in (("inputTokens", "input_tokens"), ("outputTokens", "output_tokens"),
                            ("cacheReadInputTokens", "cache_read_input_tokens"),
                            ("cacheCreationInputTokens", "cache_creation_input_tokens"),
                            ("cacheCreationEphemeral5mInputTokens", "cache_creation_5m_input_tokens"),
                            ("cacheCreationEphemeral1hInputTokens", "cache_creation_1h_input_tokens"),
                            ("thinkingTokens", "thinking_tokens")):
        assert spend["total"][key] == sum(m[client_key] for m in final.values()), key
        for model, counts in final.items():
            assert spend["by_model"][model][key] == counts[client_key], (model, key)
    assert got["subagents"] == results[-1]["subagent_stats"]


def test_the_reading_carries_tokens_and_no_price() -> None:
    """Only the numbers the API reports. `costUSD` and `total_cost_usd` are the client's estimate at list
    prices (`"costBasis": "list"`), not a bill, and are not recorded (owner decision 2026-10-28)."""
    for name in ("call-1.ndjson", "call-2.ndjson"):
        got = cli_stream.parse_stream(_lines(name))
        spend = got["spend"]
        assert isinstance(spend, dict)
        keys = [*got, *spend["total"], *(k for counts in spend["by_model"].values() for k in counts)]
        assert not [k for k in keys if "cost" in k.lower() or "usd" in k.lower()], keys
        assert all(isinstance(v, int) for v in spend["total"].values()), spend["total"]


def test_several_results_in_one_process_are_one_run() -> None:
    results = _results("call-1.ndjson")
    got = cli_stream.parse_stream(_lines("call-1.ndjson"))
    assert got["results"] == len(results)
    assert got["answer"] == "4", "the last result with text is the answer; the empty one after it is not"
    assert got["num_turns"] == sum(r["num_turns"] for r in results), "each result counts its own turns"
    first = sum(m["cacheReadInputTokens"] for m in results[0]["modelUsage"].values())
    assert got["spend"]["total"]["cache_read_input_tokens"] != first, "the first result is not the run's total"  # type: ignore[index]
    assert (got["session_id"], got["model"]) == ("recorded-session", "claude-sonnet-5-5")
    assert got["client"] == "2.1.312" and got["limit"] == "" and got["is_error"] is False


def test_a_resumed_call_is_the_difference_of_two_session_totals() -> None:
    earlier = cli_stream.parse_stream(_lines("call-1.ndjson"))
    later = cli_stream.parse_stream(_lines("call-2.ndjson"))
    total = cli_stream.spend_between(earlier["spend"], later["spend"])["total"]  # type: ignore[arg-type]
    assert isinstance(total, dict)
    # The client's own per-segment count, an independent field: the resumed call wrote one result event.
    (own,) = _results("call-2.ndjson")
    since = own["model_usage_since_last_result"]
    for client_key, key in (("cacheReadInputTokens", "cache_read_input_tokens"), ("outputTokens", "output_tokens"),
                            ("cacheCreationInputTokens", "cache_creation_input_tokens")):
        assert total[key] == sum(m[client_key] for m in since.values()), key
    later_total = later["spend"]["total"]  # type: ignore[index]
    assert total["cache_read_input_tokens"] < later_total["cache_read_input_tokens"], (
        "a resumed call's total holds the calls before it")


def test_a_call_after_one_whose_spend_is_unknown_has_an_unknown_spend() -> None:
    """The call before named no total (killed, an older client): its share is unknown, so this call's is
    too. Reading it as zero would book the whole session's spend on this one call."""
    later = cli_stream.parse_stream(_lines("call-2.ndjson"))["spend"]
    assert isinstance(later, dict)
    assert cli_stream.spend_between({}, later) == {}
    opened = cli_stream.spend_between(None, later)
    assert opened["total"] == later["total"], "a call that opened the session spent its whole total"
    assert cli_stream.spend_between(later, {}) == {}


def test_a_stream_that_names_no_model_usage_says_so_instead_of_zeros() -> None:
    older_client = [
        json.dumps({"type": "system", "subtype": "init", "session_id": "s", "model": "m",
                    "claude_code_version": "2.1.200"}),
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": "ok",
                    "total_cost_usd": 0.1, "usage": {"input_tokens": 5}}),
    ]
    got = cli_stream.parse_stream(older_client)
    assert got["spend"] == {} and "modelUsage" in str(got["spend_unread"])
    killed = cli_stream.parse_stream(older_client[:1])
    assert killed["spend"] == {} and killed["spend_unread"], "a run killed before its result read no spend"
    assert killed["num_turns"] is None


def test_the_answer_the_denials_and_the_tool_calls_come_from_the_stream() -> None:
    lines = [
        json.dumps({"type": "system", "subtype": "init", "session_id": "abc", "model": "m1",
                    "claude_code_version": "2.1.285"}),
        "not json",
        json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read"}]}}),
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 7,
                    "result": "Итог: мост передаёт сессию.", "total_cost_usd": 0.5,
                    "permission_denials": [{"tool_name": "Edit"}]}),
    ]
    got = cli_stream.parse_stream(lines)
    assert got["answer"] == "Итог: мост передаёт сессию." and got["num_turns"] == 7
    assert got["denied"] == ["Edit"] and got["tool_uses"] == 1
    assert (got["session_id"], got["model"], got["client"]) == ("abc", "m1", "2.1.285")
