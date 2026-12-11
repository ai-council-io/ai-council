"""The seven numbers that cross every hop between the access aggregate and the panel.

`knowledge_access_daily` records two facts about one entry that its `access_count`
sum cannot express: WHICH CHANNEL delivered it (an MCP tool call the agent made, or a
hook injection it did not ask for), and, for the hook half, WHAT THE CLIENT SAID IT
DID with the delivery — showed the body whole, quoted the opening lines, printed the
name only, or showed nothing at all.

## What this module does NOT do

It does not compute the residual, and it cannot. Only a READER knows whether it has
every part in hand — the aggregate row carries them, an entry rejoined to a title
carries them, and a partial projection somewhere in between may not. So the subtraction
lives at the surface that renders it, per
`a-computed-signal-must-be-rendered-where-it-is-read`, and this module only guarantees
that every part survives the trip.

Nor does it make the tiers TRUE. They are the client's account of itself: the hook is
what reports them, so an install whose hooks predate the render report reports nothing
and every tier reads zero. That zero means "no client spoke", not "shown zero times".

## Three buckets, not two — and the third is what the residual used to swallow

A hook delivery falls into exactly one of three, and the seventh count exists because
the first version of this chain had only two:

    reported        the four tiers               a client said what it did with it
    unreportable    `unreportable_hook_count`    it predates the first render report
                                                 this tenant ever saw, so no client
                                                 could have accounted for it
    unreported      hook_count minus the other   reporting demonstrably worked that
                    two                          day and no report came — the ONLY
                                                 one of the three that is evidence
                                                 of a loss

`hook_count - sum(tiers)`, the residual as first shipped, is the last two ADDED
TOGETHER, and three texts documented it as the third alone. Measured on the live
install 2026-09-09: 6 140 rows carrying a residual of 46 365, of which **100 %** came
from days older than the first render report. Every unit of it read as a lost report,
and not one of them was.

The denominator a reader divides by is therefore `hook_count - unreportable_hook_count`,
never `hook_count` — the second is the shape
`a-metric-that-cannot-be-computed-says-so-and-never-reports-zero` rule 2 forbids, and
on this install it is structurally zero for every row.

Which way the third bucket errs, said out loud: the watermark is the first day a report
was SEEN, so the window between a client rollout starting and its first report arriving
is counted as reportable. That over-states loss — a false alarm rather than a false
clean bill. The converse mistake would need every report of the install's first
reporting day to be lost, which no instrument short of version-stamping the client
could tell from the producer not existing.

## Why it lives in shared rather than in telemetry-service

`RENDER_TIER_COLUMNS` began as that service's storage vocabulary — a map from tier to
DB column. It stopped being private the moment those same strings became the proto
field names, the JSON keys and the UI's property names, which was a deliberate choice:
one name from the column through to the panel, so a single grep finds every hop. A
constant that three services must agree on is shared code by the project's own rule,
and a second copy of it in rag-service or api-gateway would be two answers to one
question with nothing to notice the drift.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from ai_council_shared.hook_events import HookEvent, identifier_keys_for

__all__ = [
    "DELIVERY_COUNT_FIELDS",
    "RENDER_TIERS",
    "RENDER_TIER_COLUMNS",
    "DeliveryCounts",
    "delivery_counts",
]

#: The tiers a render report partitions its delivery into, most expensive first.
#:
#: Taken from the shared vocabulary rather than restated: these are the very keys the
#: gateway sanitises on the way in (`sanitise_client_payload`) and the formatter fills
#: on the way out, and a tier nobody here had heard of would be folded into nothing and
#: then reported as a zero — a claim about the entry made out of a name we did not know.
RENDER_TIERS: tuple[str, ...] = identifier_keys_for(HookEvent.KNOWLEDGE_RENDERED.value)

#: Where each tier lands in `knowledge_access_daily`, and — the same strings — on the
#: wire and in the panel.
#:
#: A map rather than a rule, because there is no rule: three columns are `shown_<tier>`
#: and the fourth is `not_shown`, and forcing them into one pattern would give the table
#: a column named `shown_not_shown`. It is option 2 of
#: `correctness-must-not-depend-on-a-hand-maintained-registry` — the registry stays and
#: forgetting it is impossible, because two gates derive from it:
#: `test_a_report_of_what_was_shown_is_counted_apart_from_the_delivery.py` compares its
#: keys against :data:`RENDER_TIERS` and every value against the model's columns, and
#: `test_the_render_report_reaches_the_panel_at_every_hop.py` demands every value be
#: declared and filled at each of the five hops to the reader. A fifth tier therefore
#: fails the build in both places instead of being silently dropped.
RENDER_TIER_COLUMNS: dict[str, str] = {
    "whole": "shown_whole",
    "quoted": "shown_quoted",
    "named": "shown_named",
    "not_shown": "not_shown",
}

#: Everything that must cross a hop, in the order a reader meets it: the two channels
#: the sum could not tell apart, the four tiers refining the hook half, and the part of
#: that half no tier could ever have refined.
#:
#: DERIVED, so that adding a tier extends it by existing. The four downstream sites that
#: copy these values between representations spread this tuple rather than listing names
#: — see :func:`delivery_counts`.
DELIVERY_COUNT_FIELDS: tuple[str, ...] = (
    "tool_count",
    "hook_count",
    *RENDER_TIER_COLUMNS.values(),
    "unreportable_hook_count",
    "silent_client_hook_count",
)


@dataclass(frozen=True, kw_only=True)
class DeliveryCounts:
    """The seven counts, as a base a service's own row type can inherit.

    Declared literally rather than synthesised from :data:`DELIVERY_COUNT_FIELDS`,
    because a dynamically built dataclass is invisible to the type checker, and the
    type checker is the cheapest gate this chain has. The two are held in step by
    `test_the_render_report_reaches_the_panel_at_every_hop.py`, which asserts this
    class carries exactly those names — so a tier added to the registry and forgotten
    here fails the build rather than travelling as far as the last hop that names it.

    `kw_only` so that an inheriting dataclass may declare fields WITHOUT defaults after
    these: without it, Python refuses the subclass outright, and the workaround —
    giving every field a default — would let a row be built with counts silently
    missing, which is the failure this whole chain exists to prevent.

    Defaults are zero, and that is a decision about ONE case: a row read from a day
    older than the render report, where the tier columns are NOT NULL zeros. It is not
    a licence to omit them anywhere else, and nothing in this module supplies a zero
    for a field a producer failed to send — see :func:`delivery_counts`.

    A zero `unreportable_hook_count` says every delivery could have been reported on,
    which makes the whole residual read as loss. That is the same direction the
    watermark already errs in — a false alarm rather than a false clean bill — so the
    default is safe here for the same reason, and for no other.
    """

    tool_count: int = 0
    hook_count: int = 0
    shown_whole: int = 0
    shown_quoted: int = 0
    shown_named: int = 0
    not_shown: int = 0
    #: Of `hook_count`, how much landed on a day older than the first render report
    #: this tenant ever saw. Not a tier and not a report: it is the population that
    #: COULD NOT answer, and it exists so the rest of the residual can mean "a report
    #: was owed and did not come".
    unreportable_hook_count: int = 0
    #: Of `hook_count`, how much went to a session that reported NOTHING that day.
    #: The watermark above is tenant-wide, so it cannot see this: one session
    #: reporting makes every other session's deliveries look accountable. Measured
    #: live 2026-09-09 on days at or after the watermark — 443 of 921 deliveries on
    #: one day, 0 of 689 on the next.
    silent_client_hook_count: int = 0


def delivery_counts(source: object) -> dict[str, int]:
    """Read the seven counts off anything that carries them by name.

    For copying one representation of a delivery into the next — an aggregate row into
    a proto message, a message into a rejoined entry, an entry into a JSON body. Each
    of those sites is a hand-written field-by-field projection, which is precisely the
    shape that drops whatever it does not name: this hop has eaten `branches` three
    times and `days_with_lost_events` once, always silently.

    Raises `AttributeError` when the source is missing a field, deliberately. The
    tempting `getattr(source, name, 0)` would turn a hop that lost a field into one
    reporting a confident zero — the exact defect described in
    `a-metric-that-cannot-be-computed-says-so-and-never-reports-zero`, manufactured by
    the helper meant to prevent it. A caller with a genuinely partial source states
    that itself; it does not get it by default.
    """
    return {name: int(getattr(source, name)) for name in DELIVERY_COUNT_FIELDS}


def _assert_class_matches_registry() -> None:
    """Import-time control, so the two declarations cannot part company in silence."""
    declared = {field.name for field in fields(DeliveryCounts)}
    if declared != set(DELIVERY_COUNT_FIELDS):
        message = (
            f"DeliveryCounts declares {sorted(declared)} but the registry names "
            f"{sorted(DELIVERY_COUNT_FIELDS)} — a tier was added to one and not the other"
        )
        raise AssertionError(message)


_assert_class_matches_registry()
