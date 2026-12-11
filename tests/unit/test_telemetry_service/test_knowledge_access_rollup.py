"""The rules the access aggregate is reconciled by (AM-2.3.a, AF-15 / AF-16).

`mcp_tool_call` is month-partitioned. Once retention starts dropping old partitions,
"how often was this entry read" becomes unanswerable for anything older than the
window — and the retention score in AM-3.1 reads back months. A score computed from
raw events alone would begin lying at the exact moment the first partition disappeared,
and would call an entry dead that had been read all year.

This is NOT the denormalisation the project already rejected. `agent_session.
edited_files` was removed because it mirrored a source that stays alive, so deriving it
on demand was strictly better. Here the source is destroyed on a schedule.

## What is pinned here, and what is not

Only the pure rules: which days a pass owes work to, and what one day of raw events
folds into. The behaviour that used to be claimed here and could not be — that a re-run
changes nothing, that a straggler is not lost — now lives in
`tests/integration/test_knowledge_access_rollup.py`, where it runs the SQL and can
actually fail. The two tests it replaced were the ones the audit named: one re-filtered
its own batch by the watermark inside the test body, the other asserted
`SETTLE_SECONDS >= 30`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from ai_council_telemetry.storage.rollup import (
    EMPTY_DAY,
    KNOWLEDGE_VERIFY_SLICE,
    SEARCH_VERIFY_SLICE,
    DayFingerprint,
    LedgerDay,
    fold_day,
    horizon_floor,
    select_due_days,
    split_delivered,
    verify_slice_for,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class _Event:
    """One raw delivery row, in the shape `fold_day` reads."""

    id: int
    at: datetime
    delivered: list[str]
    company_id: str | None = "co-1"


NOW = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)
DAY = NOW.date()
FQN_A = "p1::knowledge/decision/habcdef0123456789"
FQN_B = "p1::knowledge/note/h9876543210fedcba"


def _event(eid: int, *fqns: str, minutes_ago: int = 10, company: str | None = "co-1"):
    return _Event(
        id=eid,
        at=NOW - timedelta(minutes=minutes_ago),
        delivered=list(fqns),
        company_id=company,
    )


def _print(*, tool_rows=0, tool_id_sum=0, hook_rows=0, hook_id_sum=0) -> DayFingerprint:
    return DayFingerprint(
        tool_rows=tool_rows,
        tool_id_sum=tool_id_sum,
        hook_rows=hook_rows,
        hook_id_sum=hook_id_sum,
    )


def _led(*, verified_at: datetime | None = None, **fingerprint: int) -> LedgerDay:
    """A ledger entry: the same fingerprint fields, plus when it was last audited."""
    return LedgerDay(fingerprint=_print(**fingerprint), verified_at=verified_at)


class TestSelectDueDays:
    """Which days a pass owes work to.

    The whole point of the shape: a day is due because its raw events demonstrably
    changed, not because someone guessed how late an event can arrive.
    """

    def test_a_day_raw_has_and_the_ledger_does_not_is_due(self) -> None:
        """First run, and the backfill of any history the aggregate never saw."""
        plan = select_due_days(
            raw={DAY: _print(tool_rows=3, tool_id_sum=6)},
            ledger={},
            floor=DAY - timedelta(days=30),
        )
        assert plan.due == [DAY]

    def test_an_unchanged_day_is_not_due(self) -> None:
        """Convergence. Without it every pass would rewrite the whole horizon."""
        fingerprint = _print(tool_rows=3, tool_id_sum=6)
        plan = select_due_days(
            raw={DAY: fingerprint},
            ledger={DAY: LedgerDay(fingerprint=fingerprint)},
            floor=DAY - timedelta(days=30),
        )
        assert plan.due == []

    def test_a_changed_row_count_makes_the_day_due(self) -> None:
        plan = select_due_days(
            raw={DAY: _print(tool_rows=4, tool_id_sum=10)},
            ledger={DAY: _led(tool_rows=3, tool_id_sum=6)},
            floor=DAY - timedelta(days=30),
        )
        assert plan.due == [DAY]

    def test_the_same_count_with_a_different_id_sum_makes_the_day_due(self) -> None:
        """The case a count alone cannot see, and the reason the sum is there.

        A row deleted and another inserted leaves the count untouched. So does a LATE
        COMMIT of a lower id paired with a delete — which is why `max(id)` is not
        enough either: both of those can leave the maximum where it was.
        """
        plan = select_due_days(
            raw={DAY: _print(tool_rows=3, tool_id_sum=9)},
            ledger={DAY: _led(tool_rows=3, tool_id_sum=6)},
            floor=DAY - timedelta(days=30),
        )
        assert plan.due == [DAY], (
            "an id-preserving row count hid a changed day — the fingerprint is back "
            "to being a count, and AF-16's late commit slips through it"
        )

    def test_a_change_in_one_source_alone_makes_the_day_due(self) -> None:
        """Two sequences, two pairs: one source must not be able to mask the other."""
        plan = select_due_days(
            raw={DAY: _print(tool_rows=3, tool_id_sum=6, hook_rows=1, hook_id_sum=4)},
            ledger={DAY: _led(tool_rows=3, tool_id_sum=6)},
            floor=DAY - timedelta(days=30),
        )
        assert plan.due == [DAY]

    def test_a_day_missing_from_raw_is_never_due(self) -> None:
        """The rule the whole table depends on.

        A day with no raw rows may have lost its partition to retention or had its
        rows erased; nothing tells the two apart. Recomputing it would destroy the only
        surviving record of what was read, which is the reason this aggregate exists,
        so the ambiguity is resolved towards keeping the number.
        """
        plan = select_due_days(
            raw={},
            ledger={DAY: _led(tool_rows=3, tool_id_sum=6)},
            floor=DAY - timedelta(days=30),
        )
        assert plan.due == []
        assert plan.frozen_no_raw == [DAY], (
            "a frozen day must be NAMED, not just skipped — the sweep stamps these on "
            "the ledger so a reader of the aggregate can see the frozen part (AF-89)"
        )

    def test_a_day_below_the_horizon_is_not_due_even_when_raw_disagrees(self) -> None:
        old = DAY - timedelta(days=40)
        plan = select_due_days(
            raw={old: _print(tool_rows=9, tool_id_sum=99)},
            ledger={old: _led(tool_rows=3, tool_id_sum=6)},
            floor=DAY - timedelta(days=30),
        )
        assert plan.due == []
        assert plan.frozen_below_horizon == [old]

    def test_the_boundary_day_itself_is_in_scope(self) -> None:
        """`floor` is inclusive; the control for the test above."""
        floor = DAY - timedelta(days=30)
        plan = select_due_days(
            raw={floor: _print(tool_rows=1, tool_id_sum=1)}, ledger={}, floor=floor,
        )
        assert plan.due == [floor]

    def test_a_pass_is_bounded_and_says_what_it_left(self) -> None:
        """A first run on years of history must make progress, not time out whole."""
        raw = {
            DAY - timedelta(days=n): _print(tool_rows=1, tool_id_sum=n + 1)
            for n in range(10)
        }
        plan = select_due_days(
            raw=raw, ledger={}, floor=DAY - timedelta(days=30), max_days=4,
        )
        assert len(plan.due) == 4
        assert plan.deferred == 6
        assert plan.due == sorted(plan.due), "oldest first, so the backlog drains"

    def test_an_absent_ledger_entry_reads_as_the_empty_day(self) -> None:
        """A day nobody reconciled and a day with nothing in it are one shape.

        Naming it is what keeps the comparison a single expression instead of a
        special case per branch — and the special cases are where the old cursor's
        arithmetic went wrong.
        """
        assert DayFingerprint() == EMPTY_DAY
        plan = select_due_days(
            raw={DAY: EMPTY_DAY}, ledger={}, floor=DAY - timedelta(days=30),
        )
        assert plan.due == [], "a day with no delivering rows owes no work"


class TestHorizonFloor:
    def test_the_floor_is_a_date_not_a_moment(self) -> None:
        """A moment would corrupt the boundary day in a way nothing announces.

        Its fingerprint would cover only the part of the day after the cutoff while
        the reconcile writes the whole day, so the two could never agree and the day
        would be recomputed on every pass until the horizon rolled past it.
        """
        floor = horizon_floor(DAY, 30)
        assert isinstance(floor, date)
        assert not isinstance(floor, datetime)
        assert floor == DAY - timedelta(days=30)

    def test_a_zero_horizon_still_leaves_a_day(self) -> None:
        assert horizon_floor(DAY, 0) == DAY - timedelta(days=1)


class TestFoldDay:
    def test_it_counts_one_access_per_entry_per_event(self) -> None:
        rows = fold_day(
            tool_events=[_event(1, FQN_A, FQN_B), _event(2, FQN_A)], hook_events=[],
        )
        assert {r.fqn: r.tool_count for r in rows} == {FQN_A: 2, FQN_B: 1}

    def test_a_duplicate_within_one_event_counts_once(self) -> None:
        """One answer handing the same entry over twice is one access."""
        rows = fold_day(tool_events=[_event(1, FQN_A, FQN_A)], hook_events=[])
        assert rows[0].tool_count == 1

    def test_last_at_is_the_latest_access_for_that_entry(self) -> None:
        rows = fold_day(
            tool_events=[
                _event(1, FQN_A, minutes_ago=60),
                _event(2, FQN_B, minutes_ago=5),
                _event(3, FQN_A, minutes_ago=30),
            ],
            hook_events=[],
        )
        by_fqn = {r.fqn: r for r in rows}
        assert by_fqn[FQN_A].last_at == NOW - timedelta(minutes=30)

    def test_the_two_sources_are_counted_separately(self) -> None:
        """The cursor version added them before writing, so "which channel delivers
        knowledge" had no answer in the data at all."""
        rows = fold_day(
            tool_events=[_event(1, FQN_A), _event(2, FQN_A)],
            hook_events=[_event(7, FQN_A)],
        )
        assert len(rows) == 1
        assert (rows[0].tool_count, rows[0].hook_count) == (2, 1)

    def test_two_companies_reading_one_entry_get_a_row_each(self) -> None:
        """The tenancy defect the cursor could never repair.

        `merge_into_existing` keyed on `fqn` alone and pinned whichever company was
        seen first, so a tenant-filtered read showed another tenant's reads under its
        own name — and an incremental counter had no way back.
        """
        rows = fold_day(
            tool_events=[_event(1, FQN_A, company="co-1"), _event(2, FQN_A, company="co-2")],
            hook_events=[],
        )
        assert {(r.company_id, r.tool_count) for r in rows} == {("co-1", 1), ("co-2", 1)}

    def test_an_untenanted_row_is_its_own_key(self) -> None:
        """NULL is a tenant value here, not a wildcard: rows written before tenancy
        stamping are admin-only, exactly as on every other read path."""
        rows = fold_day(
            tool_events=[_event(1, FQN_A, company=None), _event(2, FQN_A, company="co-1")],
            hook_events=[],
        )
        assert {r.company_id for r in rows} == {None, "co-1"}

    def test_a_day_whose_events_delivered_nothing_folds_to_nothing(self) -> None:
        """And the ledger row written beside it is what stops the day being immortal —
        see the integration suite, which can observe that."""
        assert fold_day(tool_events=[_event(1)], hook_events=[]) == []


class TestSplitDelivered:
    def test_a_hook_payload_yields_its_identifiers(self) -> None:
        assert split_delivered({"delivered": f"{FQN_A},{FQN_B}"}) == [FQN_A, FQN_B]

    def test_a_malformed_hook_payload_yields_nothing(self) -> None:
        """The rollup runs unattended on a schedule; it must not trip over junk."""
        for payload in (None, "text", 42, {}, {"delivered": None}, {"delivered": 7}):
            assert split_delivered(payload) == []


class TestConverterNeverWritesJsonNull:
    """SQLAlchemy's JSONB maps Python None to JSON `null`, not SQL NULL.

    That produced a fourth state meaning nothing — not "never measured" (SQL NULL,
    rows predating the column) and not "measured, nothing to record". It also broke
    SQL over the column: `jsonb_array_elements_text` on a JSON null errors with
    "cannot extract elements from a scalar", which is how it was found — the access
    aggregate's own reconciliation query refused to run.
    """

    def test_an_event_with_nothing_to_record_yields_empty_containers(self) -> None:
        from typing import cast

        from ai_council_proto.ai_council.telemetry.v1 import McpToolCallEvent
        from ai_council_telemetry.grpc_handlers.converters import mcp_tool_call_to_row

        class _Empty:
            def __getattr__(self, name: str) -> object:
                # Every proto field absent/zero-valued, the shape betterproto gives
                # for an event that measured nothing.
                return None

        # Structurally the shape betterproto gives for an all-absent event; the
        # annotation is nominal, so cast once rather than build a real proto.
        row = mcp_tool_call_to_row(cast("McpToolCallEvent", _Empty()))

        assert row["result_fingerprint"] == {}, "None here becomes JSON null in JSONB"
        assert row["delivered_knowledge"] == []
        assert row["result_fingerprint"] is not None
        assert row["delivered_knowledge"] is not None


class TestVerificationSlice:
    """Why the fingerprint is not the whole question (AF-116).

    It is computed from RAW rows, so it can only answer "did the input change". A
    direct write to the aggregate — a bad migration, a hand-edit on a stand, a future
    writer's bug — leaves the input untouched and is therefore invisible to it
    forever. Measured on the live stand: one `UPDATE knowledge_access_daily SET
    hook_count = hook_count + 7`, a triggered sweep that completed, `disagree` still 1.
    """

    def test_a_day_whose_fingerprint_agrees_is_still_audited(self) -> None:
        fingerprint = _print(tool_rows=3, tool_id_sum=6)
        plan = select_due_days(
            raw={DAY: fingerprint},
            ledger={DAY: LedgerDay(fingerprint=fingerprint)},
            floor=DAY - timedelta(days=30),
            verify_slice=1,
        )
        assert plan.due == [], "nothing changed in raw"
        assert plan.verify == [DAY], "…and yet it must be recomputed, or it never heals"
        assert plan.all_days == [DAY]

    def test_without_a_slice_nothing_is_audited(self) -> None:
        """The control: this is opt-in, so a caller that wants only currency gets it."""
        fingerprint = _print(tool_rows=3, tool_id_sum=6)
        plan = select_due_days(
            raw={DAY: fingerprint},
            ledger={DAY: LedgerDay(fingerprint=fingerprint)},
            floor=DAY - timedelta(days=30),
        )
        assert plan.verify == []

    def test_the_least_recently_audited_days_go_first(self) -> None:
        """Rotation, not a random sample: every day's turn must actually come."""
        fingerprint = _print(tool_rows=1, tool_id_sum=1)
        days = [DAY - timedelta(days=n) for n in range(4)]
        audited = {
            days[0]: datetime(2026, 8, 19, tzinfo=UTC),
            days[1]: datetime(2026, 8, 17, tzinfo=UTC),
            days[2]: datetime(2026, 8, 18, tzinfo=UTC),
            # days[3] has never been audited at all.
        }
        plan = select_due_days(
            raw=dict.fromkeys(days, fingerprint),
            ledger={
                day: LedgerDay(fingerprint=fingerprint, verified_at=audited.get(day))
                for day in days
            },
            floor=DAY - timedelta(days=30),
            verify_slice=2,
        )
        assert plan.verify == [days[3], days[1]], (
            "never-audited must come first — treating NULL as 'just now' would leave "
            "every pre-existing day permanently at the back of the queue"
        )

    def test_a_day_with_no_raw_is_never_audited(self) -> None:
        """The load-bearing rule survives: there is nothing to recompute it FROM.

        Auditing such a day could only zero it, destroying the one record that
        outlived its raw events — which is the entire reason the aggregate exists.
        """
        plan = select_due_days(
            raw={},
            ledger={DAY: _led(tool_rows=3, tool_id_sum=6)},
            floor=DAY - timedelta(days=30),
            verify_slice=5,
        )
        assert plan.verify == []
        assert plan.frozen_no_raw == [DAY]

    def test_a_due_day_is_not_audited_twice(self) -> None:
        plan = select_due_days(
            raw={DAY: _print(tool_rows=9, tool_id_sum=9)},
            ledger={DAY: _led(tool_rows=3, tool_id_sum=6)},
            floor=DAY - timedelta(days=30),
            verify_slice=5,
        )
        assert plan.due == [DAY]
        assert plan.verify == []
        assert plan.all_days == [DAY]


class TestVerifySliceSize:
    def test_the_slice_covers_the_horizon_within_a_day(self) -> None:
        """The size is derived from the cadence, not chosen once and left to rot.

        A constant picked by hand would silently stop covering the horizon the moment
        somebody halved the schedule frequency, and nothing would say so.
        """
        for period_minutes in (5, 15, 60, 6 * 60):
            passes_per_day = (24 * 60) // period_minutes
            slice_size = verify_slice_for(period_minutes, horizon_days=400)
            assert slice_size * passes_per_day >= 400, period_minutes

    def test_a_daily_schedule_still_gets_a_workable_slice(self) -> None:
        """A cadence too slow to cover the horizon must not round down to zero."""
        assert verify_slice_for(24 * 60, horizon_days=400) == 400
        assert verify_slice_for(0, horizon_days=400) >= 1


class TestTheSliceMatchesTheSchedule:
    """The two ends of one decision, read from both sides.

    `KNOWLEDGE_VERIFY_SLICE` only means "the horizon is audited once a day" while the
    schedule fires as often as it does now. Halving the cadence in `orchestrator/
    main.py` would silently double how long a corrupted day survives, and nothing
    would say so — the same class as AF-96, where two safe-looking literals in
    different files agreed by coincidence.
    """

    @staticmethod
    def _cron_period_minutes(ensure_fn_name: str) -> int:
        """Minutes between fires of the schedule registered by that function.

        Read out of the orchestrator's own source with `ast` rather than by importing
        it (registering a schedule needs a live Temporal client) — but structurally,
        so a reformat or a renamed variable cannot make the gate silently stop finding
        anything: an unparsable schedule fails here instead of passing.
        """
        import ast  # noqa: PLC0415

        main_py = (
            REPO_ROOT
            / "services/orchestrator/src/orchestrator_service/main.py"
        )
        tree = ast.parse(main_py.read_text(encoding="utf-8"))
        fn = next(
            (
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef)
                and node.name == ensure_fn_name
            ),
            None,
        )
        assert fn is not None, f"{ensure_fn_name} is gone — this gate reads nothing"

        crons = [
            element.value
            for node in ast.walk(fn)
            if isinstance(node, ast.keyword) and node.arg == "cron_expressions"
            for element in getattr(node.value, "elts", [])
            if isinstance(element, ast.Constant) and isinstance(element.value, str)
        ]
        assert len(crons) == 1, f"{ensure_fn_name}: expected one cron, got {crons}"

        minute = crons[0].split()[0]
        if minute.startswith("*/"):
            return int(minute[2:])
        assert minute.isdigit(), f"unhandled cron shape {crons[0]!r}"
        return 60  # a fixed minute of every hour

    def test_the_knowledge_slice_matches_its_schedule(self) -> None:
        period = self._cron_period_minutes("ensure_rollup_knowledge_access_schedule")
        assert verify_slice_for(period) == KNOWLEDGE_VERIFY_SLICE, (
            f"the schedule fires every {period} min; the slice must be "
            f"{verify_slice_for(period)} for the horizon to be audited daily"
        )

    def test_the_search_slice_matches_its_schedule(self) -> None:
        period = self._cron_period_minutes("ensure_rollup_search_followups_schedule")
        assert verify_slice_for(period) == SEARCH_VERIFY_SLICE, (
            f"the schedule fires every {period} min; the slice must be "
            f"{verify_slice_for(period)}"
        )

