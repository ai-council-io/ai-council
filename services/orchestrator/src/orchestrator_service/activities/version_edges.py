"""Temporal activity: record what the architecture looked like after this run (AM-9.2).

Runs after an analysis rather than inside the edge writers. There are four places that write
edges today and there will be a fifth; hooking each is a list to maintain, and the entry someone
forgets to add is invisible — history simply stops covering one path and nothing reports it.
Reconciling against the graph's RESULT covers every writer by construction, including the ones
written after this file.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    ReconcileEdgeVersionsRequest,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: Wall-clock allowance handed to graph-service. A first run versions a project's whole
#: architecture at once; later runs touch only what moved.
RECONCILE_BUDGET_S = 300


@activity.defn
async def version_project_edges(
    project_id: str,
    full_scope: bool,
    branch: str = "",
    repo_id: str = "",
) -> dict[str, Any]:
    """Advance one line's edge history to match the graph.

    ``full_scope`` is the whole safety story. A full analysis looked at everything and may
    therefore conclude that an edge it did not see is gone; an incremental run looked at a few
    files and may not. Passing True for a partial run stamps `valid_until` on live edges — a
    silent lie about history, and the worst outcome this mechanism can produce — so the caller
    derives it from whether the run was given a changed-file list, never from a default.

    Non-critical by construction: an analysis must not fail because history could not be
    recorded. A missing version is "we did not write it down", which the read side reports as
    such; a failed analysis is a project without a graph.

    The return hint is ``Any`` and must stay that way. Temporal validates an activity result
    against this annotation while DECODING it inside the workflow, so a hint narrower than the
    payload (`dict[str, int]` against a payload also carrying `at`, `scope`, `kinds`,
    `full_scope`, `branch`) does not raise where the caller can see it: the workflow task fails
    to activate, and no `try/except` around `execute_activity` can catch it because the
    exception happens before the coroutine resumes. Temporal then retries the workflow task
    forever, which strands the whole analysis after its data is already stored — the run reads
    as hung at the last layer rather than failed.
    """
    stub, channel = create_stub(
        GraphServiceStub,
        settings.graph_service_host,
        timeout=deadline_for_budget(RECONCILE_BUDGET_S),
    )
    try:
        resp = await stub.reconcile_edge_versions(
            ReconcileEdgeVersionsRequest(
                project_id=project_id,
                branch=branch,
                repo_id=repo_id,
                full_scope=full_scope,
                timeout_seconds=RECONCILE_BUDGET_S,
            ),
        )
        result = json.loads(resp.json_payload)
        logger.info(
            "Edge history for %s (branch=%r, full_scope=%s): "
            "+%d appeared, ~%d changed, -%d disappeared, %d untouched out of scope",
            project_id,
            branch,
            full_scope,
            result.get("appeared", 0),
            result.get("changed", 0),
            result.get("disappeared", 0),
            result.get("out_of_scope", 0),
        )
        return result
    except Exception:
        logger.warning(
            "Edge versioning failed for %s (branch=%r, non-critical)",
            project_id,
            branch,
            exc_info=True,
        )
        return {"appeared": 0, "changed": 0, "disappeared": 0, "out_of_scope": 0}
    finally:
        await close_channel_safely(channel)
