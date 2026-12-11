"""Whether a `claude -p` stream ended on the ACCOUNT's limit rather than on the task — one reading for both
benches (`delivery_bench`, `currency_bench`).

A run that ended on the account's limit measured nothing: no bench records it, and the runner waits and
runs it again. Both runners used to recognise one by matching the result's PROSE against a list of
phrases (`usage limit|rate limit|429…`), and the client's wording moved. On 2026-10-01 a session limit
read "You've hit your session limit · resets 5:30am (Europe/Volgograd)" — none of the listed phrases —
and seventeen runs of the currency stand were recorded as runs whose planted entry never reached the
agent: four seconds each, one turn, cost 0.

## What it reads, in order of authority

1. An assistant event's `error` — `rate_limit`, `overloaded`: the client's own classification.
2. An `is_error` result's `api_error_status` — 429 (rate limit), 529 (overloaded).
3. The prose of an `is_error` result, for a client that sends neither field.

All three count only when the stream ENDED on them: a run whose last result is a success answered,
and that answer is a measurement, whatever a call the client retried on the way said.

## What it does NOT do

- Count a successful result's words. An answer may well talk about limits; only a result the client
  marked as an error is read as one.
- Say how long to wait. A session limit lifts in hours, an overload in seconds; the runner's wait loop
  owns that, and this only says that the run measured nothing.

The product reads the same rule in its runner core (`claude_bridge.cli_limits`, which every host job
judges a run by); this copy stays here because the harness takes no dependencies.
`tests/unit/test_claude_bridge/test_the_account_limit_is_read_one_way.py` holds the two to one corpus.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable

#: `api_error_status` values that mean the account or the service, not the task: rate limit, overloaded.
LIMIT_STATUSES = frozenset({429, 529})
#: An assistant event's `error` values with the same meaning.
LIMIT_ERRORS = frozenset({"rate_limit", "overloaded"})
#: The prose fallback, for a client that classifies nothing.
LIMIT_TEXT = re.compile(r"usage limit|rate limit|session limit|weekly limit|hit your [\w ]{0,20}limit|"
                        r"overloaded|quota|\b429\b|\b529\b", re.I)


def _text(message: object) -> str:
    content = message.get("content") if isinstance(message, dict) else None
    return " ".join(str(block.get("text") or "") for block in content or []
                    if isinstance(block, dict) and block.get("type") == "text").strip()


def account_limit(lines: Iterable[str]) -> str:
    """The limit's own words when the stream ended on the account's limit, else ''."""
    flagged, said = False, ""
    final: dict | None = None
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "assistant" and str(event.get("error") or "") in LIMIT_ERRORS:
            flagged, said = True, said or _text(event.get("message"))
        elif event.get("type") == "result":
            final = event
    if final is None:
        return (said or "the account's limit") if flagged else ""
    if not final.get("is_error"):
        return ""
    text = str(final.get("result") or "")
    if final.get("api_error_status") in LIMIT_STATUSES or LIMIT_TEXT.search(text):
        return text or said or "the account's limit"
    return (said or text or "the account's limit") if flagged else ""
