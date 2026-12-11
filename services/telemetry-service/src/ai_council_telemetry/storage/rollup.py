"""Folding delivery events into `knowledge_access_daily` (AM-2.3.a, AF-15/AF-16).

`mcp_tool_call` is month-partitioned, so once retention starts dropping old
partitions the question "how often has this entry been read" becomes unanswerable
beyond the window. The retention score in AM-3.1 reads back months: computed from
raw events alone it would start lying the moment the first partition disappeared,
and would pronounce an entry dead that had been read all year.

This is not the denormalisation this project already rejected. `agent_session.
edited_files` was removed because it mirrored a source that stays alive, so
deriving on demand was strictly better. Here the source is destroyed on a
schedule. Hence the rule from roadmap §0.1.1: **store only what cannot be
recomputed**. The entry's type, its bindings, its `linked_count` all live in the
graph and are read from there.

## Why the grain is a DAY, and why that is still §0.1.1

The first version of this module kept one lifetime counter per entry and advanced a
cursor over `mcp_tool_call.id`. A lifetime counter satisfies §0.1.1 on its face, but
it **cannot be partially frozen**: it has no way to say "this part of me is still
recomputable from raw, that part is not". That is precisely why it needed a cursor,
and the cursor is what the audit found broken (AF-16): eligibility was decided on
`started_at` — stamped when a tool STARTS — while the cursor moved on `id`, assigned
when the row is INSERTED, which happens after the tool ENDS plus up to two seconds of
dispatcher batching. A row whose `started_at` was still inside the settle window
while a higher id had left it was stepped over permanently.

A day is the smallest grain at which the live/frozen boundary is expressible, so the
cursor disappears: a day still covered by raw events is recomputed from them, a day
whose raw events are gone keeps whatever it was last given. Re-running is then a
no-op by construction — the same reasoning `search_quality_daily` already runs on.

## How a day is known to need recomputing

Not by guessing how late an event can be (the sibling aggregate reads today and
yesterday unconditionally, which is a guess), but by comparing a **fingerprint** of
the day's raw rows against the one recorded when the day was last reconciled.

The fingerprint is `(row count, sum of ids)` per source:

* the count alone misses "one row deleted, another inserted";
* `max(id)` alone misses a LATE COMMIT of a lower id — the exact race the settle
  window existed for, since a transaction that took its `nextval` early may commit
  after one that took it later;
* count with `max(id)` still misses both together (delete `X < M`, late-commit
  `Y < M`, `Y != X`), which is why the sum is used instead. It costs the same and
  only a sum-preserving multi-row swap defeats it.

The fingerprint is blind to an in-place UPDATE of the delivery columns. Migration
010 was exactly such a rewrite, so the rule is written down where the next one will
be authored: **a migration that rewrites `delivered_knowledge` or a hook payload in
place must clear `knowledge_access_day`.**

## And why "did raw change" is not the whole question

The fingerprint keeps the aggregate CURRENT. It cannot keep it CORRECT, because it is
computed from raw rows and is therefore blind to the aggregate drifting away from
them: a bad migration, a hand-edit on a stand, a future writer's bug. Measured
(AF-116): one `UPDATE knowledge_access_daily SET hook_count = hook_count + 7`, then a
full sweep — `disagree` still 1, and nothing would ever have healed it.

So each pass also re-verifies a rotating slice of days whose fingerprints agree,
longest-unaudited first (:func:`verify_slice_for`). The slice is sized so the whole
horizon is covered once a day at the schedule's cadence, which means a divergence
lives at most that long. Deliberately NOT an operator flag: a signal that waits for a
human is a signal that does not fire.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol

from ai_council_shared.telemetry.render_report import (
    RENDER_TIER_COLUMNS,
    RENDER_TIERS,
)

__all__ = [
    "KNOWLEDGE_VERIFY_SLICE",
    "MAX_DAYS_PER_PASS",
    "RECONCILE_HORIZON_DAYS",
    "RENDER_TIERS",
    "RENDER_TIER_COLUMNS",
    "SEARCH_VERIFY_SLICE",
    "DailyAccess",
    "DayFingerprint",
    "DueDays",
    "EMPTY_DAY",
    "LedgerDay",
    "RenderReport",
    "fold_day",
    "horizon_floor",
    "select_due_days",
    "split_delivered",
    "split_render",
    "verify_slice_for",
]

#: How far back a day may be reconciled. Days older keep the rows they were last
#: given: past that point the aggregate is the only record there is. A bound rather
#: than "all of history" because every pass fingerprints the whole range.
RECONCILE_HORIZON_DAYS = 400

#: How many days one pass will reconcile. The first run on an install with years of
#: history must make monotone progress instead of timing out and redoing the same
#: work forever — each day commits on its own, so a killed pass keeps what it
#: finished.
MAX_DAYS_PER_PASS = 90


def verify_slice_for(period_minutes: int, horizon_days: int = RECONCILE_HORIZON_DAYS) -> int:
    """Days to re-verify per pass so the whole horizon is swept once a day.

    The fingerprint answers "did the RAW events change", which is the right question
    for keeping the aggregate current and the wrong one for keeping it CORRECT: a day
    whose raw rows are untouched is skipped forever, so any direct write to the
    aggregate — a bad migration, a hand-edit on a stand, a future writer's bug —
    survives every pass. Measured (AF-116): `UPDATE knowledge_access_daily SET
    hook_count = hook_count + 7` on one cell, then a full sweep, left `disagree` at 1.

    The fix is not an operator button. A signal that waits for a human is a signal
    that does not fire, so each pass additionally recomputes the days it has looked at
    least recently, and corruption heals on its own within one sweep.

    The number is derived rather than chosen: at this cadence, cover the horizon in a
    day. Deriving it is what keeps it honest when the schedule changes — a constant
    picked once would silently stop covering the horizon the moment somebody halved
    the frequency, and `test_verify_slice_covers_the_horizon` reads both ends.
    """
    passes_per_day = max(1, (24 * 60) // max(1, period_minutes))
    return max(1, -(-horizon_days // passes_per_day))


#: `rollup-knowledge-access` fires every 15 minutes (orchestrator `main.py`).
KNOWLEDGE_VERIFY_SLICE = verify_slice_for(15)

#: `rollup-search-followups` fires hourly.
SEARCH_VERIFY_SLICE = verify_slice_for(60)


#: Sorts before every real timestamp, so "never verified" wins the queue.
_EPOCH = datetime.fromtimestamp(0, tz=UTC)


class DeliveryEvent(Protocol):
    """The columns a reconcile needs from one raw delivery row."""

    id: int
    at: datetime
    delivered: list[str]
    company_id: str | None


# `RENDER_TIERS` and `RENDER_TIER_COLUMNS` are re-exported from this module, where they
# were first declared and where every reader inside this service still finds them. They
# now live in `ai_council_shared.telemetry.render_report`: the column names became the
# proto field names and the panel's property names too, so three services must agree on
# them, and a constant three services agree on is shared code rather than one service's
# private vocabulary. See that module for what the tiers mean and what they cannot say.


@dataclass(frozen=True)
class RenderReport:
    """One client's account of what it did with one delivery.

    ``delivery_id`` is minted by the gateway when it BUILDS the context response and
    echoed back by the hook, which is what lets a retried report be recognised as the
    same report. Empty when the client predates that field — see :func:`fold_day` for
    what happens then, and why it is not simply refused.

    ``tiers`` maps a name from :data:`RENDER_TIERS` to the identifiers the client put
    in it. A tier the payload never carried is ABSENT; a tier it carried empty is
    present and empty. Nothing here reads the difference, but it survives to this point
    rather than being flattened, because the two are different facts about the client
    and a later reader may need them apart.
    """

    delivery_id: str
    tiers: dict[str, list[str]]


class RenderEvent(Protocol):
    """The columns a reconcile needs from one raw render row."""

    id: int
    at: datetime
    report: RenderReport
    company_id: str | None


@dataclass(frozen=True)
class DayFingerprint:
    """What one day of raw events looked like, cheaply.

    Two sources, two independent sequences, so two pairs — sharing one counter
    would let a change in one source hide a change in the other.
    """

    tool_rows: int = 0
    tool_id_sum: int = 0
    hook_rows: int = 0
    hook_id_sum: int = 0


#: A day nobody has ever reconciled, and a day whose raw rows have all gone, are the
#: same shape. Naming it keeps the comparison in `select_due_days` a single
#: expression instead of a special case per branch.
EMPTY_DAY = DayFingerprint()


@dataclass(frozen=True)
class LedgerDay:
    """What the ledger remembers about one day: its raw shape and its last audit.

    The two travel together rather than in parallel dicts because they are read
    together in one decision, and two dicts keyed by the same day are two things that
    can disagree about which days exist.
    """

    fingerprint: DayFingerprint = EMPTY_DAY
    #: When this day was last recomputed from raw and found to agree — `None` for a
    #: day the ledger has only ever fingerprinted, which is every day written before
    #: verification existed. Ordering treats that as "longest ago", so the backlog
    #: drains oldest-first instead of never.
    verified_at: datetime | None = None


@dataclass(frozen=True)
class DueDays:
    """Which days this pass will recompute, and what it is deliberately not doing."""

    due: list[date]
    #: Days recomputed although their fingerprint matched, to catch a divergence in
    #: the AGGREGATE itself. Separate from `due` so the caller can report the two
    #: apart: "5 days changed" and "5 days re-checked" are different facts about an
    #: install, and merging them would hide a fold that had stopped working.
    verify: list[date] = field(default_factory=list)
    #: Ledger days whose raw events are gone. Frozen on purpose — see below. The
    #: DAYS, not a count: the caller stamps them so a reader of the aggregate can see
    #: that part of it is frozen (AF-89). A number could only be logged, and a number
    #: that only reaches a log is a number nobody reads.
    frozen_no_raw: list[date] = field(default_factory=list)
    #: Ledger days older than the horizon. Also frozen, but for a tunable reason.
    frozen_below_horizon: list[date] = field(default_factory=list)
    #: Days that needed work but did not fit in this pass. The next one takes them.
    deferred: int = 0

    @property
    def all_days(self) -> list[date]:
        """Every day this pass recomputes, changed or merely audited."""
        return [*self.due, *self.verify]


def horizon_floor(today: date, horizon_days: int) -> date:
    """Oldest day a pass may touch, as a DATE.

    A moment would be wrong in a way that never announces itself: the boundary day's
    fingerprint would be computed over only the part of the day after the cutoff,
    while the reconcile writes the whole day. The two could then never agree, so the
    boundary day would be recomputed on every pass until the horizon rolled past it.
    """
    return today - timedelta(days=max(1, horizon_days))


def select_due_days(
    *,
    raw: dict[date, DayFingerprint],
    ledger: dict[date, LedgerDay],
    floor: date,
    max_days: int = MAX_DAYS_PER_PASS,
    verify_slice: int = 0,
) -> DueDays:
    """Days whose raw events no longer match what the aggregate was built from.

    **A day absent from `raw` is never touched.** That is the load-bearing rule, and
    it is a decision about an ambiguity that cannot be resolved: a day with no raw
    rows may have lost its partition to retention, or may have had its rows erased
    (GDPR). Nothing distinguishes the two — `min(started_at)` cannot, and neither can
    the partition catalogue, because `ensure_monthly_partitions` recreates the
    previous month on every startup, so a dropped-and-recreated empty partition looks
    exactly like a live one.

    The costs are not symmetric. Freezing a day keeps a count that may be stale;
    recomputing it to zero destroys the only surviving record of what was read, which
    is the entire reason this table exists. So the rule follows the cheap error.

    The consequence, stated rather than discovered later: a PARTIAL erasure shrinks
    the day (its count changes, so it is due), while erasing a day COMPLETELY leaves
    the aggregate holding the old number (AF-89). There is no operator override for
    that and there should not be: the only thing an override could do is zero the day,
    and the day's raw events are exactly what is missing.

    ADR-066 recorded a second reason for this rule — that the partition catalogue
    could not tell retention from erasure, because `ensure_monthly_partitions`
    recreated the previous month on every startup. Retention now keeps a journal and
    that resurrection is fixed (AF-95), but the rule does not change and no
    "archived" branch is added here, because **retention can no longer reach a day
    inside this horizon at all**: its window is floored above `RECONCILE_HORIZON_DAYS`
    by `archive_old_partitions`. So within the horizon, a day missing from raw means
    its rows were ERASED, which is precisely what the ledger now stamps. A branch for
    the other case would be a category that cannot fire.

    `verify_slice` adds the second question — "does the aggregate still AGREE with
    raw" — for days whose fingerprint says nothing changed. See the module docstring.
    """
    due: list[date] = []
    frozen_no_raw: list[date] = []
    frozen_below_horizon: list[date] = []

    for day in sorted(ledger):
        if day < floor:
            frozen_below_horizon.append(day)
        elif day not in raw:
            frozen_no_raw.append(day)

    for day in sorted(raw):
        if day < floor:
            continue
        if raw[day] != ledger.get(day, LedgerDay()).fingerprint:
            due.append(day)

    deferred = max(0, len(due) - max_days)
    taken = due[:max_days]

    # The audit slice: days whose fingerprint AGREES, recomputed anyway, longest
    # unverified first. This is what makes a divergence in the aggregate itself
    # self-healing instead of permanent (AF-116) — the fingerprint is computed from
    # raw rows, so it cannot see the aggregate drift away from them.
    #
    # Only days still present in raw are eligible, which preserves the load-bearing
    # rule above: a day whose raw events are gone has nothing to recompute FROM, and
    # "verifying" it would zero out the only record that survives.
    verify: list[date] = []
    if verify_slice > 0:
        chosen = set(taken)
        candidates = [
            day for day in raw if day >= floor and day not in chosen
        ]
        candidates.sort(
            key=lambda day: (
                # `None` sorts first: never audited is longest ago, not "just now".
                ledger.get(day, LedgerDay()).verified_at is not None,
                ledger.get(day, LedgerDay()).verified_at or _EPOCH,
                day,
            ),
        )
        verify = candidates[:verify_slice]

    return DueDays(
        due=taken,
        verify=verify,
        frozen_no_raw=frozen_no_raw,
        frozen_below_horizon=frozen_below_horizon,
        deferred=deferred,
    )


@dataclass
class DailyAccess:
    """One row of the aggregate: an entry, a tenant, a day."""

    company_id: str | None
    fqn: str
    tool_count: int = 0
    hook_count: int = 0
    last_at: datetime | None = None
    #: How the CLIENT says it rendered this entry's hook deliveries, per tier, keyed by
    #: a name from :data:`RENDER_TIERS`. Absent tiers are absent rather than zero, and
    #: that is the whole point: an install whose hooks predate the render report leaves
    #: this empty, and `hook_count - sum(render.values())` is then the residual — the
    #: deliveries no report ever arrived for. Filling the gap with zeros would make the
    #: residual structurally zero and the metric would report full coverage on an
    #: install where nothing has ever reported anything.
    render: dict[str, int] = field(default_factory=dict)
    #: Of `hook_count`, how much went to a session that produced NO render report on
    #: this day. Those deliveries are not evidence of a lost report — the client never
    #: spoke at all — and the tenant-wide watermark cannot see them: the moment ONE
    #: session reports, every other session's deliveries become "reportable" and land
    #: in the loss bucket. Measured live 2026-09-09 over days at or after the
    #: watermark: 443 of 921 deliveries on 2026-09-08, and 0 of 689 on 2026-09-09 —
    #: the zero being the control that says this is not a constant.
    #:
    #: The unit is (session, DAY), never (session, ever): "has this session ever
    #: reported" is a moving global that would retroactively rewrite finished days,
    #: while the fold RECOMPUTES a day from its own events and must be stable under
    #: re-fold.
    #:
    #: Which way it errs, and for how long: a session whose report is still queued in
    #: its `render-outbox` when this day is folded is counted silent, which over-states
    #: silence and under-states loss — the same direction the watermark already errs
    #: in, and the one that never manufactures evidence that a report went missing.
    #: The error is TRANSIENT rather than permanent, including across midnight: the
    #: report carries `occurred_at_ms` from the RENDER, the day is bucketed by that
    #: (`_utc_day(ClientHookEvent.occurred_at)`), and the day fingerprint counts render
    #: rows as well as delivery rows (`HOOK_DELIVERS_OR_RENDERS`), so a late report
    #: makes ITS OWN day due and this count is recomputed with the session in `spoke`.
    #: It sticks only on a day that can no longer be recomputed — past
    #: `RECONCILE_HORIZON_DAYS`, or with its raw events gone, which the reader already
    #: sees as frozen.
    silent_client_hook_count: int = 0


def fold_day(
    *,
    tool_events: list[Any],
    hook_events: list[Any],
    render_events: list[Any] | tuple[Any, ...] = (),
) -> list[DailyAccess]:
    """Recompute one day's rows from the raw events of every source.

    Keyed by `(company_id, fqn)`, not by `fqn`. The cursor version merged on `fqn`
    alone and pinned whichever tenant arrived first, so an entry read by two
    companies lived as one row under one of them — a tenant-filtered read then showed
    another tenant's reads, and an incremental aggregate could never repair it.

    Deduplicated per event: the identifier list is already deduplicated upstream, and
    one answer handing the same entry over twice is one access.

    ## Renders are counted APART from deliveries, never into them

    `tool_count` and `hook_count` stay exactly what they were: the SERVER's record of
    what it sent. A render report is the CLIENT's account of what it then showed, and
    it lands only in :attr:`DailyAccess.render`. Adding it into `hook_count` would
    destroy the residual the report exists to expose — measured before this existed,
    21 % of deliveries were provably never shown, and a delivery that was built is
    indistinguishable in the old column from one that reached an agent.

    ## What a duplicate report is, and which copy wins

    The hook posts fire-and-forget with `--retry`, so one report can arrive twice.
    `delivery_id` is that report's idempotency key, and the reconcile is the receiver
    that enforces it — per company, because that is the row's own key. The EARLIEST row
    wins, so a re-post cannot rewrite an account already counted; for a genuine retry
    the two bodies are identical and the choice does not arise.

    A report carrying NO `delivery_id` is counted rather than refused, and cannot
    collide with another: an unkeyed row is a decision about an older client, and
    deduplicating on the empty string would merge every such client's whole day into a
    single report.

    ## The blind spot, stated where it is read

    Dedup is per FOLD, and a fold is one UTC day: a retry that straddles midnight is
    counted in both days, because the second day's reconcile cannot see the first
    day's rows. The alternative — joining reports to deliveries by `(session,
    delivery_id)` across days — was rejected because it DROPS a report whose delivery
    it cannot find, and losing a real report is the more expensive error.

    `last_at` moves for a render exactly as it does for a delivery, including
    `not_shown`. It has always meant "the latest moment an event in this fold touched
    this entry" rather than "when a human last read it", and a tier-dependent rule
    would produce a genuine NULL in a NOT NULL column: a cross-midnight report whose
    every entry was `not_shown` creates a row with no other event to date it.
    """
    rows: dict[tuple[str | None, str], DailyAccess] = {}

    def touch(company_id: str | None, fqn: str, at: datetime) -> DailyAccess:
        key = (company_id, fqn)
        row = rows.get(key)
        if row is None:
            row = DailyAccess(company_id=company_id, fqn=fqn)
            rows[key] = row
        row.last_at = at if row.last_at is None else max(row.last_at, at)
        return row

    # Which sessions spoke AT ALL today. Built before the deliveries are counted, so a
    # report arriving later in the same day still rescues an earlier delivery — the
    # fold sees the whole day at once, and order within it is not a fact about the
    # client. A session counts as speaking if it reported ANY render: a client that
    # accounted for one entry demonstrably has a working reporter, so a second
    # delivery it did not account for is a genuine gap and must stay in the residual.
    spoke = {str(getattr(event, "session_id", "") or "") for event in render_events}
    spoke.discard("")

    for source, events in (("tool", tool_events), ("hook", hook_events)):
        for event in events:
            for fqn in dict.fromkeys(event.delivered or []):
                row = touch(event.company_id, fqn, event.at)
                if source == "tool":
                    row.tool_count += 1
                else:
                    row.hook_count += 1
                    # An event with no session id cannot be attributed either way, so
                    # it is NOT counted silent: this bucket may never grow from a
                    # missing field. Measured on the live table 2026-09-09: 0 of 7 997
                    # `knowledge_delivered` rows lack one, so the guard costs nothing
                    # today and keeps the count honest if that ever changes.
                    session = str(getattr(event, "session_id", "") or "")
                    if session and session not in spoke:
                        row.silent_client_hook_count += 1

    # Sorted by id rather than taken in query order: "the earliest row wins" has to be
    # a property of the data, not of however the rows came back.
    counted: set[tuple[str | None, str]] = set()
    for event in sorted(render_events, key=lambda e: e.id):
        report = event.report
        if report.delivery_id:
            key = (event.company_id, report.delivery_id)
            if key in counted:
                continue
            counted.add(key)
        for tier in RENDER_TIERS:
            for fqn in dict.fromkeys(report.tiers.get(tier) or []):
                row = touch(event.company_id, fqn, event.at)
                row.render[tier] = row.render.get(tier, 0) + 1

    return list(rows.values())


def split_delivered(payload: object) -> list[str]:
    """Identifiers out of a hook-delivery payload, already sanitised upstream.

    Tolerant on purpose: this runs unattended on a schedule and must not trip over a
    payload shape that predates the current writer.
    """
    if not isinstance(payload, dict):
        return []
    raw = payload.get("delivered")
    if not isinstance(raw, str):
        return []
    return [part for part in raw.split(",") if part]


def split_render(payload: object) -> RenderReport:
    """A render report out of a hook payload, already sanitised upstream.

    Tolerant for the same reason :func:`split_delivered` is, and one degree more so:
    this payload comes from a CLIENT, so every field of it is something a hook typed.
    A tier whose value is not text is skipped rather than guessed at, and a
    `delivery_id` that is not text reads as absent — which downgrades the report to an
    unkeyed one instead of failing the day's reconcile.

    Only keys named by :data:`RENDER_TIERS` are read. `project_id` travels in the same
    payload and is not an identifier list; a future non-tier field inherits that
    silence rather than being folded into a counter by accident.
    """
    if not isinstance(payload, dict):
        return RenderReport(delivery_id="", tiers={})

    delivery_id = payload.get("delivery_id")
    tiers: dict[str, list[str]] = {}
    for tier in RENDER_TIERS:
        raw = payload.get(tier)
        if not isinstance(raw, str):
            continue
        tiers[tier] = [part for part in raw.split(",") if part]

    return RenderReport(
        delivery_id=delivery_id if isinstance(delivery_id, str) else "",
        tiers=tiers,
    )
