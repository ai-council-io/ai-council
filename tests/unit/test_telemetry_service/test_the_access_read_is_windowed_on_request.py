"""KR-9: `ListKnowledgeAccessRequest.window_days` reaches the repository as a window or as none.

The repository reads the per-channel sums over the window it is GIVEN (`tests/integration/
test_knowledge_access_rollup.py::TestTheWindowNarrowsTheChannelsAndNotTheLifetime` runs the SQL). This
pins the hop before it: the handler hands the request's number on, and 0 — proto3's default, what
every caller that predates the field sends — stays "no window", so the retention reader in rag-service
gets exactly the lifetime sums it got before.
"""
from __future__ import annotations

import pytest
from ai_council_proto.ai_council.telemetry.v1 import ListKnowledgeAccessRequest
from ai_council_shared.tenant_scope import scope_every_company
from ai_council_telemetry.grpc_handlers.read_path import ReadPathHandler
from ai_council_telemetry.storage.knowledge_access_read_storage import KnowledgeAccessReport


class _Repository:
    def __init__(self) -> None:
        self.asked: list[dict[str, object]] = []

    async def list_knowledge_access(self, **kwargs: object) -> KnowledgeAccessReport:
        self.asked.append(kwargs)
        return KnowledgeAccessReport(
            rows=[], collecting_since=None, reports_since=None, frozen_days=0, days_with_lost_events=0,
            not_knowledge_count=0, not_knowledge_access_count=0,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(("sent", "read"), [(14, 14), (1, 1), (0, None)])
async def test_the_window_the_request_names_is_the_window_the_repository_reads(
    sent: int, read: int | None,
) -> None:
    repository = _Repository()
    handler = ReadPathHandler(repository)  # type: ignore[arg-type]

    await handler.list_knowledge_access(ListKnowledgeAccessRequest(
        scope=scope_every_company(), project_id="p", window_days=sent,
    ))

    [asked] = repository.asked
    assert asked["window_days"] == read
