"""Nightly batch analysis pipeline entry point (ADR-027 two-speed analysis).

The batch path produces the retrospective quality view (UI pages Metrics /
Quality / Architecture / Drift / Expert Review). It does not block anything and
runs on a daily Temporal schedule (T11.3) or on-demand. Layers:

- ``data_layer``     — DataSource / Table / Column (DB schema).
- ``L5_patterns``    — DetectedPattern (GoF & friends).
- ``L4_architecture``— ArchGroup + allowed/violated dependencies.
- ``L7_ddd``         — BoundedContext / Aggregate / DomainEvent.
- ``L8_smells``      — ArchSmell / CodeSmell.
- ``L9_quality``     — ISO 25010 QualityAssessment + FitnessFunction.
- ``L10_diagrams``   — diagram generation.

Every batch layer's dependencies are satisfied by the hot pipeline's output
(pre-loaded from Neo4j by the engine) plus the batch layers that run before it
in ``PIPELINE_STEPS`` order — so a batch run after a hot run is fully resolvable.

See ``analysis_worker.core`` for the ADR-027 layer-set reconciliation rationale.
"""

from __future__ import annotations

import logging
from typing import Any

from ai_council_shared.analysis_contract import LayeredAnalysisInput
from temporalio import activity

from analysis_worker.contract import require_contract
from analysis_worker.core import run_layered_analysis

logger = logging.getLogger(__name__)

# Batch layers, in PIPELINE_STEPS execution order (the order already respects
# inter-layer dependencies: L4 before L7/L8, L8 before L9, L4/L9 before L10).
BATCH_LAYERS: list[str] = [
    "data_layer",
    "L5_patterns",
    "L4_architecture",
    "L7_ddd",
    "git_coupling",
    "L8_smells",
    "L9_quality",
    "L10_diagrams",
]


@activity.defn
async def run_batch_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    """Activity: run the nightly batch pipeline (retrospective quality layers).

    Delegates to the shared engine with ``layers=BATCH_LAYERS``. The layers are
    force-run (explicit set); hot-pipeline dependency results (structure, deps,
    metrics, conventions) are pre-loaded from Neo4j by the engine.

    ``vectorize=False`` defers embedding to a background ``vectorize_project``
    activity (see :func:`analysis_worker.core.run_layered_analysis`).
    """
    require_contract(job.contract_version, activity="run_batch_analysis")
    return await run_layered_analysis(
        project_path=job.project_path,
        project_id=job.project_id,
        languages=job.languages,
        layers=BATCH_LAYERS,
        job_id=job.job_id,
        changed_files=job.changed_files,
        vectorize=job.vectorize,
    )
