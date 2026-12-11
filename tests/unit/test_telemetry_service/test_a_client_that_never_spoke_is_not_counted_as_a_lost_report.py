"""A delivery whose client said nothing all day is not evidence that a report was lost.

## The three buckets, and why the third was still wrong

`render_report.py` splits every hook delivery three ways: `reported` (the four tiers),
`unreportable` (older than the first render report this TENANT ever saw), and
`unreported` — documented as "the ONLY one of the three that is evidence of a loss".

The watermark is tenant-wide, so the moment ONE session reports, every OTHER session's
deliveries become reportable and land in that loss bucket. Measured on the live install
2026-09-09, restricted to days at or after the watermark:

    day          deliveries   from sessions that reported nothing that day
    2026-09-08          921                                           443
    2026-09-09          689                                             0

443 of 921 — deliveries the panel calls lost, from clients that never spoke at all.
The 2026-09-09 zero is the control that makes the 443 mean something: the axis is not
a constant, and on a day when every delivering session also reported it says so.

## The unit is (session, DAY), not (session, ever)

"Has this session EVER reported" is a moving global: a session that starts reporting
tomorrow would retroactively turn today's deliveries into losses, and the fold — which
RECOMPUTES a day rather than incrementing it — would only notice on days it happens to
revisit. "Reported nothing on THIS day" is computable from the day's own events, stable
under re-fold, and matches the aggregate's grain.

Which way it errs, and for how long: a session whose report is still queued in its
`render-outbox` when the day is folded is counted silent. That over-states the silent
bucket and under-states loss — the same direction the tenant watermark already errs in,
and the safe one: it never manufactures evidence that a report went missing.

The error is TRANSIENT, and midnight does not make it permanent. The report carries
`occurred_at_ms` from the RENDER, the fold buckets by that timestamp, and the day
fingerprint counts render rows alongside delivery rows — so a report posted hours late
lands in its own day, makes that day due, and this count is recomputed with the session
in `spoke`. It sticks only on a day that can no longer be recomputed at all, which the
reader already sees as frozen.

## What this file does NOT cover

Whether the count reaches a reader. That is the five-hop chain, held by
`tests/unit/test_the_render_report_reaches_the_panel_at_every_hop.py`, which derives
its roster from `DELIVERY_COUNT_FIELDS` — so adding the field there fails every hop
until it is carried. This file is only about the fold's arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ai_council_telemetry.storage.rollup import RenderReport, fold_day

NOW = datetime(2026, 9, 9, 12, 0, tzinfo=UTC)
FQN_A = "p1::knowledge/decision/habcdef0123456789"
FQN_B = "p1::knowledge/note/h9876543210fedcba"

SPEAKS = "session-that-reports"
SILENT = "session-that-never-reports"


@dataclass(frozen=True)
class _Delivery:
    """One raw delivery row, in the shape `fold_day` reads."""

    id: int
    at: datetime
    delivered: list[str]
    session_id: str
    company_id: str | None = "co-1"


@dataclass(frozen=True)
class _Render:
    """One raw render row, in the shape `fold_day` reads."""

    id: int
    at: datetime
    report: RenderReport
    session_id: str
    company_id: str | None = "co-1"


def _delivery(eid: int, session: str, *fqns: str, minutes_ago: int = 10) -> _Delivery:
    return _Delivery(
        id=eid,
        at=NOW - timedelta(minutes=minutes_ago),
        delivered=list(fqns),
        session_id=session,
    )


def _render(eid: int, session: str, **tiers: list[str]) -> _Render:
    return _Render(
        id=eid,
        at=NOW - timedelta(minutes=9),
        report=RenderReport(delivery_id=f"d-{eid}", tiers=dict(tiers)),
        session_id=session,
    )


def _only(rows: list, fqn: str):
    matches = [row for row in rows if row.fqn == fqn]
    assert len(matches) == 1, f"expected exactly one row for {fqn}, got {rows}"
    return matches[0]


class TestASilentClientIsCountedApart:
    def test_a_delivery_from_a_session_that_reported_nothing_is_counted(self) -> None:
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, SILENT, FQN_A)],
            render_events=[],
        )

        row = _only(rows, FQN_A)
        assert row.hook_count == 1, "the delivery itself must still be counted"
        assert row.silent_client_hook_count == 1, (
            "a delivery whose client said nothing all day is filed as a lost report"
        )

    def test_a_delivery_from_a_reporting_session_is_not(self) -> None:
        """The positive control. Without it, a fold that counted EVERY delivery as
        silent would pass the test above and empty the loss bucket entirely."""
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, SPEAKS, FQN_A)],
            render_events=[_render(2, SPEAKS, whole=[FQN_A])],
        )

        row = _only(rows, FQN_A)
        assert row.silent_client_hook_count == 0

    def test_another_session_reporting_does_not_rescue_this_one(self) -> None:
        """The defect this axis exists for, stated as a test.

        The tenant watermark makes every delivery reportable the moment ANY client
        reports. Here one session speaks and one does not, on the same day, for the
        same entry — and the silent one's delivery must still be counted apart.
        """
        rows = fold_day(
            tool_events=[],
            hook_events=[
                _delivery(1, SILENT, FQN_A),
                _delivery(2, SPEAKS, FQN_A),
            ],
            render_events=[_render(3, SPEAKS, whole=[FQN_A])],
        )

        row = _only(rows, FQN_A)
        assert row.hook_count == 2
        assert row.silent_client_hook_count == 1, (
            "one session's report made another session's delivery look accounted for"
        )

    def test_a_session_that_reported_anything_at_all_counts_as_speaking(self) -> None:
        """Speaking is per DAY, not per delivery.

        A client that reported on one entry demonstrably has a working reporter, so a
        second delivery it did not report on is a genuine gap — the bucket this axis
        must NOT swallow. Making the test per-delivery instead would leave the loss
        bucket permanently empty, which is the failure with no symptom.
        """
        rows = fold_day(
            tool_events=[],
            hook_events=[
                _delivery(1, SPEAKS, FQN_A),
                _delivery(2, SPEAKS, FQN_B),
            ],
            render_events=[_render(3, SPEAKS, whole=[FQN_A])],
        )

        assert _only(rows, FQN_A).silent_client_hook_count == 0
        assert _only(rows, FQN_B).silent_client_hook_count == 0, (
            "this client reports; a delivery it did not account for is a real gap and "
            "must stay in the residual rather than be excused as silence"
        )


class TestTheRefinementChangesNothingElse:
    def test_the_tiers_and_the_delivery_counts_are_untouched(self) -> None:
        """`hook_count` is the SERVER's record of what it sent and may not move, and
        the tiers are the client's account. This axis refines how the residual is
        READ; a fold that paid for it by adjusting either would be answering a
        different question."""
        rows = fold_day(
            tool_events=[],
            hook_events=[_delivery(1, SILENT, FQN_A)],
            render_events=[_render(2, SPEAKS, quoted=[FQN_A])],
        )

        row = _only(rows, FQN_A)
        assert row.hook_count == 1
        assert row.tool_count == 0
        assert row.render.get("quoted") == 1
