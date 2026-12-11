"""Recomputing one branch's overlay (ADR-061 §5, B4.4).

The orchestrator exports the branch's tree onto the shared ``/clones`` volume
(it holds the repository and mounts the volume RW; this worker mounts it RO) and
hands over a path plus the plan: what to re-analyse, and what the branch
currently differs from its base by.

**Two sets, and conflating them corrupts the overlay** — see
``orchestrator_service.activities.sync_branches.OverlayPlan``:

* ``rescan`` — what changed since the overlay's watermark. Only this is
  analysed, and only these nodes are written.
* ``keep`` — what the branch differs from its BASE by. The overlay's whole
  content, and what the prune must preserve.

Writing ``keep`` as the analysed set would re-analyse the branch's entire
difference on every push; pruning against ``rescan`` would delete everything the
branch changed before this push. Neither error announces itself.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ai_council_plugins.runner import run_analysis_collected
from ai_council_proto.ai_council.graph.v1 import (
    FinishOverlayRecomputeRequest,
    GraphServiceStub,
)
from ai_council_shared.analysis_contract import BranchOverlayInput, read_overlay_paths
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from ai_council_shared.overlay_recipe import OVERLAY_RECIPE
from temporalio import activity

from analysis_worker.config import settings
from analysis_worker.contract import require_contract
from analysis_worker.project_settings import fetch_smell_exclusions
from analysis_worker.storage import MergedGraph, merge_layer_results
from analysis_worker.task_local import store_task_overlay

logger = logging.getLogger(__name__)

#: What closing one recompute is allowed to take, and the ONE place that number lives here.
#:
#: This is case 4 of the deadline convention: the request carries no time field, but the CALLER
#: does — the `start_to_close_timeout` of the activity this code runs inside (30 minutes, and
#: rightly so: a first overlay pass is a full branch analysis). The generic 120 s transport
#: default is therefore a SECOND, shorter cap on the same call, and the prune it guards is a
#: graph write over every node of an overlay. When it fires first the caller gets a bare
#: DEADLINE_EXCEEDED, Temporal retries, and the prune runs again from the same stale point —
#: incident b2d6b03a's shape, one service over.
#:
#: The orchestrator's `_RECOMPUTE_TIMEOUT` cannot share this object: the workflow schedules this
#: activity BY NAME precisely so the orchestrator does not import analysis-worker's dependencies,
#: and a cross-service Python import is green in the monorepo venv and absent in the container.
#: So the two numbers are stated separately, and this is the note that says why.
FINISH_RECOMPUTE_BUDGET_S = 600


def _resolve_within_clones(tree_path: str) -> Path:
    """Resolve *tree_path* and assert it lives under ``settings.clones_dir``.

    The path is supplied by an orchestrator activity, but defence-in-depth: an
    activity must never read an arbitrary host directory just because a path
    string arrived.
    """
    clones_root = settings.clones_dir.resolve()
    resolved = Path(tree_path).resolve()
    try:
        resolved.relative_to(clones_root)
    except ValueError as exc:
        raise ValueError(
            f"tree_path must be under {clones_root} (got {resolved})",
        ) from exc
    return resolved


def _overlay_lists(job: BranchOverlayInput) -> tuple[list[str], list[str]]:
    """``(keep, rescan)``: from the paths file when the plan wrote one, else from the payload.

    A missing file raises rather than reading as empty: an empty keep would prune the whole
    overlay away.
    """
    if not job.paths_file:
        return job.keep, job.rescan
    paths = read_overlay_paths(_resolve_within_clones(job.paths_file))
    return paths.keep, paths.rescan


@activity.defn
async def run_branch_overlay_analysis(job: BranchOverlayInput) -> dict[str, Any]:
    """Activity: rebuild one branch overlay from an exported tree.

    Analyse the rescan set, write the difference into the overlay, then close
    the recompute — prune what no longer differs and move the watermark, in that
    order and in one call (see ``FinishOverlayRecompute``).

    The analysis runs under the REAL project id, exactly as task-local analysis
    does: FQNs are re-addressed into the overlay's namespace at the write, not
    during the run, because everything the pipeline computes about a file — its
    hashes, its smells, its comparison against main — is keyed on the base FQN.

    ``run_analysis_collected`` rather than ``run_layered_analysis``: the latter
    persists each layer to Neo4j under the project id as it goes, which is the
    one thing an overlay must never do (ADR-027, and ADR-061 §5).

    ``base_sha`` / ``base_branch`` say what the difference was measured AGAINST.
    They travel to the watermark rather than being re-read there, for the same
    reason ``tip_sha`` does: the plan is the only moment both ends of the
    comparison are known to be the ones this pass actually used.

    Nothing to rescan is a real answer, not a failure: the branch moved by
    commits that touched no analysable file. The prune and the watermark still
    run — the branch's difference from its base may well have changed, and
    skipping the watermark would leave it stale forever.
    """
    require_contract(job.contract_version, activity="run_branch_overlay_analysis")
    tree_path = job.tree_path
    project_id = job.project_id
    overlay_id = job.overlay_id
    repo_id = job.repo_id
    branch = job.branch
    tip_sha = job.tip_sha
    languages = job.languages
    base_sha = job.base_sha
    base_branch = job.base_branch

    resolved = _resolve_within_clones(tree_path)
    if not resolved.is_dir():
        raise FileNotFoundError(f"exported branch tree not found: {resolved}")
    keep, rescan = _overlay_lists(job)

    written = (0, 0)
    if rescan:
        results = await run_analysis_collected(
            project_path=str(resolved),
            project_id=project_id,
            languages=list(languages or []) or None,
            layers=None,
            smell_exclusions=await fetch_smell_exclusions(project_id),
        )
        nodes, edges = merge_layer_results(results)
        written = await store_task_overlay(
            MergedGraph(nodes, edges),
            project_id=project_id,
            overlay_id=overlay_id,
            changed_paths=rescan,
        )
    else:
        logger.info(
            "branch %s moved without touching analysable files — "
            "nothing to re-analyse, still re-pruning and stamping",
            branch,
        )

    pruned = await _finish(
        project_id=project_id,
        repo_id=repo_id,
        branch=branch,
        overlay_id=overlay_id,
        keep=keep,
        tip_sha=tip_sha,
        base_sha=base_sha,
        base_branch=base_branch,
    )
    logger.info(
        "overlay recompute: branch=%s rescan=%d keep=%d written=%d/%d "
        "pruned=%s tip=%s",
        branch, len(rescan), len(keep), written[0], written[1], pruned, tip_sha,
    )
    return {
        "branch": branch,
        "nodes": written[0],
        "edges": written[1],
        "pruned_by_path": pruned.get("by_path", 0),
        "pruned_orphans": pruned.get("orphans", 0),
        "refused": pruned.get("refused", ""),
    }


async def _finish(
    *,
    project_id: str,
    repo_id: str,
    branch: str,
    overlay_id: str,
    keep: list[str],
    tip_sha: str,
    base_sha: str = "",
    base_branch: str = "",
) -> dict[str, Any]:
    """Prune, then stamp — one call, because the order is the safety property.

    Unlike the overlay write, a failure here is NOT swallowed. A failed write
    costs precision on the next read; a failed close leaves the overlay holding
    changes that no longer exist, and the watermark is what would otherwise say
    so. Let Temporal retry it.
    """
    stub, channel = create_stub(
        GraphServiceStub,
        settings.graph_service_host,
        timeout=deadline_for_budget(FINISH_RECOMPUTE_BUDGET_S),
    )
    try:
        response = await stub.finish_overlay_recompute(
            FinishOverlayRecomputeRequest(
                project_id=project_id,
                repo_id=repo_id,
                branch=branch,
                overlay_id=overlay_id,
                keep_paths=list(keep),
                tip_sha=tip_sha,
                # The second half of the watermark: an overlay is a difference
                # between two commits, and a stamp naming only the branch cannot
                # tell a moved base from a current one (AF-66).
                base_sha=base_sha,
                base_branch=base_branch,
                # The third axis: which version of THIS code built the overlay.
                # Sent from here because this is where it was built — the server
                # stamping its own constant would vouch for a build it did not do.
                recipe=OVERLAY_RECIPE,
            ),
        )
    finally:
        await close_channel_safely(channel)

    if response.refused:
        logger.warning(
            "overlay recompute for %s was refused: %s", branch, response.refused,
        )
    return {
        "by_path": response.pruned_by_path,
        "orphans": response.pruned_orphans,
        "refused": response.refused,
    }
