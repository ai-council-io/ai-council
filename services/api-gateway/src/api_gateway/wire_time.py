"""A unix time from the wire as the browser reads it: ISO-8601, and ``None`` for "never".

**What this does NOT cover:** a proto ``Timestamp`` message. Those routes decide their own
absence (``""`` on some surfaces, ``None`` on others) and read ``.seconds`` off a message; this
module is for the plain ``int64`` seconds a proto field carries when 0 means "never happened".
"""

from __future__ import annotations

from datetime import UTC, datetime


def unix_moment(seconds: object) -> str | None:
    """A unix time as ISO-8601, or ``None`` for 0 — "never" is not the epoch.

    1970 is a moment: a reader handed it would show a time nobody observed, and one treating
    it as a watermark would consider everything that ever happened.
    """
    value = int(seconds or 0)  # type: ignore[call-overload]
    return datetime.fromtimestamp(value, tz=UTC).isoformat() if value > 0 else None
