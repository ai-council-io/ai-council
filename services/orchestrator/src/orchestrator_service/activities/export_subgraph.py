"""Temporal activity: snapshot convention/knowledge subgraph for export (P0.3.b).

Post-T12.1, the substantive Cypher + decoder logic lives in
``ai_council_shared.export.queries.fetch_export_subgraph`` so both this
activity (APOC on-mutation backup) and the synchronous user-facing
``rag_service.export_project_knowledge`` handler converge on a single
source of truth.  This file is now a thin Temporal wrapper that owns
graph-service channel lifecycle and the ``@activity.defn`` decorator.

``SubgraphExportResult`` is re-exported from the shared module for
backward compatibility — existing orchestrator imports continue to work.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_shared.export import SubgraphExportResult, fetch_export_subgraph
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: How long one project's snapshot may take. Declared ONCE: the workflow spends it as
#: `start_to_close_timeout` and the transport deadline is derived from it, so the two
#: cannot drift into the shape where the shorter one fires and blames itself.
#:
#: It was that shape until AF-124 made this an RPC and the question got asked: the
#: activity allowed two minutes and the stub took the generic 120 s default, so which cap
#: fired was a coin flip, and the transport's DEADLINE_EXCEEDED names the wire rather than
#: the export. Raised to five minutes at the same time — this walks every convention and
#: every knowledge entry of a project, and the biggest one here already takes seconds.
EXPORT_SUBGRAPH_BUDGET_S = 300


@activity.defn
async def export_convention_knowledge_subgraph(
    project_id: str,
) -> SubgraphExportResult:
    """Snapshot all conventions/knowledge for ``project_id`` from Neo4j.

    Opens a graph-service stub via the shared helper and delegates to
    ``fetch_export_subgraph``.  Failures propagate so Temporal can retry —
    a partial snapshot would silently corrupt the backup bundle.

    ``all_drafts=True`` is the backup's contract, stated rather than inherited:
    this pipeline is ADR-023 durability layer 2 and the DR restore it feeds, and
    a backup that quietly omits rows is not a backup. Every other caller of this
    helper sees the exporting user's own drafts and nobody else's (AF-123).
    """
    return await read_export_subgraph(project_id, budget_s=EXPORT_SUBGRAPH_BUDGET_S)


async def read_export_subgraph(project_id: str, *, budget_s: float) -> SubgraphExportResult:
    """Every convention and knowledge entry of ``project_id``, drafts included, read under ``budget_s``."""
    stub, channel = create_stub(
        GraphServiceStub,
        settings.graph_service_host,
        timeout=deadline_for_budget(budget_s),
    )
    try:
        return await fetch_export_subgraph(project_id, stub, all_drafts=True)
    finally:
        await close_channel_safely(channel)


__all__ = [
    "EXPORT_SUBGRAPH_BUDGET_S",
    "SubgraphExportResult",
    "export_convention_knowledge_subgraph",
    "read_export_subgraph",
]
