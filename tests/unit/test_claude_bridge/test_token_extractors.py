"""Per-runner token extractors: one turn's tokens by model and kind, never a price (owner decision 2026-10-28).

The Claude cases run on a stream the client itself wrote — Mode 5, two messages in ONE process, the first
starting a background subagent (CLI 2.1.312, `cli_streams/mode5-two-turns-background-subagent.ndjson`).
"""

from __future__ import annotations

import json
from pathlib import Path

from claude_bridge.token_extractors import extract_claude_usage, extract_codex_usage, extract_gemini_usage

STREAM = Path(__file__).parent / "cli_streams" / "mode5-two-turns-background-subagent.ndjson"
KINDS = {"inputTokens": "input_tokens", "outputTokens": "output_tokens", "cacheReadInputTokens": "cache_read_tokens",
         "cacheCreationInputTokens": "cache_creation_tokens",
         "cacheCreationEphemeral5mInputTokens": "cache_creation_five_minute_tokens",
         "cacheCreationEphemeral1hInputTokens": "cache_creation_one_hour_tokens", "thinkingTokens": "thinking_tokens"}


def _results() -> list[dict]:
    events = [json.loads(line) for line in STREAM.read_text(encoding="utf-8").splitlines() if line.strip()]
    return [e for e in events if e.get("type") == "result"]


def _recorded_result(name: str) -> dict:
    """The first `result` of a stream recorded from claude 2.1.322 (`fixtures/claude_2_1_322_<name>.jsonl`)."""
    path = Path(__file__).parent / "fixtures" / f"claude_2_1_322_{name}.jsonl"
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return next(e for e in events if e.get("type") == "result")


class TestClaudeUsage:
    def test_each_result_carries_its_own_segment_not_the_process_total(self) -> None:
        """In Mode 5 the client's `modelUsage` keeps counting across the turns of one process; a turn's
        tokens are `model_usage_since_last_result`, so the second message's turn is its own 3 output
        tokens, not the 148 the process has spent."""
        results = _results()
        last = extract_claude_usage(results[-1])
        assert last["reported"] is True
        (model,) = last["models"]
        assert model["model"] == "claude-sonnet-5-5" and model["output_tokens"] == 3
        cumulative = results[-1]["modelUsage"]["claude-sonnet-5-5"]["outputTokens"]
        assert cumulative > 100, "the control: the process total is far larger than this turn"

    def test_the_segments_add_up_to_what_the_process_spent_every_agent_included(self) -> None:
        results = _results()
        totals: dict[str, int] = {}
        for result in results:
            for model in extract_claude_usage(result)["models"]:
                for key in KINDS.values():
                    totals[key] = totals.get(key, 0) + int(model[key])  # type: ignore[literal-required]
        final = results[-1]["modelUsage"]
        for theirs, ours in KINDS.items():
            assert totals[ours] == sum(m[theirs] for m in final.values()), ours
        first = results[0]
        subagent_inclusive = extract_claude_usage(first)["models"][0]["cache_creation_tokens"]
        assert subagent_inclusive > first["usage"]["cache_creation_input_tokens"], "`usage` is the main agent only"

    def test_the_turn_carries_no_price(self) -> None:
        usage = extract_claude_usage(_results()[0])
        keys = [*usage, *(k for m in usage["models"] for k in m)]
        assert not [k for k in keys if "cost" in k or "usd" in k], keys

    def test_a_client_without_the_segment_reports_unknown_never_the_process_total(self) -> None:
        """CLI 2.1.286 and 2.1.296 report `modelUsage` but not `model_usage_since_last_result`. Their
        `modelUsage` is the process's (or, after `--resume`, the session's) running total, so it cannot
        stand for a turn: the turn's spend is unknown, which is not zero."""
        older = {k: v for k, v in _results()[-1].items() if k != "model_usage_since_last_result"}
        assert extract_claude_usage(older) == {"models": [], "reported": False}

    def test_an_empty_segment_is_a_known_zero(self) -> None:
        """A background subagent's process may end on a result event that spent nothing."""
        assert extract_claude_usage({"model_usage_since_last_result": {}}) == {"models": [], "reported": True}

    def test_a_result_cut_while_the_model_streamed_is_unknown_never_a_known_zero(self) -> None:
        """Stopped mid-answer, claude 2.1.322 ends on `terminal_reason: aborted_streaming` with an EMPTY
        segment and an all-zero `usage`, though the model had already written text: the call it was
        streaming is in no segment. What the result reports is a lower bound, not a measurement."""
        cut = _recorded_result("interrupt_while_streaming")
        assert cut["terminal_reason"] == "aborted_streaming"
        assert cut["model_usage_since_last_result"] == {}
        assert extract_claude_usage(cut) == {"models": [], "reported": False}

    def test_a_result_stopped_while_a_tool_ran_keeps_its_measured_segment(self) -> None:
        """The control: stopped during a tool (`aborted_tools`), no model call was in flight, so the segment
        is everything the turn spent."""
        stopped = _recorded_result("interrupt_with_a_message_queued")
        assert stopped["terminal_reason"] == "aborted_tools"
        usage = extract_claude_usage(stopped)
        assert usage["reported"] is True
        assert [m["output_tokens"] for m in usage["models"]] == [93]


class TestCodexUsage:
    def test_subtracts_cached_from_total_input(self) -> None:
        usage = extract_codex_usage({"usage": {"input_tokens": 1000, "cached_input_tokens": 300, "output_tokens": 50}},
                                    model="gpt-5")
        assert usage["reported"] is True
        (model,) = usage["models"]
        assert (model["model"], model["input_tokens"], model["cache_read_tokens"], model["output_tokens"]) == (
            "gpt-5", 700, 300, 50)
        assert model["cache_creation_tokens"] == 0

    def test_cached_exceeding_input_clamps_to_zero(self) -> None:
        usage = extract_codex_usage({"usage": {"input_tokens": 10, "cached_input_tokens": 30}}, model="")
        assert usage["models"][0]["input_tokens"] == 0

    def test_no_usage_block_is_unknown(self) -> None:
        assert extract_codex_usage({}, model="gpt-5") == {"models": [], "reported": False}


class TestGeminiUsage:
    def test_every_model_the_turn_used_is_kept_apart(self) -> None:
        data = {"stats": {"models": {
            "gemini-2.5-pro": {"tokens": {"prompt": 900, "candidates": 40, "thoughts": 60, "cached": 400}},
            "gemini-2.5-flash": {"tokens": {"prompt": 100, "candidates": 5}},
        }}}
        usage = extract_gemini_usage(data)
        by_model = {m["model"]: m for m in usage["models"]}
        pro = by_model["gemini-2.5-pro"]
        assert (pro["input_tokens"], pro["cache_read_tokens"], pro["output_tokens"], pro["thinking_tokens"]) == (
            500, 400, 100, 60), "thoughts are output, and reported apart"
        assert by_model["gemini-2.5-flash"]["output_tokens"] == 5

    def test_no_stats_is_unknown(self) -> None:
        assert extract_gemini_usage({}) == {"models": [], "reported": False}
        assert extract_gemini_usage({"stats": {"models": {}}}) == {"models": [], "reported": False}
