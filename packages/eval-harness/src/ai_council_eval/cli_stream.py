"""What a `claude -p` stream says about the run — one reading for both benches (`delivery_bench`,
`currency_bench`): the session, the model, how it ended, the answer, and what the run spent.

Both runners used to parse the stream themselves, and both read the spend from the field that leaves
most of it out. Two copies of one reading is how that went unnoticed.

## What the client's result event counts

Measured 2026-10-28 on Claude Code 2.1.312 (`knowledge/note/f54ff5921c6f4d29a70e99ac64668712`); the
streams in `tests/unit/test_eval_harness/cli_streams/` were written by the client itself.

- `usage` — the MAIN agent only, and only this process's last segment. A subagent's tokens are not in
  it. Not read here.
- `modelUsage` — every agent (subagents at any depth, background ones), the thinking (inside
  `outputTokens`) and the compaction call, CUMULATIVE over the session: after `--resume` it holds the
  earlier calls too. `spend` is its token counts, off the LAST result event. A resumed call's own
  spend is `spend_between` the session's totals before and after it.
- `model_usage_since_last_result` — one segment, every agent. Not read here: a call that wrote several
  result events has several segments, and two totals answer for the whole call.

With a background subagent one process writes SEVERAL result events: the main agent ends a turn and the
subagent's return starts another. Each counts its own `num_turns`; the last one may carry no text.

## What it does NOT do

- Fill in a spend the stream does not give. A stream with no `modelUsage` (an older client, a run
  killed before its result) has `spend == {}` and `spend_unread` saying why — never zeros, and never
  `usage`, which would quietly drop every subagent.
- Record a price. `total_cost_usd` and each model's `costUSD` are the client's estimate at list prices
  (`"costBasis": "list"`), not a bill: on a subscription nothing is billed per call at all. Only the
  token counts the API reports are kept (owner decision 2026-10-28).
- Say whether a call killed before its result is in the totals the NEXT `--resume` reports. Not
  measured.
"""

from __future__ import annotations

import json
from collections.abc import Iterable

from ai_council_eval import cli_limits

#: The client's `modelUsage` keys, by the names a record carries them under — the API's own.
SPEND_KINDS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadInputTokens": "cache_read_input_tokens",
    "cacheCreationInputTokens": "cache_creation_input_tokens",
    "cacheCreationEphemeral5mInputTokens": "cache_creation_5m_input_tokens",
    "cacheCreationEphemeral1hInputTokens": "cache_creation_1h_input_tokens",
    "thinkingTokens": "thinking_tokens",
}


def _events(lines: Iterable[str]) -> list[dict]:
    out = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            out.append(event)
    return out


def _number(value: object) -> int | float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def totalled(by_model: dict[str, dict[str, int | float]]) -> dict[str, object]:
    """A spend in the shape every reader of it expects: per model, and summed over the models."""
    total: dict[str, int | float] = {}
    for counts in by_model.values():
        for key, n in counts.items():
            total[key] = total.get(key, 0) + n
    return {"by_model": by_model, "total": total}


def _spend_of(model_usage: object) -> dict[str, object]:
    """The client's `modelUsage`, renamed, per model and summed; {} when the event names none. A kind the
    client did not report is absent, not zero."""
    if not isinstance(model_usage, dict):
        return {}
    by_model = {
        str(model): {ours: n for theirs, ours in SPEND_KINDS.items() if (n := _number(counts.get(theirs))) is not None}
        for model, counts in model_usage.items() if isinstance(counts, dict)
    }
    return totalled(by_model) if by_model else {}


def spend_between(earlier: dict[str, object] | None, later: dict[str, object]) -> dict[str, object]:
    """What one call spent: the session's total after it minus the total before it, per model and kind.

    `earlier` is None for a call that opened the session. An empty spend on either side is unknown, and
    so is the difference: {} rather than a total that would pass for one call's spend."""
    later_models = later.get("by_model")
    if not isinstance(later_models, dict) or earlier == {}:
        return {}
    before = earlier.get("by_model") if earlier else {}
    before = before if isinstance(before, dict) else {}
    return totalled({
        model: {key: n - before.get(model, {}).get(key, 0) for key, n in counts.items()}
        for model, counts in later_models.items()
    })


def _read_init(events: list[dict]) -> dict[str, object]:
    init = next((e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), {})
    return {"session_id": str(init.get("session_id") or ""), "model": str(init.get("model") or ""),
            "client": str(init.get("claude_code_version") or "")}


def _turns(results: list[dict]) -> int | None:
    """Each result event counts its own turns, so a process's turns are their sum."""
    turns = [n for r in results if isinstance(n := r.get("num_turns"), int) and not isinstance(n, bool)]
    return sum(turns) if turns else None


def _answer(results: list[dict]) -> str:
    """The last result event that says something: the one after it may be empty."""
    return next((str(r["result"]) for r in reversed(results) if str(r.get("result") or "").strip()), "")


def _denied(results: list[dict]) -> list[str]:
    return [str(d.get("tool_name") or "") for r in results for d in r.get("permission_denials") or []
            if isinstance(d, dict)]


def _read_spend(last: dict, any_result: bool) -> dict[str, object]:
    spend = _spend_of(last.get("modelUsage"))
    unread = ("" if spend else
              "the client's result names no modelUsage" if any_result else "the stream has no result event")
    stats = last.get("subagent_stats")
    return {"spend": spend, "spend_unread": unread, "subagents": stats if isinstance(stats, dict) else {}}


def _read_results(results: list[dict]) -> dict[str, object]:
    last = results[-1] if results else {}
    return {
        "result": str(last.get("subtype") or ""),
        "is_error": any(bool(r.get("is_error")) for r in results) if results else None,
        "num_turns": _turns(results),
        "answer": _answer(results),
        "results": len(results),
        "denied": _denied(results),
        **_read_spend(last, bool(results)),
    }


def parse_stream(lines: Iterable[str]) -> dict[str, object]:
    """What the stream says about the run; the module docstring says what each figure counts."""
    lines = list(lines)
    events = _events(lines)
    results = [e for e in events if e.get("type") == "result"]
    out = {**_read_init(events), **_read_results(results)}
    if results and results[-1].get("session_id"):
        out["session_id"] = str(results[-1]["session_id"])
    out["tool_uses"] = sum(
        1 for e in events if e.get("type") == "assistant" and isinstance(e.get("message"), dict)
        for block in e["message"].get("content") or [] if isinstance(block, dict) and block.get("type") == "tool_use"
    )
    # The account's limit, read off the stream's own fields (`cli_limits`): such a run measured nothing.
    out["limit"] = cli_limits.account_limit(lines)
    return out
