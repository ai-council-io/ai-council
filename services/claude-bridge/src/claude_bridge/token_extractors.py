"""Per-runner token extractors: what ONE turn spent, by model and kind (ADR-026 §7, owner decision 2026-10-28).

Each vendor CLI reports token usage in its own shape; these pure functions turn every runner's into one
:class:`TokenUsage` — a list of :class:`ModelTokens` and whether the runner reported anything at all. They
run VM-side (the runners live there) and the result rides the terminal ``turn_complete`` event.

No price is read or carried. A dollar figure (Claude's ``total_cost_usd``, ``costUSD``) is the client's
estimate at list rates, not a bill — on a subscription nothing is billed per call at all.

## Claude: the turn's segment, not the process total

Measured on CLI 2.1.312 (`knowledge/note/f54ff5921c6f4d29a70e99ac64668712`, Mode 5 probe of 2026-10-28):

- ``usage`` is the MAIN agent only — a subagent's tokens are not in it. Not read here.
- ``modelUsage`` is every agent, but CUMULATIVE: over the process in Mode 5 (one process lives through
  every turn of a workspace task) and over the session across ``--resume``. Not read here either: a
  turn read off it would carry every turn before it.
- ``model_usage_since_last_result`` is every agent, for this result event only. The segments of a process
  add up to its ``modelUsage``. This is what a turn spent.

## What it does NOT do

- Fill in a turn a client does not segment. CLI 2.1.286 and 2.1.296 report ``modelUsage`` without
  ``model_usage_since_last_result``; their turns come out ``reported=False`` — unknown, never zeros and
  never the running total.
- Count a turn stopped while the model streamed. Claude 2.1.322 ends it on ``terminal_reason:
  "aborted_streaming"`` with an empty segment, though text had been written: the call in flight is in no
  segment, so the turn is ``reported=False``. Stopped during a tool (``aborted_tools``) nothing is in
  flight, and the segment stands.
- Name Codex's model: ``codex exec --json`` does not say which model answered
  (github.com/openai/codex/issues/14736), so the runner passes the one it asked for, possibly "".
- Split Codex and Gemini cache writes: neither charges a separate write, so ``cache_creation_*`` is 0.

Normalisation: ``input_tokens`` is always the NON-cached prompt. Claude reports it that way; Codex and
Gemini report a total prompt that includes the cached part, so the cached count is subtracted.
"""
from __future__ import annotations

from typing import Any

from claude_bridge.protocol import ModelTokens, TokenUsage

#: Claude's per-model keys, by the names a turn carries them under.
_CLAUDE_KINDS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadInputTokens": "cache_read_tokens",
    "cacheCreationInputTokens": "cache_creation_tokens",
    "cacheCreationEphemeral5mInputTokens": "cache_creation_five_minute_tokens",
    "cacheCreationEphemeral1hInputTokens": "cache_creation_one_hour_tokens",
    "thinkingTokens": "thinking_tokens",
}

#: The ``terminal_reason`` of a Claude turn stopped while the model was answering: its last call is uncounted.
_CUT_WHILE_STREAMING = "aborted_streaming"


def _as_int(value: object) -> int:
    """A usage field as a non-negative int; 0 for anything non-numeric (a bool is never a count)."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        return max(0, int(value))
    return 0


def add_usage(first: TokenUsage, second: TokenUsage) -> TokenUsage:
    """Two result segments of one turn, summed per model and kind.

    Known only when both are: a segment the client did not report makes the sum a lower bound, and a
    lower bound is not a measurement.
    """
    by_model: dict[str, ModelTokens] = {}
    for part in (*first["models"], *second["models"]):
        held = by_model.setdefault(part["model"], model_tokens(part["model"]))
        for kind, count in part.items():
            if kind != "model" and isinstance(count, int):
                held[kind] += count  # type: ignore[literal-required]
    return {"models": list(by_model.values()), "reported": first["reported"] and second["reported"]}


def model_tokens(model: str, **counts: int) -> ModelTokens:
    """One model's counts with every kind present — a kind the vendor does not report is 0."""
    out: ModelTokens = {"model": model, "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0,
                        "cache_creation_tokens": 0, "cache_creation_five_minute_tokens": 0,
                        "cache_creation_one_hour_tokens": 0, "thinking_tokens": 0}
    out.update(counts)  # type: ignore[typeddict-item]
    return out


def extract_claude_usage(result_event: dict[str, Any]) -> TokenUsage:
    """The tokens of the turn a Claude Code ``result`` event closes: its ``model_usage_since_last_result``."""
    segment = result_event.get("model_usage_since_last_result")
    if not isinstance(segment, dict) or result_event.get("terminal_reason") == _CUT_WHILE_STREAMING:
        return {"models": [], "reported": False}
    models = [
        model_tokens(str(name), **{ours: _as_int(counts.get(theirs)) for theirs, ours in _CLAUDE_KINDS.items()})
        for name, counts in segment.items() if isinstance(counts, dict)
    ]
    return {"models": models, "reported": True}


def extract_codex_usage(turn_completed_event: dict[str, Any], *, model: str) -> TokenUsage:
    """The tokens of a Codex ``turn.completed`` event (``codex exec --json``).

    Shape: ``{"usage": {"input_tokens", "cached_input_tokens", "output_tokens"}}``, ``input_tokens`` being
    the total prompt including the cached part."""
    usage = turn_completed_event.get("usage")
    if not isinstance(usage, dict):
        return {"models": [], "reported": False}
    cached = _as_int(usage.get("cached_input_tokens"))
    return {"models": [model_tokens(model, input_tokens=max(0, _as_int(usage.get("input_tokens")) - cached),
                                    output_tokens=_as_int(usage.get("output_tokens")), cache_read_tokens=cached)],
            "reported": True}


def extract_gemini_usage(gemini_output: dict[str, Any]) -> TokenUsage:
    """The tokens of a gemini-cli ``--output-format json`` answer, one entry per model it used.

    Shape: ``{"stats": {"models": {<model>: {"tokens": {"prompt", "candidates", "thoughts", "cached"}}}}}``.
    ``prompt`` includes the cached part; the output is ``candidates + thoughts`` (thinking is output)."""
    stats = gemini_output.get("stats")
    models = stats.get("models") if isinstance(stats, dict) else None
    if not isinstance(models, dict) or not models:
        return {"models": [], "reported": False}
    out: list[ModelTokens] = []
    for name, entry in models.items():
        tokens = entry.get("tokens") if isinstance(entry, dict) else None
        if not isinstance(tokens, dict):
            continue
        cached, thoughts = _as_int(tokens.get("cached")), _as_int(tokens.get("thoughts"))
        out.append(model_tokens(str(name), input_tokens=max(0, _as_int(tokens.get("prompt")) - cached),
                                output_tokens=_as_int(tokens.get("candidates")) + thoughts,
                                cache_read_tokens=cached, thinking_tokens=thoughts))
    return {"models": out, "reported": bool(out)}
