"""The backup's snapshot activity (P0.3.b) — what is left of it after AF-124.

This activity used to hold the export Cypher and the record decoding, and this
file tested them through it. Both moved: the projection to
``graph_service.domain.export_subgraph`` (the service that owns the graph) and
the decode into ``ai_council_shared.export.queries`` (the client of the new
``ExportSubgraph`` RPC). Their tests moved with them —
``tests/unit/test_graph_service/test_export_subgraph.py`` and
``tests/unit/test_shared/test_export_queries.py``.

What remains here is what only this activity can get wrong: channel lifecycle,
and the one argument that is a POLICY decision rather than plumbing. A backup
takes every draft, because a backup that quietly omits rows is not a backup —
and that is exactly the sort of default that gets lost in a refactor unless
something fails when it does.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.export import SubgraphExportResult
from orchestrator_service.activities.export_subgraph import (
    export_convention_knowledge_subgraph,
)


def _patched(
    fetch: AsyncMock,
) -> tuple[AbstractContextManager[Any], MagicMock]:
    """Patch the stub factory and the shared fetch this activity delegates to."""
    mock_channel = MagicMock()
    patcher = patch.multiple(
        "orchestrator_service.activities.export_subgraph",
        create_stub=MagicMock(return_value=(AsyncMock(), mock_channel)),
        fetch_export_subgraph=fetch,
        settings=MagicMock(graph_service_host="graph-service:50052"),
    )
    return patcher, mock_channel


@pytest.mark.asyncio
class TestTheBackupTakesEverything:
    async def test_it_asks_for_every_draft(self) -> None:
        """The one decision this thin wrapper makes.

        Drafts are private to their author everywhere else, and the export path
        withholds them from anyone but their owner (AF-123). The backup is the
        exception with a reason: it feeds the DR restore, and knowledge left out
        of it is knowledge that does not come back.
        """
        fetch = AsyncMock(
            return_value=SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )
        patcher, _ch = _patched(fetch)
        with patcher:
            await export_convention_knowledge_subgraph("proj-1")

        call = fetch.await_args
        assert call is not None, "the activity must delegate, not decide"
        assert call.kwargs["all_drafts"] is True
        assert call.args[0] == "proj-1"

    async def test_the_snapshot_comes_back_untouched(self) -> None:
        subgraph = SubgraphExportResult(conventions=[], knowledge_entries=[])
        patcher, mock_channel = _patched(AsyncMock(return_value=subgraph))
        with patcher:
            result = await export_convention_knowledge_subgraph("proj-1")

        assert result is subgraph
        mock_channel.close.assert_called_once()

    async def test_a_failure_propagates_and_still_closes_the_channel(self) -> None:
        """A partial snapshot would silently corrupt the bundle, so the failure
        is Temporal's to retry — but the connection is not leaked over it."""
        patcher, mock_channel = _patched(
            AsyncMock(side_effect=ConnectionError("grpc down")),
        )
        with patcher, pytest.raises(ConnectionError):
            await export_convention_knowledge_subgraph("proj-1")

        mock_channel.close.assert_called_once()
