"""Task-local snapshot analysis activity (T11.5.c.2, ADR-027 amended).

The orchestrator's ``TaskAnalysisWorkflow`` fetches the task work-tree snapshot
from the VM agent and writes it as a tar.gz onto the shared ``/clones`` volume
(orchestrator RW, analysis-worker RO). This activity reads that path and runs the
JSON-only L1-L10 report (T11.5.a/.c.1) against it.

**Why a path, not the bytes**: a work-tree snapshot is multi-MB (this very repo's
source is ~3.3 MB compressed; the agent caps at 50 MB) — far above Temporal's
~2 MB payload limit. Passing the tarball through the workflow history would fail
at runtime. The shared ``clones`` volume is already the established cross-service
hand-off for repo data (orchestrator clones → analysis-worker reads), so the
snapshot rides the same channel: the workflow passes a small path string, the
bytes never touch the Temporal boundary.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ai_council_shared.analysis_contract import TaskSnapshotAnalysisInput
from temporalio import activity

from analysis_worker.config import settings
from analysis_worker.contract import require_contract
from analysis_worker.task_local import analyze_task_snapshot

logger = logging.getLogger(__name__)


def _resolve_within_clones(snapshot_path: str) -> Path:
    """Resolve *snapshot_path* and assert it lives under ``settings.clones_dir``.

    The path is supplied by the orchestrator activity, but defence-in-depth: an
    activity must never read an arbitrary host file just because a path string
    arrived. Reject anything that escapes the shared volume.
    """
    clones_root = settings.clones_dir.resolve()
    resolved = Path(snapshot_path).resolve()
    try:
        resolved.relative_to(clones_root)
    except ValueError as exc:
        raise ValueError(
            f"snapshot_path must be under {clones_root} (got {resolved})",
        ) from exc
    return resolved


@activity.defn
async def run_task_snapshot_analysis(job: TaskSnapshotAnalysisInput) -> dict[str, Any]:
    """Activity: produce the task-local quality report from a snapshot tarball.

    Reads the gzip'd tar at *snapshot_path* (on the shared ``/clones`` volume),
    extracts it to a throwaway scratch dir, runs the JSON-only L1-L10 report, and
    cleans the scratch (``analyze_task_snapshot`` owns extraction + cleanup). The
    snapshot file itself stays on the shared volume — the orchestrator that wrote
    it owns its removal (this worker mounts ``/clones`` read-only).

    ``generated_at`` is injected by the workflow (``workflow.now()``) so the
    report timestamp is deterministic across activity retries.

    ``task_id`` + ``changed_paths`` also make the run persist its graph as the
    task's overlay (ADR-061 §4) — the only description Council has of the code
    an agent is actually looking at. Without them the run behaves exactly as it
    did before, which is what an unswitched caller must keep getting.
    """
    require_contract(job.contract_version, activity="run_task_snapshot_analysis")
    resolved = _resolve_within_clones(job.snapshot_path)
    if not resolved.is_file():
        raise FileNotFoundError(f"snapshot tarball not found: {resolved}")

    snapshot_targz = resolved.read_bytes()
    logger.info(
        "task-local analysis: project=%s bytes=%d path=%s",
        job.project_id, len(snapshot_targz), resolved,
    )
    return await analyze_task_snapshot(
        snapshot_targz,
        job.project_id,
        job.languages,
        generated_at=job.generated_at,
        task_id=job.task_id,
        changed_paths=job.changed_paths,
        repo_segment=job.repo_segment,
    )
