"""Activity: run the full pluggy analysis pipeline (all layers).

Thin ``@activity.defn`` wrapper over :func:`analysis_worker.core.run_layered_analysis`.
The activity name ``run_full_analysis`` is dispatched by name from the existing
``AnalysisWorkflow`` (orchestrator), so it must be preserved. The shared engine
and all its helpers live in :mod:`analysis_worker.core`; the hot/batch entry
points (``hot.run_hot_analysis`` / ``batch.run_batch_analysis``) are sibling
wrappers over the same engine with different layer sets (ADR-027).
"""

from __future__ import annotations

import logging
from typing import Any

from ai_council_shared.analysis_contract import LayeredAnalysisInput
from temporalio import activity

from analysis_worker.contract import require_contract
from analysis_worker.core import run_layered_analysis

logger = logging.getLogger(__name__)


@activity.defn
async def run_full_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    """Activity: run the full pipeline (all layers, or an explicit subset).

    ``layers=None`` runs every layer (the historical full re-analysis). An
    explicit list force-runs exactly those layers — used by incremental
    re-analysis. Delegates to the shared engine; see
    :func:`analysis_worker.core.run_layered_analysis`.

    ``vectorize=False`` skips the post-pipeline embedding so the orchestrator
    can run it as a separate background ``vectorize_project`` activity, keeping
    the slow embedding step off the analysis critical path.
    """
    require_contract(job.contract_version, activity="run_full_analysis")
    return await run_layered_analysis(
        project_path=job.project_path,
        project_id=job.project_id,
        languages=job.languages,
        layers=job.layers,
        job_id=job.job_id,
        changed_files=job.changed_files,
        vectorize=job.vectorize,
    )
