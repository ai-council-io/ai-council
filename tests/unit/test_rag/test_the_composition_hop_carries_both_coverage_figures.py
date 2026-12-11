"""The hop that had no test at all, found by a mutation nothing caught (AF-371).

`rejoin_access` is a pure function and is thoroughly tested next door. Everything
AROUND it — the hop that CALLS telemetry, unpacks the answer, and hands the result to
the gateway — had zero tests: `grep -rn build_access_report tests/` returned nothing.

That hole was not noticed by reading. It was measured: replacing the forwarded
coverage figure with a literal `0` in `build_access_report` left the entire rag suite
green (1000 passed). A hop that can silently drop a field with nothing saying so is
precisely the defect the field itself exists to make visible, one layer up — a reader
shown `days_with_lost_events = 0` reads "nothing was lost", and cannot distinguish
that from "this number never left the server".

## Why the fake is placed where it is

`build_access_report` reaches two services, and both go through ONE seam:
`ai_council_shared.grpc_client.create_stub`, imported inside the function body. Faking
that seam and nothing else means the composition under test is the real one — the real
unpacking, the real early return, the real forwarding. Faking the report itself, or a
callee of a callee, would test the fake.

The stand-ins here are answers from ANOTHER component, so per the fixture convention
the fields they carry must exist on the real producer. `days_with_lost_events` and
`frozen_days` are declared on `ListKnowledgeAccessResponse` in
`proto/ai_council/telemetry/v1/telemetry.proto`, and the last class in this module
reads them off the generated message rather than trusting this sentence.

## Why the ENTRY is the generated class and the response is not

The response stand-in is a `SimpleNamespace` on purpose: it carries two scalars this
file asserts on by name, and inventing them is what the tests above are for. It also
carries the count of what telemetry did not list (KR-50) as zero, because the hop reads
it on both returns; `test_the_reads_the_panel_does_not_rank_cross_every_hop.py` asserts on it.

The entry is not, and that distinction was paid for. It used to be a `SimpleNamespace`
carrying the three fields `build_access_report` was known to read. On 2026-09-08 the
delivery-tier counts landed on `KnowledgeAccessEntry` (`shown_whole` .. `not_shown`,
fields 7-10) and `delivery_counts` began copying all six across this hop -- deliberately
raising `AttributeError` rather than defaulting a missing field to a confident zero. The
hand-built entry did not carry them, so this file went red on a change that was correct.

That is the fixture convention pointing the other way: an invented stand-in is wrong the
moment the real message grows, and repairing it costs the same edit the producer did.
Constructing the generated dataclass instead means every field the producer emits exists
here with the producer's own default, and field eleven costs this file nothing.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import KnowledgeAccessEntry
from ai_council_shared.telemetry.render_report import DELIVERY_COUNT_FIELDS
from ai_council_shared.tenant_scope import scope_every_company
from rag_service.knowledge_access import AccessReport, build_access_report

PROJECT = "a1000000-0000-4000-8000-000000000001"

#: The day the tenant's first client reported a render, as the telemetry response
#: carries it. A real second count rather than 0, because 0 is what an UNSET Timestamp
#: reads as and the two must not be the same fixture.
REPORTS_SINCE_SECONDS = 1_786_000_000


def _fake_grpc(
    monkeypatch: pytest.MonkeyPatch,
    access: object,
    *,
    listed: str = '{"entries": []}',
) -> list[str]:
    """Fake the one true external boundary: the gRPC stub factory.

    Both calls in `build_access_report` are created through `create_stub`, so the stub
    class name is enough to decide which side is being asked for. The returned list
    records which stubs were actually opened, so a test can assert on the calls that
    were NOT made as well as the ones that were.
    """
    import ai_council_shared.grpc_client as grpc_client  # noqa: PLC0415

    opened: list[str] = []

    class _Telemetry:
        async def list_knowledge_access(self, _req: object) -> object:
            return access

    class _Graph:
        async def list_knowledge_titles(self, _req: object) -> object:
            return SimpleNamespace(json_payload=listed)

    def _create_stub(cls: Any, _host: str, **_kw: Any) -> tuple[object, object]:  # noqa: ANN401
        name = str(getattr(cls, "__name__", ""))
        opened.append(name)
        return (_Telemetry() if "Telemetry" in name else _Graph()), object()

    async def _close(_channel: object) -> None:
        return None

    monkeypatch.setattr(grpc_client, "create_stub", _create_stub)
    monkeypatch.setattr(grpc_client, "close_channel_safely", _close)
    return opened


async def _run() -> AccessReport:
    return await build_access_report(
        telemetry_host="telemetry:50051",
        graph_host="graph:50051",
        project_id=PROJECT,
        scope=scope_every_company(),
        limit=10,
    )


class TestBothCoverageFiguresCrossTheCompositionHop:
    """Two figures, two return statements, and each one can lose them separately."""

    async def test_the_rejoined_path_forwards_both(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The normal path: something was read, so titles are looked up.

        The two figures are deliberately DIFFERENT numbers. Equal ones would let a
        version that forwards `frozen_days` twice pass — the same mutation that
        motivated this file, wearing a different hat.
        """
        digest_fqn = f"{PROJECT}::knowledge/note/hdeadbeef"
        _fake_grpc(
            monkeypatch,
            SimpleNamespace(
                entries=[
                    KnowledgeAccessEntry(
                        fqn=digest_fqn,
                        access_count=3,
                        last_at=Timestamp(seconds=1_787_000_000, nanos=0),
                    ),
                ],
                frozen_days=4,
                days_with_lost_events=3,
                reports_since=Timestamp(seconds=REPORTS_SINCE_SECONDS, nanos=0),
                not_knowledge_count=0,
                not_knowledge_access_count=0,
            ),
        )
        report = await _run()
        matched, vanished = report.matched, report.vanished

        assert (report.frozen_days, report.days_with_lost_events) == (4, 3)
        # The row matches no candidate (the graph answered empty), which is a real
        # fact rather than an error — asserted so that a future change which starts
        # dropping unresolved rows cannot pass this file quietly.
        assert [row.fqn for row in vanished] == [digest_fqn]
        assert matched == []

    async def test_the_early_return_forwards_both_too(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Nothing was read, so the graph is never called — and coverage still travels.

        This branch builds its own tuple and returns before the rejoin, so it is a
        SECOND place the figures can stop existing, invisible to any test that only
        drives the populated path. It is also the case where the reader needs them
        most: an empty panel under a known gap must be able to say WHY it is empty
        instead of presenting the emptiness as a fact about the project.
        """
        _fake_grpc(
            monkeypatch,
            SimpleNamespace(
                entries=[],
                frozen_days=2,
                days_with_lost_events=5,
                reports_since=Timestamp(seconds=REPORTS_SINCE_SECONDS, nanos=0),
                not_knowledge_count=0,
                not_knowledge_access_count=0,
            ),
        )
        report = await _run()

        assert (report.matched, report.vanished, report.not_knowledge) == ([], [], [])
        assert (report.frozen_days, report.days_with_lost_events) == (2, 5)

    async def test_the_graph_is_not_called_when_nothing_was_read(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The early return is an optimisation, and this makes it observable.

        Without this, a change that removed the early return would still satisfy both
        tests above — and would cost a full entry listing on every empty dashboard.
        """
        opened = _fake_grpc(
            monkeypatch,
            SimpleNamespace(
                entries=[],
                frozen_days=0,
                days_with_lost_events=0,
                reports_since=Timestamp(seconds=0, nanos=0),
                not_knowledge_count=0,
                not_knowledge_access_count=0,
            ),
        )

        await _run()

        assert opened == ["TelemetryServiceStub"]


class TestTheWatermarkCrossesAsAWatermarkAndNotAsTheEpoch:
    """The third coverage fact, and the only one whose ABSENCE is the message.

    An unset proto Timestamp is a message whose `seconds` is 0, not a missing
    attribute — so "no client has ever reported" and "reporting began at the epoch"
    are the same bytes on the wire. This hop is where they are told apart, once, and
    a hop that forwards the zero verbatim names 1970 as the day reporting began.
    1970 is before every delivery, so every reader downstream concludes the deliveries
    predate a first report that does not exist, and an installation whose reporting
    channel has NEVER worked renders as one that is merely old.
    """

    async def test_a_day_arrives_as_a_day(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _fake_grpc(
            monkeypatch,
            SimpleNamespace(
                entries=[],
                frozen_days=0,
                days_with_lost_events=0,
                reports_since=Timestamp(seconds=REPORTS_SINCE_SECONDS, nanos=0),
                not_knowledge_count=0,
                not_knowledge_access_count=0,
            ),
        )
        report = await _run()

        assert report.reports_since == datetime.fromtimestamp(
            REPORTS_SINCE_SECONDS, tz=UTC,
        )

    async def test_an_unset_stamp_arrives_as_absence_not_as_1970(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The state of every installation until its first reporting client renders
        once — and this project's own state on 2026-09-09, with 46 365 deliveries
        recorded and 46 render reports queued that never left the machine."""
        _fake_grpc(
            monkeypatch,
            SimpleNamespace(
                entries=[],
                frozen_days=0,
                days_with_lost_events=0,
                reports_since=Timestamp(seconds=0, nanos=0),
                not_knowledge_count=0,
                not_knowledge_access_count=0,
            ),
        )
        report = await _run()

        assert report.reports_since is None, (
            "the composition hop read an unset watermark as the epoch, so every "
            "delivery below it reads as predating a report that never happened"
        )


class TestTheStandInMatchesTheRealProducer:
    """The fixtures above invent an answer; this reads the real message's fields.

    A stand-in whose fields the producer does not emit tests the author's belief. Both
    figures come off `ListKnowledgeAccessResponse`, so that is what is asked.
    """

    def test_the_response_declares_both_coverage_fields(self) -> None:
        from ai_council_proto.ai_council.telemetry.v1 import (  # noqa: PLC0415
            ListKnowledgeAccessResponse,
        )

        fields = set(ListKnowledgeAccessResponse.__dataclass_fields__)
        assert {"frozen_days", "days_with_lost_events", "reports_since"} <= fields

    def test_the_entry_carries_every_count_this_hop_copies(self) -> None:
        """Both sides of the seam, so neither can be edited alone.

        `delivery_counts` raises rather than defaulting, which makes a field it names and
        the message lacks a crash at runtime instead of a confident zero -- good, and it
        means the two lists have to be one decision. Restating the field names here would
        be a third list and would drift from both; they are read from the helper that does
        the copying and checked against the message it copies from.

        This fails in BOTH directions, which is the point. A count added to
        `DELIVERY_COUNT_FIELDS` and not to the proto fails here rather than in production;
        a proto field renamed out from under the helper fails here rather than on the hop.

        WHAT TURNS IT RED, run 2026-09-08: add a fifth tier to `RENDER_TIER_COLUMNS` and
        the matching field to `DeliveryCounts` in `render_report.py`, leaving
        `KnowledgeAccessEntry` alone -- a tier reaching the shared vocabulary and not the
        wire, which is the realistic shape. It failed naming the field
        (`delivery_counts copies ['shown_digested'] ...`).

        Adding the name to `DELIVERY_COUNT_FIELDS` ALONE does not reach this assertion:
        the module's own import-time `_assert_class_matches_registry` raises first. That
        guard holds the registry against its dataclass; this one holds the pair of them
        against the message they are copied into, which is a hop further out.
        """
        fields = set(KnowledgeAccessEntry.__dataclass_fields__)
        missing = [name for name in DELIVERY_COUNT_FIELDS if name not in fields]
        assert not missing, (
            f"delivery_counts copies {missing} across this hop and "
            f"KnowledgeAccessEntry does not declare them. It raises AttributeError on a "
            f"missing field deliberately, so this is a crash on the real path, not a zero."
        )
        assert DELIVERY_COUNT_FIELDS, (
            "the field list is empty, so the check above passes over nothing"
        )
