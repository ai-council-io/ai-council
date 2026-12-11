"""Building an event ``Timestamp`` without inventing one, and without losing precision.

Hand-written, and it lives here for the same reason as ``hook_events.py`` and
``tenant_scope.py``: api-gateway and telemetry-service share nothing but the proto, and
``scripts/gen-proto.sh`` wipes only the ``ai_council/`` subtree beside this file.

Two defects this closes, both found by AF-93:

1. **Truncation dressed as latency.** Both gateway producers stamped
   ``Timestamp(seconds=int(time.time()))``. Flooring a sub-second value costs 0.5 s on
   average, and that average is *exactly* what the ingest-lag histogram reported for
   `client_hook_event`: 78.84 s over 163 observations on the live stand, 0.48 s mean.
   The metric was measuring this call, not the network.

2. **A stamp the producer never had.** The hook posts a body with no time in it, so the
   route stamped its own clock and the row then claimed to hold the client's. When the
   producer has no timestamp the honest wire value is the EMPTY one — proto3's zero,
   which :func:`ai_council_telemetry.grpc_handlers.converters.resolve_event_time` reads
   as "nobody said", records as ``clock_source='receipt'``, and never counts as lag.
"""

from __future__ import annotations

import time

from ai_council_proto.ai_council.common.v1 import Timestamp

__all__ = ["NO_EVENT_TIME", "now_timestamp", "timestamp_from_epoch_ms"]

#: What a producer sends when it genuinely does not know when the event happened.
#: Named so that passing it is a statement rather than an omission.
NO_EVENT_TIME = Timestamp()

_MS_PER_S = 1_000
_NANOS_PER_MS = 1_000_000
_NANOS_PER_S = _NANOS_PER_MS * _MS_PER_S


def timestamp_from_epoch_ms(epoch_ms: int | None) -> Timestamp:
    """A ``Timestamp`` from a client-supplied epoch-milliseconds value.

    ``None`` and non-positive values yield :data:`NO_EVENT_TIME`: a client that omits
    the field, or one whose clock helper failed and produced ``0``, has not told us
    when the event happened, and the difference between that and "it happened at the
    epoch" matters to nobody except a chart with a 1970 outlier on it.
    """
    if not epoch_ms or epoch_ms <= 0:
        return NO_EVENT_TIME
    seconds, millis = divmod(int(epoch_ms), _MS_PER_S)
    return Timestamp(seconds=seconds, nanos=millis * _NANOS_PER_MS)


def now_timestamp() -> Timestamp:
    """This process's clock, at the precision the wire actually carries.

    For an event this process itself produced — a delivery the gateway just made, an
    audit row a service just wrote — the producing clock IS the event clock, so
    stamping it is correct. Truncating it to whole seconds is not, which is the half of
    the old ``int(time.time())`` that had nothing to do with who owns the event.
    """
    now = time.time()
    seconds = int(now)
    nanos = int(round((now - seconds) * _NANOS_PER_S))
    if nanos >= _NANOS_PER_S:  # rounding may carry; a nanos field must not overflow
        seconds += 1
        nanos = 0
    return Timestamp(seconds=seconds, nanos=nanos)
