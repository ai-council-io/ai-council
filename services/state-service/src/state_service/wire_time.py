"""Time on the wire: a datetime as a proto ``Timestamp`` or unix seconds, and back."""

from __future__ import annotations

from datetime import UTC, datetime

from ai_council_proto.ai_council.common.v1 import Timestamp


def _ts_or_empty(value: datetime | None) -> Timestamp:
    return Timestamp(seconds=int(value.timestamp())) if value else Timestamp()


def _dt_from_ts(ts: Timestamp) -> datetime | None:
    return datetime.fromtimestamp(ts.seconds, UTC) if ts and ts.seconds else None


def _unix(moment: datetime | None) -> int:
    return int(moment.timestamp()) if moment else 0
