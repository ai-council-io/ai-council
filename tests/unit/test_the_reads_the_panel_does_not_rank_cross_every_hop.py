"""The count of what "Most-read knowledge" does not rank crosses every hop to the panel (KR-50).

Until KR-50 the aggregate's limit was spent before knowledge was told from the rest, so the
panel's line "N reads went to M project conventions" counted the conventions that happened to be
among the first `limit` rows: 8 / 49 705 at the panel's 8, 21 / 77 360 at 100 (ai_council,
2026-11-17) — a number that answered "how many rows did you ask for". Now telemetry lists only
knowledge addresses and counts the rest over the whole read, and that count rides beside the
listing:

    repository KnowledgeAccessReport.not_knowledge_*        the producer (held on Postgres in
                                                            tests/integration/test_knowledge_access_rollup.py)
      -> telemetry ListKnowledgeAccessResponse.not_knowledge_*   read_path sets it
      -> rag AccessReport.not_knowledge_unlisted_*               both returns of build_access_report
      -> rag GetKnowledgeAccessReportResponse.not_knowledge_*    = the rejoin's own bucket + the unlisted
      -> gateway and panel                                       unchanged; held by
                                                            tests/unit/test_the_render_report_reaches_the_panel_at_every_hop.py

Each hop is EXECUTED with numbers no other field carries, so a hop that drops the count, reads
one field into the other, or forwards it on one return and not the other, fails by name.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.telemetry.v1 import KnowledgeAccessEntry
from ai_council_shared.telemetry.render_report import DELIVERY_COUNT_FIELDS
from ai_council_shared.tenant_scope import scope_every_company

PROJECT = "a1000000-0000-4000-8000-000000000001"

#: What telemetry counted and did not list. Distinct from each other and from every other number
#: on the messages, so a swap or a dropped field cannot agree by coincidence.
UNLISTED = 120
UNLISTED_READS = 85_537


def _producer_report() -> Any:  # noqa: ANN401 — the repository's record type is internal
    from ai_council_telemetry.storage.knowledge_access_read_storage import KnowledgeAccessReport

    return KnowledgeAccessReport(
        rows=[],
        collecting_since=date(2026, 7, 1),
        reports_since=date(2026, 9, 8),
        frozen_days=0,
        days_with_lost_events=0,
        not_knowledge_count=UNLISTED,
        not_knowledge_access_count=UNLISTED_READS,
    )


def test_the_telemetry_message_declares_both() -> None:
    from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessResponse

    declared = set(ListKnowledgeAccessResponse.__dataclass_fields__)
    assert {"not_knowledge_count", "not_knowledge_access_count"} <= declared


@pytest.mark.asyncio
async def test_the_telemetry_handler_puts_both_on_the_message() -> None:
    """EXECUTED, not read: a field declared and never assigned reads as a confident zero."""
    from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessRequest
    from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler

    class _Repository:
        async def list_knowledge_access(self, **_kwargs: object) -> object:
            return _producer_report()

    handler = ReadPathHandler(_Repository())  # type: ignore[arg-type]
    response = await handler.list_knowledge_access(
        ListKnowledgeAccessRequest(scope=scope_every_company(), project_id=PROJECT, limit=8),
    )

    assert (response.not_knowledge_count, response.not_knowledge_access_count) == (
        UNLISTED, UNLISTED_READS,
    )


def _telemetry_answer(*, entries: list[KnowledgeAccessEntry]) -> SimpleNamespace:
    """The telemetry response as `build_access_report` reads it. The two counts are asserted on by
    name below; `test_the_telemetry_message_declares_both` holds that the real message has them."""
    return SimpleNamespace(
        entries=entries,
        frozen_days=0,
        days_with_lost_events=0,
        reports_since=Timestamp(seconds=0, nanos=0),
        not_knowledge_count=UNLISTED,
        not_knowledge_access_count=UNLISTED_READS,
    )


def _fake_grpc(monkeypatch: pytest.MonkeyPatch, access: object) -> None:
    """The one true external boundary of the composition: the stub factory (both calls go through it)."""
    import ai_council_shared.grpc_client as grpc_client  # noqa: PLC0415

    class _Telemetry:
        async def list_knowledge_access(self, _req: object) -> object:
            return access

    class _Graph:
        async def list_knowledge_titles(self, _req: object) -> object:
            return SimpleNamespace(json_payload='{"entries": []}')

    def _create_stub(cls: Any, _host: str, **_kw: Any) -> tuple[object, object]:  # noqa: ANN401
        return (_Telemetry() if "Telemetry" in str(getattr(cls, "__name__", "")) else _Graph()), object()

    async def _close(_channel: object) -> None:
        return None

    monkeypatch.setattr(grpc_client, "create_stub", _create_stub)
    monkeypatch.setattr(grpc_client, "close_channel_safely", _close)


async def _composed() -> Any:  # noqa: ANN401
    from rag_service.knowledge_access import build_access_report

    return await build_access_report(
        telemetry_host="telemetry:50051", graph_host="graph:50051",
        project_id=PROJECT, scope=scope_every_company(), limit=8,
    )


@pytest.mark.asyncio
async def test_the_composition_forwards_both_when_entries_were_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = KnowledgeAccessEntry(
        fqn=f"{PROJECT}::knowledge/note/hdeadbeef", access_count=3,
        last_at=Timestamp(seconds=1_787_000_000, nanos=0),
    )
    _fake_grpc(monkeypatch, _telemetry_answer(entries=[entry]))

    report = await _composed()

    assert (report.not_knowledge_unlisted_count, report.not_knowledge_unlisted_access_count) == (
        UNLISTED, UNLISTED_READS,
    )


@pytest.mark.asyncio
async def test_the_composition_forwards_both_when_no_entry_was_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The early return builds its own report before the rejoin — a second place the count can stop
    existing. It is also the case the count matters most: a project whose reads ALL went to its rules
    lists nothing now, and the panel's one line about it comes from this number alone."""
    _fake_grpc(monkeypatch, _telemetry_answer(entries=[]))

    report = await _composed()

    assert report.matched == []
    assert (report.not_knowledge_unlisted_count, report.not_knowledge_unlisted_access_count) == (
        UNLISTED, UNLISTED_READS,
    )


@pytest.mark.asyncio
async def test_the_rag_servicer_adds_the_unlisted_to_the_rejoin_s_own_bucket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two disjoint sets: what telemetry left out of the listing, and a listed row the rejoin could not
    call knowledge. Distinct sizes on each side, so a servicer that reads only one of them fails."""
    from ai_council_proto.ai_council.rag.v1 import GetKnowledgeAccessReportRequest
    from rag_service import servicer as rag_servicer
    from rag_service.knowledge_access import AccessReport, AccessRow

    stray = [
        AccessRow(
            fqn=f"{PROJECT}::python_class/h{index}", access_count=7, last_at=datetime(2026, 11, 17, tzinfo=UTC),
            **dict.fromkeys(DELIVERY_COUNT_FIELDS, 0),
        )
        for index in range(2)
    ]

    async def _fake_report(**_kwargs: object) -> AccessReport:
        return AccessReport(
            matched=[], vanished=[], not_knowledge=stray,
            not_knowledge_unlisted_count=UNLISTED, not_knowledge_unlisted_access_count=UNLISTED_READS,
            frozen_days=0, days_with_lost_events=0, reports_since=None,
        )

    monkeypatch.setattr(rag_servicer, "build_access_report", _fake_report)
    service = object.__new__(rag_servicer.RagServiceImpl)
    response = await rag_servicer.RagServiceImpl.get_knowledge_access_report(
        service, GetKnowledgeAccessReportRequest(project_id=PROJECT, scope=scope_every_company(), limit=8),
    )

    assert (response.not_knowledge_count, response.not_knowledge_access_count) == (
        UNLISTED + 2, UNLISTED_READS + 14,
    )
