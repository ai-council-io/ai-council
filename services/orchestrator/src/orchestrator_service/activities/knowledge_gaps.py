"""Temporal activities for knowledge gap detection.

Finds high-importance entities (many inbound edges) that lack
KnowledgeEntry nodes, and stores a gap report as a KnowledgeEntry.
"""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

# Minimum inbound edge count (DEPENDS_ON, IMPORTS, CALLS) for an entity
# to be considered "high-importance" and worth documenting.
MIN_IMPORTANCE = 5


# ---------------------------------------------------------------------------
# Cypher query
# ---------------------------------------------------------------------------

@activity.defn
async def find_knowledge_gaps(
    project_id: str,
    min_importance: int = MIN_IMPORTANCE,
) -> list[dict[str, Any]]:
    """Find high-importance entities without linked KnowledgeEntry nodes.

    Entities with many inbound DEPENDS_ON/IMPORTS/CALLS edges and no DOCUMENTS
    edge from a VISIBLE KnowledgeEntry. The visibility predicate is the whole
    difference between a useful list and a misleading one: this activity used to
    run its own Cypher, which counted deleted, archived, provisional and other
    people's draft entries as documentation — so a genuinely undocumented entity
    was dropped from the report and nobody was ever told about it
    (`graph_service.domain.knowledge_gaps`, ADR-078).

    Returns a list of dicts: [{"fqn": ..., "name": ..., "node_type": ..., "importance": N}]
    """
    from ai_council_proto.ai_council.graph.v1 import (
        FindKnowledgeGapsRequest,
        GraphServiceStub,
    )

    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        response = await stub.find_knowledge_gaps(
            FindKnowledgeGapsRequest(
                project_id=project_id,
                min_importance=min_importance,
            ),
        )
        gaps: list[dict[str, Any]] = json.loads(
            response.json_payload or "{}",
        ).get("gaps", [])

        logger.info(
            "Found %d knowledge gaps for project %s (min_importance=%d)",
            len(gaps),
            project_id,
            min_importance,
        )
        return gaps

    except Exception:
        logger.exception(
            "Failed to find knowledge gaps for project %s", project_id
        )
        raise
    finally:
        await close_channel_safely(channel)


def _format_gaps_report(gaps: list[dict[str, Any]], date_label: str) -> str:
    """Format knowledge gaps into a markdown report.

    Pure function -- no external calls.
    """
    lines = [
        f"# Knowledge Gaps Report -- {date_label}",
        "",
        f"**Entities without documentation:** {len(gaps)}",
        "",
        "These high-importance entities have many inbound dependencies but "
        "no linked KnowledgeEntry. Consider documenting them with "
        "`store_knowledge`.",
        "",
        "| # | Entity | Type | Importance |",
        "|---|--------|------|------------|",
    ]

    for i, gap in enumerate(gaps, 1):
        fqn = gap.get("fqn", "?")
        name = gap.get("name", "")
        node_type = gap.get("node_type", "")
        importance = gap.get("importance", 0)
        display = name if name else fqn
        lines.append(f"| {i} | `{display}` | {node_type} | {importance} |")

    lines.extend([
        "",
        "---",
        "_Generated automatically by KnowledgeLintingWorkflow_",
    ])

    return "\n".join(lines)


@activity.defn
async def store_knowledge_gaps_report(
    gaps: list[dict[str, Any]],
    project_id: str,
) -> None:
    """Store a knowledge gaps report as a KnowledgeEntry in graph-service.

    Creates a KnowledgeEntry(type=note) with a markdown table of
    undocumented high-importance entities and affected_patterns
    pointing to the gap entity FQNs.
    """
    from ai_council_proto.ai_council.graph.v1 import (
        CreateKnowledgeRequest,
        GraphServiceStub,
    )

    date_label = datetime.now(UTC).strftime("%Y-%m-%d")
    report_md = _format_gaps_report(gaps, date_label)

    # Build affected_patterns from gap FQNs so the report
    # is discoverable when working on those entities.
    affected = [gap["fqn"] for gap in gaps if gap.get("fqn")]

    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        await stub.create_knowledge(
            CreateKnowledgeRequest(
                project_id=project_id,
                type="note",
                title=f"Knowledge gaps report -- {date_label}",
                content=report_md,
                format="markdown",
                tags=json.dumps(
                    ["knowledge-gaps", "linting", "auto-generated"]
                ),
                affected_patterns=json.dumps(affected),
                # Idempotent per date_label: re-runs / Temporal retries update
                # the existing report instead of piling up duplicates.
                upsert_by_title=True,
            ),
        )
        logger.info(
            "Stored knowledge gaps report for project %s: %d gaps",
            project_id,
            len(gaps),
        )
    except Exception:
        logger.exception(
            "Failed to store knowledge gaps report for project %s",
            project_id,
        )
        raise
    finally:
        await close_channel_safely(channel)
