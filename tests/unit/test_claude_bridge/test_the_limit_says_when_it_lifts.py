"""A stream that ended on the account's limit says when the limit lifts — in a field, not in words.

`claude -p --output-format stream-json` writes a `rate_limit_event` beside the turn. Measured on
2026-10-13 (Claude Code 2.1.296), an allowed run:

    {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "resetsAt": 1791907200,
     "rateLimitType": "five_hour", ..., "unifiedWindows": {"five_hour": {...}, "seven_day": {...}}}}

The words "resets 2pm (Europe/Volgograd)" in the limit's text carry the same fact in the user's
clock and language, and they move with the vendor; `resetsAt` is epoch seconds. Only an event whose
status does not ALLOW names the reset of the refusal: an allowed event's `resetsAt` is the window's
end, which says nothing about a run stopped by an overload.
"""

from __future__ import annotations

import json

from claude_bridge.cli_limits import limit_resets_at

_RESETS = 1_792_494_000


def _limit_event(status: str, resets_at: object = _RESETS) -> str:
    return json.dumps({"type": "rate_limit_event", "rate_limit_info": {
        "status": status, "resetsAt": resets_at, "rateLimitType": "seven_day",
    }})


_SAID = "You've hit your weekly limit · resets 2pm (Europe/Volgograd)"
_ASSISTANT = json.dumps({"type": "assistant", "error": "rate_limit",
                         "message": {"content": [{"type": "text", "text": _SAID}]}})
_RESULT = json.dumps({"type": "result", "is_error": True, "result": _SAID, "api_error_status": 429})


def test_a_refusing_event_names_its_reset() -> None:
    assert limit_resets_at([_limit_event("rejected"), _ASSISTANT, _RESULT]) == _RESETS


def test_any_status_that_does_not_allow_names_its_reset() -> None:
    """The bridge has met `exceeded`, the SDK names `rejected`: a status is read by what it is
    not, so a renamed refusal still names its reset."""
    assert limit_resets_at([_limit_event("exceeded"), _RESULT]) == _RESETS


def test_an_allowing_event_names_no_reset() -> None:
    """A run stopped by an overload under an allowed window: the window's end is not the
    moment the task can run again."""
    for status in ("allowed", "allowed_warning"):
        assert limit_resets_at([_limit_event(status), _RESULT]) == 0


def test_a_stream_without_the_event_names_no_reset() -> None:
    assert limit_resets_at([_ASSISTANT, _RESULT]) == 0


def test_the_last_refusing_event_decides() -> None:
    later = _RESETS + 3600
    assert limit_resets_at([_limit_event("rejected"), _limit_event("rejected", later)]) == later


def test_a_reset_that_is_not_a_number_is_no_reset() -> None:
    for value in ("2pm", None, -5, True):
        assert limit_resets_at([_limit_event("rejected", value)]) == 0, value


def test_lines_that_are_not_events_are_skipped() -> None:
    assert limit_resets_at(["", "not json", "[1, 2]", _limit_event("rejected")]) == _RESETS
