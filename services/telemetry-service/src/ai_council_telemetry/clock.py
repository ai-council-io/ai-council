"""Which clock stamped an event, said out loud instead of inferred (AF-93).

Two different times used to live in one column. `mcp_tool_call.started_at` is the
moment the tool STARTED on the client; `client_hook_event.occurred_at` was the moment
api-gateway RECEIVED the POST, because the hook never sent a time at all and the route
stamped `int(time.time())` on arrival. Nothing on the row distinguished the two, so
"`started_at` is client time" was a statement the schema could not back.

The damage was not hypothetical and not only semantic: `ingest_lag_seconds` — the one
metric that exists to show events arriving late — measured the gateway's truncation to
whole seconds and nothing else. Measured 2026-08-19 on the live stand: 78.84 s over 163
`client_hook_event` observations, a mean of 0.48 s, which is exactly the 0.5 s that
flooring a uniformly distributed sub-second value produces. A metric that cannot report
a real delay is the AF-5 defect again in a different module.

So the row now carries both axes and names the one it has:

* ``occurred_at`` / ``started_at`` — when the event happened, per the CLIENT's clock,
  whenever the client sent one;
* ``received_at`` — when this service accepted it, per the SERVER's clock;
* ``clock_source`` — which of the two the event-time column actually holds.

``clock_source`` is stored rather than derived from ``occurred_at == received_at``,
because that equality is a coincidence a genuinely instant event could also produce, and
a reader must not have to guess which case they are looking at.

Both new columns are NULLABLE on purpose. Rows written before this migration have no
honest value to give: backfilling ``received_at = occurred_at`` would assert that the
event arrived the instant it happened, which is precisely the false claim being removed.
NULL means "written before the service recorded this", the same tri-state discipline the
follow-up detector (AF-5) and the access aggregate (AF-24) already run on.
"""

from __future__ import annotations

from enum import StrEnum

__all__ = ["CLOCK_SOURCE_VALUES", "ClockSource"]


class ClockSource(StrEnum):
    """Whose clock produced the event-time column on this row."""

    #: The client sent its own timestamp; the event-time column is the client's.
    CLIENT = "client"
    #: The client sent none, so the event-time column holds our receipt time. The row
    #: is still stored — refusing it would lose real events from hooks installed
    #: before they learned to send a time — but it never claims to be client-timed.
    RECEIPT = "receipt"


#: The persisted domain, in one place: the DB CHECK constraint, the model and the
#: ingest path all read it from here rather than restating two string literals each
#: (the seven-copies defect AF-25/AF-26 closed for `event_type`).
CLOCK_SOURCE_VALUES: tuple[str, ...] = tuple(source.value for source in ClockSource)
