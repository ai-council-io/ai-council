"""Replace the project-wide L6 properties on packages in one graph transaction."""

from __future__ import annotations

import json
from dataclasses import replace

from ai_council_plugins.context import AnalysisResult, NodeData, language_metadata_views
from ai_council_plugins.l6_conventions.common import CONVENTION_SCORES
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, QueryRequest
from ai_council_shared.graph_labels import CODE_PACKAGE_MARKER, governed_exclusion, project_scope_match
from ai_council_shared.grpc_client import close_channel_safely, create_stub, deadline_for_budget
from ai_council_shared.resilience import circuit_breaker
from temporalio import activity

from analysis_worker.config import settings
from analysis_worker.serialization import stringify_properties

_ROLLUP_KEYS = ("style_consistency", *(key for pair in CONVENTION_SCORES for key in pair))
_ABSENT_ROLLUP = dict.fromkeys(_ROLLUP_KEYS)
_REPLACE_ROLLUPS = (
    project_scope_match("pkg", CODE_PACKAGE_MARKER)
    + f"AND {governed_exclusion('pkg')} "
    "AND ($totals[pkg.fqn] IS NOT NULL "
    "OR any(key IN keys($absent) WHERE pkg[key] IS NOT NULL)) "
    "SET pkg += coalesce($totals[pkg.fqn], $absent)"
)

ConventionRollups = dict[str, dict[str, str | None]]


def split_rollups(result: AnalysisResult) -> tuple[list[NodeData], ConventionRollups | None]:
    """Keep package identity in the batch and defer its L6 properties to the replacement."""
    if result.layer != "L6_conventions":
        return result.nodes, None

    complete = not result.errors and all(
        view.get("project_rollup") is True for view in language_metadata_views(result)
    )
    entity_nodes: list[NodeData] = []
    totals: ConventionRollups = {}
    for node in result.nodes:
        if "style_consistency" in node.properties:
            serialized = stringify_properties(node.properties)
            totals[node.fqn] = {key: serialized.get(key) for key in _ROLLUP_KEYS}
            node = replace(node, properties={
                key: value for key, value in node.properties.items() if key not in _ABSENT_ROLLUP
            })
        entity_nodes.append(node)
    return entity_nodes, totals if complete else None


@circuit_breaker("analysis-worker:graph-service:convention-rollups")
async def replace_rollups(project_id: str, totals: ConventionRollups) -> None:
    request = QueryRequest(
        cypher=_REPLACE_ROLLUPS,
        parameters={"pid": project_id, "totals": json.dumps(totals), "absent": json.dumps(_ABSENT_ROLLUP)},
        project_id=project_id,
        write=True,
    )
    budget = activity.info().start_to_close_timeout if activity.in_activity() else None
    stub, channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(budget.total_seconds() if budget else None),
    )
    try:
        await stub.query(request)
    finally:
        await close_channel_safely(channel)
