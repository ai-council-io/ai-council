"""Project a betterproto message to JSON by DERIVING its fields, never by listing them.

## Why this exists

A hand-written projection at the edge is a silent field-dropper. The moment a contract gains a
field, the mapper that enumerates fields keeps returning the old shape — and nothing fails,
because a missing key is not an error anywhere in the chain. It surfaces much later as a UI that
says "no data" over a database that has plenty.

Measured instance (AM-7.2): `GET /telemetry/tool-usage` listed three fields by hand. When the
response-quality counters were added, the RPC returned them and the edge threw them away, so the
"Answer quality" panel reported "no measured answers" while the table held 2 655 of them. The fix
was to derive the projection from the message instead of restating it, and that is what this
helper generalises — the same shape as the "correctness must not depend on a hand-maintained
registry" rule, applied to the wire edge.

## Two conversions that are not optional

* **Timestamps.** `ai_council.common.v1.Timestamp` is a message, not a scalar; the UI wants
  seconds or `null`. A raw projection would emit `{"seconds": 0, "nanos": 0}`, which reads as a
  real instant at the epoch rather than "never".
* **Absent optionals.** proto3 `optional` fields arrive as `None` when unset, and `None` must
  survive as `null`. Coercing it to a zero value would assert a measurement that was never
  taken — the distinction `DocumentIngestRun.corrected` exists to preserve.

Nested messages and repeated fields are projected the same way, recursively: a repeated message
listed by hand at one call site is how a new counter dies one level below the fix.

Int64 deliberately stays a Python int: betterproto follows protobuf's JSON mapping and renders
int64 as a STRING through `to_dict()`, which turns any UI comparison into string arithmetic.
Reading the dataclass attributes avoids that.
"""

from __future__ import annotations

__all__ = ["project_message"]


def _value(raw: object) -> object:
    # A Timestamp-shaped message: hand back seconds, or None when unset. `or None` rather than
    # `is not None` because an unset Timestamp arrives as seconds=0, which is not an instant
    # anyone means.
    seconds = getattr(raw, "seconds", None)
    if seconds is not None and hasattr(raw, "nanos"):
        return seconds or None
    # Repeated fields and nested messages get the same treatment as the top level: a list of
    # messages projected by hand one level down is the same silent field-dropper, one hop later.
    if isinstance(raw, list):
        return [_value(item) for item in raw]
    if hasattr(raw, "__dataclass_fields__"):
        return project_message(raw)
    return raw


def project_message(
    msg: object, *, exclude: frozenset[str] = frozenset(),
) -> dict[str, object]:
    """Every field of ``msg`` as JSON-ready values, derived from the message itself.

    Add a field to the contract and it reaches the client without touching this call site —
    which is the entire point. Use ``exclude`` only to withhold something deliberately (a
    secret, an internal id), and never as a way to hand-pick a subset.
    """
    fields: dict[str, object] = getattr(msg, "__dataclass_fields__", {})
    return {
        name: _value(getattr(msg, name))
        for name in fields
        if name not in exclude
    }
