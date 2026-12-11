"""A task's tokens, summed by kind from its own history rows — what the token budget is checked against.

Owner decision 2026-10-28 (`knowledge/decision/504bfc4e910c410599ed3b153eea3795`): no prices; a task's
budget is caps per kind of token. The rows are the ones ``ai_council_shared.prompt_events`` writes: a
``turn_complete`` or an ``error`` carries ``tokens = {"reported", "models": [{"model", <kind>: n}]}``.

A turn has exactly ONE terminal row (``chat_storage.ChatStorage.append_chat_message``: a later terminal supersedes the
earlier one in place), so every terminal row is one turn, and the agent puts every token of a run on that
run's terminal (``council_agent.turn.events._take_unrecorded``).

## What it does NOT do

- Count a turn that reported nothing as zero. A terminal without tokens, or with ``reported`` false — a
  client too old to segment its spend, a row written before 2026-10-28, a turn the gateway or the
  orchestrator closed after losing the agent — is counted in ``turns_without_tokens``; the sums are then
  a lower bound and say so by that count.
- Weigh one kind against another: the kinds stay apart — any weights would be a price.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

#: The kinds a cap may name, summed over every model. The cache-write split and the thinking stay in the
#: rows: a cap on all cache writes is the one a person can reason about, and thinking is inside output.
CAP_KINDS = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_creation_tokens")

TERMINAL_KINDS = ("turn_complete", "error")


@dataclass(frozen=True)
class TokenSummary:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    turns_with_tokens: int = 0
    turns_without_tokens: int = 0


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def reported_tokens(tokens: object) -> dict | None:
    """``tokens`` when it is a spend somebody measured, else ``None``."""
    return tokens if isinstance(tokens, dict) and tokens.get("reported") is True else None


def summarize(rows: Iterable[tuple[str, object]]) -> TokenSummary:
    """Sum ``(kind, tokens)`` pairs of a task's terminal rows — one per turn."""
    sums = dict.fromkeys(CAP_KINDS, 0)
    with_tokens = without_tokens = 0
    for kind, tokens in rows:
        if kind not in TERMINAL_KINDS:
            continue
        reported = reported_tokens(tokens)
        with_tokens += reported is not None
        without_tokens += reported is None
        for model in (reported or {}).get("models") or []:
            if isinstance(model, dict):
                for key in CAP_KINDS:
                    sums[key] += _count(model.get(key))
    return TokenSummary(**sums, turns_with_tokens=with_tokens, turns_without_tokens=without_tokens)


def carry_spent_tokens(superseded: object, superseding: dict | None) -> dict | None:
    """The payload a superseding terminal is stored with: its own, keeping the superseded row's tokens
    when it reports none of its own.

    Only the agent measures what a turn spent. The gateway's and the orchestrator's failures (lost agent,
    lost dispatch) report nothing, and arrive AFTER the agent's own error when they arrive at all — without
    this the later, better-informed failure erases what the turn spent. Two measured reports are not added
    together: one turn has one run's terminal, and a second measured one is that terminal delivered again.
    """
    if superseding is not None and reported_tokens(superseding.get("tokens")) is not None:
        return superseding
    kept = reported_tokens(superseded.get("tokens")) if isinstance(superseded, dict) else None
    return superseding if kept is None else {**(superseding or {}), "tokens": kept}
