"""Whether a `claude -p` stream ENDED on the account's limit rather than on the task.

Every host job runs under one Claude account. When that account is at its limit the CLI still ends
like a finished run — one assistant message carrying the limit's words, a result marked `is_error` —
and every job used to read it as an answer it could not use: a failed attempt. On 2026-10-01 thirty-
two knowledge-review requests spent attempts on "You've hit your session limit · resets 8:30pm
(Europe/Volgograd)" and two calibration probes failed for good. A run that ended on the limit did
not run the task: nothing was answered and nothing was refused, and asking again before the limit
lifts changes nothing — the caller waits instead.

## What it reads, in order of authority

1. An assistant event's `error` — `rate_limit`, `overloaded`: the client's own classification.
2. An `is_error` result's `api_error_status` — 429 (rate limit), 529 (overloaded).
3. The prose of an `is_error` result, for a client that sends neither field.

All three count only when the stream ENDED on them: a run whose last result is a success answered,
whatever a call it retried on the way said.

## What it does NOT do

- Count a successful result's words. An answer may well talk about limits; only a result the client
  marked as an error is read as one.
- Decide how long to wait. :func:`limit_resets_at` passes on when the client said the limit lifts,
  and only that; an overload names no reset, and what to do without one is the caller's wait.
- Tell a limit from an overload: both mean the task did not run, and the caller's answer is the same.
- Read the reset from the limit's words ("resets 2pm (Europe/Volgograd)"): they are in the user's
  clock and language and move with the vendor; the client's `rate_limit_event` carries epoch seconds.

The eval harness keeps a dependency-free copy (`ai_council_eval.cli_limits`: a scorer with no
dependencies cannot be blamed on a version bump);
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
#: What a limit is called when the stream named it in no words of its own.
UNNAMED_LIMIT = "the account's limit"
#: `rate_limit_event` statuses under which the account may still run: their `resetsAt` is the end
#: of the window, not the end of a refusal. Every other status refuses (`rejected`, `exceeded`).
ALLOWING_STATUSES = frozenset({"allowed", "allowed_warning"})


def _text(message: object) -> str:
    content = message.get("content") if isinstance(message, dict) else None
    return " ".join(str(block.get("text") or "") for block in content or []
                    if isinstance(block, dict) and block.get("type") == "text").strip()


def _event(line: str) -> dict[str, object] | None:
    try:
        event = json.loads(line)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def account_limit(lines: Iterable[str]) -> str:
    """The limit's own words when the stream ended on the account's limit, else ''."""
    flagged, said = False, ""
    final: dict[str, object] | None = None
    for line in lines:
        event = _event(line)
        if event is None:
            continue
        if event.get("type") == "assistant" and str(event.get("error") or "") in LIMIT_ERRORS:
            flagged, said = True, said or _text(event.get("message"))
        elif event.get("type") == "result":
            final = event
    if final is None:
        return (said or UNNAMED_LIMIT) if flagged else ""
    if not final.get("is_error"):
        return ""
    text = str(final.get("result") or "")
    if final.get("api_error_status") in LIMIT_STATUSES or LIMIT_TEXT.search(text):
        return text or said or UNNAMED_LIMIT
    return (said or text or UNNAMED_LIMIT) if flagged else ""


def limit_resets_at(lines: Iterable[str]) -> int:
    """When the client said the limit that refused the stream lifts, as epoch seconds; else 0.

    Read off the last `rate_limit_event` whose status does not allow (``ALLOWING_STATUSES``) —
    measured 2026-10-13 on Claude Code 2.1.296: ``{"type": "rate_limit_event", "rate_limit_info":
    {"status": …, "resetsAt": <epoch s>, "rateLimitType": "five_hour" | "seven_day", …}}``. Asked
    only of a stream :func:`account_limit` already called limited; 0 means the client named no
    reset — an overload, an older client — and is never a moment.
    """
    resets = 0
    for line in lines:
        event = _event(line)
        if event is None or event.get("type") != "rate_limit_event":
            continue
        info = event.get("rate_limit_info")
        if not isinstance(info, dict) or str(info.get("status") or "") in ALLOWING_STATUSES:
            continue
        resets = _epoch_seconds(info.get("resetsAt"))
    return resets


def _epoch_seconds(value: object) -> int:
    """A positive number of seconds, or 0 for anything else — a bool is not a moment."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return 0
    return int(value)
