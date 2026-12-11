"""Activity: vectorize a project's merged graph in the background.

Embedding ~20k entities on CPU is the slowest analysis stage (~3-9 min) and
only feeds semantic search — every graph query is usable the moment the graph
is stored. The orchestrator therefore marks the analysis job ``completed`` right
after the graph is written and dispatches this activity OFF the critical path
(see ``AnalyzeProjectWorkflow``). A failure here never affects the already-
completed analysis: the graph is the source of truth and the content-hash sync
backfills unembedded entities on the next run.

The work is idempotent (``vectorize_project_from_graph`` skips entities whose
embed text is unchanged), so Temporal retries are duplicate-safe.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ai_council_shared.analysis_contract import VectorizeProjectInput
from temporalio import activity

from analysis_worker.contract import require_contract
from analysis_worker.storage import vectorize_project_from_graph

logger = logging.getLogger(__name__)


@activity.defn
async def vectorize_project(job: VectorizeProjectInput) -> dict[str, Any]:
    """Activity: embed a project's vectorizable entities from the merged graph.

    Returns lightweight stats (``vectors``, ``duration_seconds``). Runs a
    background heartbeat so a multi-minute embedding pass never trips the
    activity's heartbeat timeout.

    Took a bare project id until AF-254, which left this the one activity on
    the queue whose caller could not be told it was too new.
    """
    require_contract(job.contract_version, activity="vectorize_project")
    project_id = job.project_id
    activity.heartbeat(f"vectorizing {project_id}")
    stop_event = asyncio.Event()

    async def heartbeat_loop() -> None:
        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=30.0)
            except TimeoutError:
                activity.heartbeat(f"vectorizing {project_id}")

    heartbeat_task = asyncio.create_task(heartbeat_loop())
    start = time.monotonic()
    try:
        vectors = await vectorize_project_from_graph(project_id)
    finally:
        stop_event.set()
        await heartbeat_task

    duration = time.monotonic() - start
    logger.info(
        "Background vectorization complete: project=%s, vectors=%d, elapsed=%.1fs",
        project_id, vectors, duration,
    )
    return {"vectors": vectors, "duration_seconds": duration}
