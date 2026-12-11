"""Small pure helpers reusable across Temporal workflows and their activities.

Workflow code must stay deterministic; these helpers are free of I/O,
randomness, and clock reads, so they can be called from either side.
"""

from __future__ import annotations


def coerce_int(val: object) -> int:
    """Coerce a loosely-typed scalar to int, falling back to 0.

    Used by workflows that receive JSON-decoded dicts from activities: a
    script-emitted count may come back as int, float (from ``json.loads``
    of ``"1e3"``) or string, and the workflow needs a trustworthy integer
    to feed into ``mismatch_reasons`` / output fields.

    Non-parseable input (empty string, None, bool-only, odd strings) → 0.
    """
    if isinstance(val, bool):
        # ``isinstance(True, int)`` is True in Python — guard so callers
        # don't accidentally coerce booleans to 1/0 when they meant "no
        # value". Activity result dicts that contain stray booleans would
        # otherwise silently look like counts.
        return 0
    if isinstance(val, (int, float)):
        return int(val)
    if isinstance(val, str) and val.strip():
        try:
            return int(val)
        except ValueError:
            return 0
    return 0
