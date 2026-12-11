"""What the hook says it RENDERED, folded beside what the server says it SENT (Lever 4).

`knowledge_access_daily.hook_count` counts deliveries, and a delivery is not a read.
Measured before this existed: of 1 429 delivery/render pairs, 819 were confirmed shown
(57 %), **314 were proven ghosts (21 %)** and 296 could not be established. The event is
emitted when api-gateway BUILDS the context response, so a formatter crash, an empty
render, and a body the renderer demoted to a name all record identically to a whole
body arriving in front of an agent.

So the client now reports back what it did — `knowledge_rendered`, four tiers
partitioning the entries one delivery carried — and this module folds that report into
its own four counters.

## The invariant these tests exist to hold

**`hook_count` never moves for a render.** It is the SERVER's record of what it sent,
and the whole value of the new columns is the residual `hook_count - sum(tiers)`:
deliveries no report ever arrived for. Add a render into `hook_count` and the residual
becomes structurally zero — the metric would then say "every delivery was accounted
for" on an install where no client has ever sent a report, which is the shape
`a-metric-that-cannot-be-computed-says-so-and-never-reports-zero` forbids.

## What is NOT covered here, by construction

Dedup is per FOLD, and a fold is one UTC day. A client that retries its report across
midnight — 23:59:59 and 00:00:01 — is counted in both days, because the second day's
reconcile never sees the first day's rows and cannot. Pinned by
`test_a_duplicate_that_straddles_midnight_is_counted_twice` so that closing it later is
a deliberate act rather than an accident; the alternative (a `(session, delivery_id)`
join across days) was rejected because it drops a report whose delivery it cannot find,
which is the more expensive error.

Client eviction is the second blind spot and is not measurable from here at all: a
client whose transcript drops the text near 10 000 characters renders it and then loses
it, and the hook's report — written at render time — says it was shown. `whole` and
`quoted` are therefore an UPPER BOUND on what an agent actually held.

## Both reverts were run, and both were seen red

* a render also incrementing `hook_count` (the invariant above) — **4 failed, 21
  passed**: the two counter assertions, the two-deliveries case, and the render-only
  row, which stops being distinguishable from a delivery.
* the `delivery_id` dedup deleted — **2 failed, 23 passed**: the retry counts twice and
  the earliest-wins rule has nothing to decide.

Restored: 25 passed. The second control is the narrower of the two on purpose — it
leaves every tier assertion green, so the tests that survive it are the ones measuring
placement rather than counting.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from ai_council_shared.hook_events import HookEvent, identifier_keys_for
from ai_council_telemetry.storage.rollup import (
    RENDER_TIER_COLUMNS,
    RENDER_TIERS,
    RenderReport,
    fold_day,
    split_render,
)

NOW = datetime(2026, 9, 8, 12, 0, tzinfo=UTC)
FQN_A = "p1::knowledge/decision/habcdef0123456789"
FQN_B = "p1::knowledge/note/h9876543210fedcba"
FQN_C = "p1::knowledge/changelog/h0011223344556677"


@dataclass(frozen=True)
class _Delivery:
    """One raw delivery row, in the shape `fold_day` reads."""

    id: int
    at: datetime
    delivered: list[str]
    company_id: str | None = "co-1"


@dataclass(frozen=True)
class _Render:
    """One raw render row, in the shape `fold_day` reads."""

    id: int
    at: datetime
    report: RenderReport
    company_id: str | None = "co-1"


def _report(delivery_id: str = "d-1", /, **tiers: list[str]) -> RenderReport:
    """Positional-only on purpose: the tests below build a report by unpacking
    ``**{tier: [...]}``, and without the ``/`` a tier could bind to `delivery_id`
    — which is both a type error and a test that would silently name no tier."""
    return RenderReport(delivery_id=delivery_id, tiers=dict(tiers))


def _delivery(eid: int, *fqns: str, minutes_ago: int = 10) -> _Delivery:
    return _Delivery(
        id=eid, at=NOW - timedelta(minutes=minutes_ago), delivered=list(fqns),
    )


def _render(eid: int, report: RenderReport, *, minutes_ago: int = 9) -> _Render:
    return _Render(id=eid, at=NOW - timedelta(minutes=minutes_ago), report=report)


def _only(rows: list, fqn: str = FQN_A):
    matches = [row for row in rows if row.fqn == fqn]
    assert len(matches) == 1, f"expected exactly one row for {fqn}, got {rows}"
    return matches[0]


class TestTheReportIsCountedApartFromTheDelivery:
    """The residual is the point, so the two must never be added together."""

    def test_a_render_does_not_move_the_delivery_counters(self) -> None:
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A)],
            render_events=[_render(2, _report(whole=[FQN_A]))],
        )
        row = _only(rows)
        assert row.hook_count == 1, "the server sent it once and that number is its own"
        assert row.tool_count == 0
        assert row.render == {"whole": 1}

    def test_each_tier_lands_in_its_own_counter(self) -> None:
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A, FQN_B, FQN_C)],
            render_events=[
                _render(2, _report(whole=[FQN_A], quoted=[FQN_B], named=[FQN_C])),
            ],
        )
        assert _only(rows, FQN_A).render == {"whole": 1}
        assert _only(rows, FQN_B).render == {"quoted": 1}
        assert _only(rows, FQN_C).render == {"named": 1}

    def test_an_entry_the_render_dropped_is_recorded_as_not_shown(self) -> None:
        """The 21 % this whole lever exists for: delivered, and never seen."""
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A)],
            render_events=[_render(2, _report(not_shown=[FQN_A]))],
        )
        row = _only(rows)
        assert row.hook_count == 1
        assert row.render == {"not_shown": 1}

    def test_a_delivery_with_no_report_leaves_every_tier_empty(self) -> None:
        """The residual's other half, and it must be EMPTY rather than zero-shaped.

        An install whose hooks predate the render report has a residual equal to
        `hook_count`; a reader must be able to see that no report arrived rather than
        read "shown 0 times" as a fact about the entry.
        """
        rows = fold_day(tool_events=[], hook_events=[_delivery(1, FQN_A)])
        assert _only(rows).render == {}


class TestOneReportIsCountedOnce:
    """The hook posts fire-and-forget with `--retry`, so the same body can arrive twice."""

    def test_the_same_delivery_id_twice_counts_once(self) -> None:
        report = _report("d-7", whole=[FQN_A])
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A)],
            render_events=[_render(2, report), _render(3, report)],
        )
        assert _only(rows).render == {"whole": 1}

    def test_two_deliveries_each_get_their_own_report(self) -> None:
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A), _delivery(2, FQN_A)],
            render_events=[
                _render(3, _report("d-1", whole=[FQN_A])),
                _render(4, _report("d-2", whole=[FQN_A])),
            ],
        )
        row = _only(rows)
        assert row.hook_count == 2
        assert row.render == {"whole": 2}

    def test_the_earliest_row_wins_a_duplicate(self) -> None:
        """Conservative on purpose: a re-post cannot rewrite the report already counted.

        The two bodies are identical for a genuine retry, so this only bites a client
        that re-rendered under an id it had already used — and there the FIRST account
        is the one that matches the delivery the server recorded.
        """
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A)],
            render_events=[
                _render(9, _report("d-7", not_shown=[FQN_A])),
                _render(2, _report("d-7", whole=[FQN_A])),
            ],
        )
        assert _only(rows).render == {"whole": 1}

    def test_a_report_with_no_delivery_id_is_counted_and_does_not_collide(self) -> None:
        """An unkeyed row is a decision about an older client, not an oversight.

        `a-retry-without-an-idempotency-key-…` rule 6: a missing key must not collide
        and must not be refused. Two reports from a client that sends no `delivery_id`
        are two reports; deduplicating them on the empty string would silently merge
        every such client's whole day into one.
        """
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A), _delivery(2, FQN_A)],
            render_events=[
                _render(3, _report("", whole=[FQN_A])),
                _render(4, _report("", whole=[FQN_A])),
            ],
        )
        assert _only(rows).render == {"whole": 2}

    def test_two_tenants_reporting_one_delivery_id_are_two_reports(self) -> None:
        rows = fold_day(
            tool_events=[],
            hook_events=[
                _Delivery(1, NOW, [FQN_A], "co-1"),
                _Delivery(2, NOW, [FQN_A], "co-2"),
            ],
            render_events=[
                _Render(3, NOW, _report("d-1", whole=[FQN_A]), "co-1"),
                _Render(4, NOW, _report("d-1", whole=[FQN_A]), "co-2"),
            ],
        )
        assert len(rows) == 2, rows
        assert all(row.render == {"whole": 1} for row in rows), rows

    def test_a_duplicate_that_straddles_midnight_is_counted_twice(self) -> None:
        """A pinned BLIND SPOT, not a behaviour to rely on — see the module docstring.

        One fold is one UTC day, so the second day's reconcile cannot see the first
        day's rows. Written down as a test so that closing it later is deliberate.
        """
        report = _report("d-7", whole=[FQN_A])
        yesterday = fold_day(
            tool_events=[], hook_events=[], render_events=[_render(1, report)],
        )
        today = fold_day(
            tool_events=[], hook_events=[], render_events=[_render(2, report)],
        )
        assert _only(yesterday).render == {"whole": 1}
        assert _only(today).render == {"whole": 1}


class TestARenderCanArriveWithoutItsDelivery:
    def test_a_report_alone_still_makes_a_row(self) -> None:
        """The cross-midnight case: the delivery was counted on the previous day.

        The row it makes has `hook_count == 0` and a tier of 1, so `reported` exceeds
        `hook_count` for that day. The reader shows the disagreement rather than
        clamping it — a clamp would hide exactly the boundary this produces.
        """
        rows = fold_day(tool_events=[], hook_events=[], render_events=[
            _render(1, _report(whole=[FQN_A])),
        ])
        row = _only(rows)
        assert row.hook_count == 0
        assert row.render == {"whole": 1}

    def test_such_a_row_carries_a_time(self) -> None:
        """`last_at` is NOT NULL in the table, and a render-only row must fill it.

        A tier-dependent rule ("only a SHOWN tier moves the clock") produces a real
        NULL: a cross-midnight report whose every entry was `not_shown`. So every raw
        event that touches a row moves `last_at`, which is what the column has always
        meant — the latest moment an event in this fold touched this entry.
        """
        rows = fold_day(tool_events=[], hook_events=[], render_events=[
            _render(1, _report(not_shown=[FQN_A])),
        ])
        assert _only(rows).last_at == NOW - timedelta(minutes=9)

    def test_a_render_advances_last_at_past_its_delivery(self) -> None:
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, FQN_A, minutes_ago=30)],
            render_events=[_render(2, _report(whole=[FQN_A]), minutes_ago=29)],
        )
        assert _only(rows).last_at == NOW - timedelta(minutes=29)

    def test_a_duplicated_entry_within_one_tier_counts_once(self) -> None:
        rows = fold_day(tool_events=[], hook_events=[], render_events=[
            _render(1, _report(whole=[FQN_A, FQN_A])),
        ])
        assert _only(rows).render == {"whole": 1}


class TestSplitRender:
    def test_a_payload_yields_its_delivery_id_and_its_tiers(self) -> None:
        report = split_render(
            {
                "delivery_id": "d-42",
                "whole": FQN_A,
                "quoted": f"{FQN_B},{FQN_C}",
                "named": "",
            },
        )
        assert report.delivery_id == "d-42"
        assert report.tiers["whole"] == [FQN_A]
        assert report.tiers["quoted"] == [FQN_B, FQN_C]
        assert report.tiers.get("named", []) == []

    def test_a_malformed_payload_yields_an_empty_report(self) -> None:
        """This runs unattended on a schedule and may not trip over an old shape."""
        for payload in (None, "", [], {"whole": 7}, {"delivery_id": 3}):
            report = split_render(payload)
            assert report.tiers == {} or all(not v for v in report.tiers.values())

    def test_a_key_that_is_not_a_tier_is_not_a_tier(self) -> None:
        """`project_id` shares the payload and is not an identifier list."""
        report = split_render({"project_id": "p1", "whole": FQN_A})
        assert set(report.tiers) <= set(RENDER_TIERS)


class TestTheTiersAreDerivedFromTheVocabulary:
    """Option 2 of `correctness-must-not-depend-on-a-hand-maintained-registry`.

    The tier names cannot be invented here: they are the identifier keys the gateway
    sanitises and the hook fills. A fifth tier added to the vocabulary must fail HERE,
    at a named column, rather than being folded into nothing and reported as zero.
    """

    def test_the_tiers_are_the_event_s_own_identifier_keys(self) -> None:
        assert identifier_keys_for(HookEvent.KNOWLEDGE_RENDERED.value) == RENDER_TIERS
        assert RENDER_TIERS, "the vocabulary declared no tiers — every fold would be empty"

    def test_every_tier_has_a_column_to_land_in(self) -> None:
        assert set(RENDER_TIER_COLUMNS) == set(RENDER_TIERS)

    def test_every_named_column_exists_on_the_table(self) -> None:
        from ai_council_telemetry.storage.models import (  # noqa: PLC0415
            KnowledgeAccessDaily,
        )

        for tier, column in RENDER_TIER_COLUMNS.items():
            assert hasattr(KnowledgeAccessDaily, column), (
                f"tier {tier!r} maps to {column!r}, which the table does not have — "
                "the fold would count it and the insert would drop it"
            )

    def test_no_two_tiers_share_a_column(self) -> None:
        columns = list(RENDER_TIER_COLUMNS.values())
        assert len(set(columns)) == len(columns), columns


@pytest.mark.parametrize("tier", ["whole", "quoted", "named", "not_shown"])
def test_the_four_tiers_the_hook_writes_are_all_foldable(tier: str) -> None:
    """The positive control: every tier the renderer actually emits reaches a counter.

    Named literally rather than derived, deliberately — this is the row whose answer is
    known before the run, and deriving it from the same constant the implementation
    reads would make it agree with any vocabulary, including an empty one.
    """
    rows = fold_day(tool_events=[], hook_events=[], render_events=[
        _render(1, _report(**{tier: [FQN_A]})),
    ])
    assert _only(rows).render == {tier: 1}
