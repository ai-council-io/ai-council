"""The one conversion of a proto ``Timestamp`` into what a JSON reader receives.

Four routes carried their own copy of it (jobs, profile, system_config, users), one with a note
that pulling it together was overdue; the analysis progress route would have been the fifth.
"""

from __future__ import annotations

from datetime import UTC, datetime


def timestamp_to_iso(ts: object) -> str | None:
    """ISO 8601 in UTC, or ``None`` for an unset timestamp — proto3 sends unset as zero seconds,
    and a reader shown the epoch would take it for a real moment."""
    seconds = getattr(ts, "seconds", 0)
    if not seconds:
        return None
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()
