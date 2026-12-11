"""The knowledge-access read: the access listing over ``knowledge_access_daily`` and the coverage
facts that say how far it can be trusted.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from ai_council_shared.telemetry.identifiers import address_rule
from sqlalchemy import (
    DateTime,
    Select,
    SQLColumnExpression,
    and_,
    case,
    cast,
    exists,
    func,
    or_,
    select,
    text,
    true,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from ai_council_telemetry.storage.models import (
    IngestGap,
    KnowledgeAccessDaily,
    KnowledgeAccessDay,
)
from ai_council_telemetry.storage.rollup import (
    RENDER_TIER_COLUMNS,
    RENDER_TIERS,
)


@dataclass(frozen=True)
class KnowledgeAccessRow:
    """One row of the access aggregate, as the read path returns it."""

    fqn: str
    access_count: int
    last_at: datetime
    #: Per-day reads over the recent window, empty unless the caller asked. The
    #: retention score needs them; the panel does not (AF-24).
    days: list[AccessDayRow] = field(default_factory=list)
    #: The two channels apart. `access_count` above is their SUM, which cannot say
    #: which one delivers — and it is also the denominator the tiers below refine, so a
    #: reader without it can only guess what it is dividing by.
    tool_count: int = 0
    hook_count: int = 0
    #: What the CLIENT reported doing with those hook deliveries, keyed by a name from
    #: :data:`RENDER_TIERS`. Every tier is present: the columns are NOT NULL, so the
    #: aggregate really does know a number for each.
    #:
    #: A zero here is therefore NOT "no report arrived": that fact is what is LEFT once
    #: the population that COULD NOT report is taken out — see
    #: :attr:`unreportable_hook_count` for the arithmetic. Empty only on a row this
    #: method built without asking for them, which nothing does.
    render: dict[str, int] = field(default_factory=dict)
    #: Of `hook_count`, how much landed on a day older than the first render report this
    #: tenant ever saw. Three buckets, not two, and only the third is evidence of loss:
    #:
    #:     reported      sum(render.values())
    #:     unreportable  this field — no client could have accounted for it
    #:     unreported    hook_count - unreportable - reported
    #:
    #: Measured 2026-09-09 on the live install: residual 46 365, of which 100 % was this
    #: field's population and had been rendered as lost reports. It errs towards
    #: OVER-stating loss: the watermark is the tenant's first reporting day, so a
    #: client's own silent first days count as reportable.
    unreportable_hook_count: int = 0
    #: Of `hook_count`, how much went to a session that reported NOTHING that day.
    #: Part of `unreportable` above rather than a fourth bucket — carried apart so a
    #: reader can say WHICH kind of unreportable it met: "these predate any report"
    #: and "this client never spoke" are different sentences, and the tenant-wide
    #: watermark can only say the first.
    silent_client_hook_count: int = 0


@dataclass(frozen=True)
class AccessDayRow:
    """One day of reads for an entry, as the read path returns it (AM-3.1 / AF-24)."""

    day: date
    count: int


@dataclass(frozen=True)
class KnowledgeAccessReport:
    """The access listing plus the four facts that say how to read it.

    A record rather than a tuple because two of the five are `date | None` watermarks
    standing next to each other. Positionally they are interchangeable and mean
    opposite things — one says when RECORDING started, the other when REPORTING did —
    so a swap would type-check, pass every test that ignores them with `_`, and print
    a wrong sentence on the panel.
    """

    #: Most-read first, already limited and tenant-scoped.
    rows: list[KnowledgeAccessRow]
    #: Earliest day the aggregate ever reconciled. `None` = it never has, which is a
    #: different claim from "since the epoch" and must not be flattened into one.
    collecting_since: date | None
    #: Earliest day this TENANT saw any render report — the watermark that decides
    #: :attr:`KnowledgeAccessRow.unreportable_hook_count`. `None` means no client has
    #: ever reported here, and that is the load-bearing case: without it a reader
    #: cannot tell a fleet whose reports are all being LOST from a fleet that has no
    #: reporting client yet. Both leave every delivery unreportable and a residual of
    #: zero, so the sickest tenant renders as the healthiest — the same defect
    #: `unreportable_hook_count` removed one layer down, reappearing here.
    #:
    #: It cannot be inferred from :attr:`rows`. A listing where every row has
    #: `unreportable == hook_count` is produced by both states, and the watermark is
    #: company-scoped while the listing may be filtered to one project, so the day it
    #: came from need not be in view at all.
    reports_since: date | None
    #: Days whose raw events are gone, so their numbers can never be recomputed.
    frozen_days: int
    #: Days a recorded ingest gap overlaps, so their numbers are under-reported.
    days_with_lost_events: int
    #: Addresses of another kind than knowledge — a project's conventions, mostly — that the same
    #: filters and window allow, and their reads (lifetime, like `access_count`). `rows` lists only
    #: knowledge, so these are counted over the WHOLE read rather than over the first `limit` rows,
    #: and they do not move with `limit` (KR-50).
    not_knowledge_count: int
    not_knowledge_access_count: int


#: The address grammar's own answer to "is this a knowledge address", applied where the address is
#: stored. One rule with `identifier_kind`, which the reader of this listing (rag-service's rejoin)
#: uses to split what it is handed: built from the same grammar, held equal on Postgres by
#: `tests/integration/test_knowledge_access_rollup.py::TestTheKindIsReadByOneRule`.
_KNOWLEDGE_ADDRESS = address_rule("knowledge")


def _is_knowledge(fqn: SQLColumnExpression[str]) -> ColumnElement[bool]:
    return and_(
        fqn.regexp_match(_KNOWLEDGE_ADDRESS.pattern),
        func.strpos(fqn, _KNOWLEDGE_ADDRESS.separator) == _KNOWLEDGE_ADDRESS.separator_at,
    )


#: How far back the per-day read window reaches when a caller names no window of its own
#: (`window_days`, KR-9). The retention score weighs an access
#: by `1 / days_since`, so at ninety days one read is worth 0.011 against a weight of
#: 0.15 — under two thousandths of the score. Past that the window costs response size
#: and buys nothing. `access_count` stays the LIFETIME total, so a caller comparing it
#: with the window's sum can see for itself that the window is partial.
ACCESS_WINDOW_DAYS = 90


#: Backstop on an unbounded knowledge-access read, and the meaning of ``limit=0``.
#:
#: Defined HERE, where the SQL is, and imported by the handler rather than restated:
#: the two sides disagreeing about what 0 meant is the whole of AF-24. Curation asked
#: for "everything", the server read "fifty", and the 855 entries that fell off the end
#: arrived at the retention score as "no access history" — a claim about the aggregate
#: dressed up as a claim about the entry.
MAX_ACCESS_ROWS = 5000


def _counted_from(floor: date | None, column: SQLColumnExpression[int]) -> SQLColumnExpression[int]:
    """``column`` counted on the days from ``floor`` on — the window a read names (KR-9); on every
    day when it names none."""
    if floor is None:
        return column
    return case((KnowledgeAccessDaily.day >= floor, column), else_=0)


@dataclass(frozen=True)
class _AccessCoverage:
    """How far the access aggregate can be trusted — each figure goes out on
    :class:`KnowledgeAccessReport` under the same name."""

    collecting_since: date | None
    frozen_days: int
    days_with_lost_events: int


async def _access_coverage(session: AsyncSession, company_id: str | None) -> _AccessCoverage:
    """Since when the aggregate reconciles, how many of its days can no longer be repaired (AF-89), and
    how many a recorded ingest gap under-counts (AF-371) — read in the listing's own session. Counts
    over the ledger — at most `RECONCILE_HORIZON_DAYS` rows — not scans of raw, so a panel may ask
    for them on every load."""
    collecting_since = (await session.execute(select(func.min(KnowledgeAccessDay.day)))).scalar_one_or_none()
    frozen = select(func.count()).select_from(KnowledgeAccessDay).where(
        KnowledgeAccessDay.frozen_reason.is_not(None),
    )
    return _AccessCoverage(
        collecting_since=collecting_since,
        frozen_days=int((await session.execute(frozen)).scalar_one() or 0),
        days_with_lost_events=int((await session.execute(_days_a_gap_touches(company_id))).scalar_one() or 0),
    )


def _days_a_gap_touches(company_id: str | None) -> Select[tuple[int]]:
    """How many ledger days a recorded ingest gap overlaps — the SECOND coverage figure, in the same
    read and unit as the first. A ledger day is [00:00, next 00:00); a gap is an interval; the
    question is whether they touch. Days rather than events, because the ledger records no event
    KIND — see `TelemetryRepository.list_knowledge_access`.

    A gap with no tenant counts for everyone: "we do not know whose events these were" cannot be
    answered with "not yours". The direction is deliberate — over-reporting an unrepairable loss
    costs a caveat, under-reporting it hands the reader a clean-looking number."""
    gap_first = func.coalesce(IngestGap.first_at, IngestGap.reported_at)
    gap_last = func.coalesce(IngestGap.last_at, IngestGap.reported_at)
    day_start = func.timezone("UTC", cast(KnowledgeAccessDay.day, DateTime))
    day_end = day_start + text("interval '1 day'")
    gap_scope = or_(IngestGap.company_id == company_id, IngestGap.company_id.is_(None)) if company_id else true()
    return select(func.count()).select_from(KnowledgeAccessDay).where(
        exists(select(IngestGap.id).where(gap_last >= day_start, gap_first < day_end, gap_scope)),
    )


async def _reporting_watermark(session: AsyncSession, company_filters: list[Any]) -> date | None:
    """The first day this TENANT saw any render report at all. Deliveries older than it could not have been
    reported by anyone, so they belong in their own bucket instead of in the residual the reader calls
    "unreported" (see `KnowledgeAccessRow.unreportable_hook_count`).

    Scoped by COMPANY only, deliberately. "When did clients start reporting" is a fact about the tenant's
    fleet, not about one project: a project analysed for the first time yesterday would put its own watermark
    at yesterday and file every genuine gap before that as unreportable — the one direction this must not err
    in. Company scope errs the other way, counting a client rollout's silent first days as reportable, which
    over-states loss."""
    # Any tier at all — `not_shown` included. A client saying it showed nothing IS a report; the bucket being
    # separated here is "no client could have said anything".
    reported = or_(*(getattr(KnowledgeAccessDaily, column) > 0 for column in RENDER_TIER_COLUMNS.values()))
    stmt = select(func.min(KnowledgeAccessDaily.day)).where(*company_filters, reported)
    return (await session.execute(stmt)).scalar_one_or_none()


async def _days_by_fqn(
    session: AsyncSession, filters: list[Any], fqns: list[str], floor: date,
) -> dict[str, list[AccessDayRow]]:
    """The per-day reads of the listed entries from `floor` on — what the retention score needs."""
    total = KnowledgeAccessDaily.tool_count + KnowledgeAccessDaily.hook_count
    stmt = (
        select(KnowledgeAccessDaily.fqn, KnowledgeAccessDaily.day, func.sum(total).label("read_count"))
        .where(*filters, KnowledgeAccessDaily.fqn.in_(fqns), KnowledgeAccessDaily.day >= floor)
        .group_by(KnowledgeAccessDaily.fqn, KnowledgeAccessDaily.day)
        .order_by(KnowledgeAccessDaily.day)
    )
    days: dict[str, list[AccessDayRow]] = {}
    for row in (await session.execute(stmt)).all():
        days.setdefault(row.fqn, []).append(AccessDayRow(day=row.day, count=int(row.read_count)))
    return days


async def _knowledge_first(
    session: AsyncSession, per_address: Select[Any], limit: int,
) -> tuple[list[Any], tuple[int, int]]:
    """The `limit` most delivered KNOWLEDGE addresses of `per_address` (one row per address, with
    `access_count` and `delivered`), and how many addresses of any other kind it holds with their reads.

    KR-50: the limit used to be spent before knowledge was told from the rest, and a project's conventions —
    delivered on every turn — took every place, so the panel listed nothing and its count of the rest answered
    "how many rows did you ask for". Both answers come from ONE pass over the aggregate: the kind is judged
    once per ADDRESS, on the grouped row (17 rows an address on the stand, and the pattern is the expensive
    part), and the rest is counted by a window over every address before the limit cuts. Knowledge sorts
    first, so a project with fewer than `limit` entries still gets a row carrying the count."""
    grouped = per_address.add_columns(_is_knowledge(KnowledgeAccessDaily.fqn).label("is_knowledge")).subquery()
    rest = ~grouped.c.is_knowledge
    stmt = (
        select(
            grouped,
            func.count().filter(rest).over().label("rest_count"),
            func.coalesce(func.sum(grouped.c.access_count).filter(rest).over(), 0).label("rest_reads"),
        )
        .order_by(grouped.c.is_knowledge.desc(), grouped.c.delivered.desc(), grouped.c.fqn)
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    counted = (int(rows[0].rest_count), int(rows[0].rest_reads)) if rows else (0, 0)
    return [row for row in rows if row.is_knowledge], counted


class KnowledgeAccessReadStorage:
    """The knowledge-access listing, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def list_knowledge_access(
        self,
        *,
        company_id: str | None = None,
        project_id: str = "",
        limit: int = 0,
        include_days: bool = False,
        window_days: int | None = None,
    ) -> KnowledgeAccessReport:
        """Most-read entries first, tenant-scoped (AM-2.3.b-2). Rows are knowledge addresses only, chosen
        before ``limit``; addresses of any other kind are counted, not listed (``not_knowledge_*``, KR-50).

        What a window does NOT narrow: ``access_count`` and ``last_at`` stay LIFETIME, and so does
        the reporting watermark (``reports_since``) — the first is what a caller compares with the
        sum of ``days`` to see that a window is partial, the second is a fact about the tenant's
        fleet. An entry delivered only before the window is not a row at all.

        Returns the rows and the earliest day the aggregate has ever reconciled.
        That second value is what lets a caller tell "this entry was never read" from
        "this entry predates the aggregate" — a distinction `retention.py` documents
        and could not previously make, because the only evidence available was whether
        a row existed at all (AF-24).

        ``company_id=None`` means "no filter", exactly as the other read paths treat
        it — and since ADR-065 that value is reachable only through
        ``company_filter()`` on a scope whose ``all_companies`` was set on purpose,
        never by losing the tenant along the way. Rows whose ``company_id`` is NULL
        (written before tenancy stamping, or by a legacy token) are therefore visible
        only on such a pass.

        ``project_id`` filters on the identifier's own prefix; the aggregate is keyed
        by the safe identifier, which begins with the project id.

        ``limit=0`` means every row the filters allow, up to :data:`MAX_ACCESS_ROWS`.
        Normalised here rather than by each caller, so the value cannot mean one thing
        on the wire and another in the SQL — which is what it did (AF-24).

        ``include_days`` adds the per-day read counts the retention score needs. Off by
        default because the panel does not use them and they multiply the response by
        the width of the window.

        ``window_days`` reads the CHANNELS over the last N UTC days only, today included (KR-9:
        the knowledge-review queue weighs what agents were shown lately, not once a year ago).
        ``tool_count``, ``hook_count``, the render tiers and the two parts of ``hook_count`` no
        client could report are summed over the window — one window for every part, or the
        residual ``hook_count`` minus its parts would go negative. The rows are the entries
        delivered in the window, ranked by the window's sum, so ``limit`` cuts the window's
        ranking and not the lifetime one, and ``days`` narrow to the window too. ``None`` is the
        read before the window existed: lifetime channels, ``days`` over
        :data:`ACCESS_WINDOW_DAYS`.

        Two coverage figures come back, and they answer DIFFERENT losses (AF-371):

        * ``frozen_days`` — the raw behind these days is gone, so the numbers can no
          longer be repaired.
        * ``days_with_lost_events`` — a recorded ingest gap overlaps these days, so
          the reconciler counted less than happened and no repair will ever recover
          it, because the events never arrived at all.

        The second is DAYS, not events, and that is not a smaller answer — it is the
        only computable one. `ingest_gap` records how many events were lost and never
        what KIND they were, so "how many knowledge reads went missing" cannot be
        derived from it. Reporting the event count here would put a number next to
        knowledge reads that is not a count of knowledge reads.
        """
        limit = MAX_ACCESS_ROWS if limit <= 0 else min(limit, MAX_ACCESS_ROWS)
        today = datetime.now(UTC).date()
        floor = today - timedelta(days=window_days - 1) if window_days else None
        async with self._session_factory() as session:
            company_filters = []
            if company_id:
                company_filters.append(KnowledgeAccessDaily.company_id == company_id)
            filters = list(company_filters)
            if project_id:
                filters.append(KnowledgeAccessDaily.fqn.startswith(f"{project_id}::"))

            total = (
                KnowledgeAccessDaily.tool_count + KnowledgeAccessDaily.hook_count
            )
            reports_since = await _reporting_watermark(session, company_filters)
            # No report has EVER arrived for this tenant, so nothing it was ever sent
            # could have been accounted for. Not a degraded reading: it is the state
            # every install is in until its first reporting client renders once, and
            # the state the whole residual was being blamed on clients for.
            unreportable = (
                func.sum(
                    _counted_from(floor, case(
                        (
                            KnowledgeAccessDaily.day < reports_since,
                            KnowledgeAccessDaily.hook_count,
                        ),
                        # On or after the watermark only the deliveries whose session
                        # said nothing all day could not have been answered. Before it
                        # EVERY delivery is unreportable, so the silent count is already
                        # inside `hook_count` there and adding it would double-count.
                        else_=KnowledgeAccessDaily.silent_client_hook_count,
                    )),
                )
                if reports_since is not None
                else func.sum(_counted_from(floor, KnowledgeAccessDaily.hook_count))
            ).label("unreportable_hook_count")
            # Carried apart as well, so a reader can name WHICH kind of unreportable it
            # met rather than being told only that something could not answer.
            silent = func.sum(
                _counted_from(floor, KnowledgeAccessDaily.silent_client_hook_count),
            ).label("silent_client_hook_count")
            # Labelled from the TIER name, not the column name, so the row-building
            # comprehension below reads back by the same key the fold writes with.
            # Derived from `RENDER_TIER_COLUMNS` rather than listed: a tier that gained
            # a column and not a projection would read as a permanent zero, which is
            # the one value it may never invent.
            tier_sums = [
                func.sum(_counted_from(floor, getattr(KnowledgeAccessDaily, column))).label(f"tier_{tier}")
                for tier, column in RENDER_TIER_COLUMNS.items()
            ]
            delivered = func.sum(_counted_from(floor, total))
            stmt = (
                select(
                    KnowledgeAccessDaily.fqn,
                    func.sum(total).label("access_count"),
                    func.sum(_counted_from(floor, KnowledgeAccessDaily.tool_count)).label("tool_count"),
                    func.sum(_counted_from(floor, KnowledgeAccessDaily.hook_count)).label("hook_count"),
                    func.max(KnowledgeAccessDaily.last_at).label("last_at"),
                    unreportable,
                    silent,
                    *tier_sums,
                    delivered.label("delivered"),
                )
                .where(*filters)
                .group_by(KnowledgeAccessDaily.fqn)
            )
            if floor is not None:
                stmt = stmt.having(delivered > 0)
            rows, (not_knowledge_count, not_knowledge_access_count) = await _knowledge_first(session, stmt, limit)
            days_floor = floor if floor is not None else today - timedelta(days=ACCESS_WINDOW_DAYS)
            days_by_fqn = (
                await _days_by_fqn(session, filters, [r.fqn for r in rows], days_floor)
                if include_days and rows else {}
            )
            coverage = await _access_coverage(session, company_id)

            entries = [
                KnowledgeAccessRow(
                    fqn=row.fqn,
                    access_count=int(row.access_count),
                    last_at=row.last_at,
                    days=days_by_fqn.get(row.fqn, []),
                    tool_count=int(row.tool_count or 0),
                    hook_count=int(row.hook_count or 0),
                    render={
                        tier: int(getattr(row, f"tier_{tier}", 0) or 0)
                        for tier in RENDER_TIERS
                    },
                    unreportable_hook_count=int(row.unreportable_hook_count or 0),
                    silent_client_hook_count=int(row.silent_client_hook_count or 0),
                )
                for row in rows
            ]
            return KnowledgeAccessReport(
                rows=entries,
                collecting_since=coverage.collecting_since,
                # Carried out whole rather than only folded into the per-row bucket:
                # its ABSENCE is the fact a reader cannot reconstruct downstream.
                reports_since=reports_since,
                frozen_days=coverage.frozen_days,
                days_with_lost_events=coverage.days_with_lost_events,
                not_knowledge_count=not_knowledge_count,
                not_knowledge_access_count=not_knowledge_access_count,
            )
