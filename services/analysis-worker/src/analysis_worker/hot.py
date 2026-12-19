"""Hot analysis pipeline entry point (ADR-027 two-speed analysis).

The hot path is critical for the dev workflow and runs on every change
(project.created, push-to-main detected by polling, manual "Re-analyze").
It produces exactly what the enforcement tools depend on:

- ``L1_structure``     — files / packages / modules (+ their embeddings).
- ``L2_dependencies``  — IMPORTS / DEPENDS_ON edges + coupling metrics.
- ``L3_metrics``       — ``Class`` / ``Function`` nodes (+ their similarity
  embeddings); required because ``L6_conventions`` and code-element similarity
  both bind to these nodes.
- ``L6_conventions``   — convention bindings on the code entities.

This set is **dependency-closed** (see ``LAYER_DEPENDENCIES`` in ``storage.py``):
every hot layer's dependencies are themselves in the set, so the hot pipeline
runs standalone on a freshly-created project without a prior batch run.

Note on numbering: ADR-027's prose uses a conceptual L1-L10 numbering that does
not match the plugin step keys. The set below is the reconciliation of the
ADR's *intent* with the real plugin layers + dependency graph — see the module
docstring in ``analysis_worker.core`` for the full rationale.
"""

from __future__ import annotations

import logging
from typing import Any

from ai_council_shared.analysis_contract import LayeredAnalysisInput
from temporalio import activity

from analysis_worker.contract import require_contract
from analysis_worker.core import run_layered_analysis
from analysis_worker.layer_delta import reuse_unchanged_rows

logger = logging.getLogger(__name__)

# Hot layers, in PIPELINE_STEPS execution order.
HOT_LAYERS: list[str] = [
    "L1_structure",
    "L2_dependencies",
    "L3_metrics",
    "L6_conventions",
]


@activity.defn
async def run_hot_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    """Activity: run the hot pipeline (structure, deps, code symbols, conventions).

    Delegates to the shared engine with ``layers=HOT_LAYERS``. The layers are
    force-run (explicit set) and any dependency results outside the set are
    pre-loaded from Neo4j by the engine.

    Hot runs keep ``vectorize=True`` (inline): a single-file delta embeds in
    well under a second, so deferring it would only delay search visibility.
    The parameter exists so the orchestrator dispatches a uniform argument
    shape across modes.
    """
    require_contract(job.contract_version, activity="run_hot_analysis")
    with reuse_unchanged_rows():
        return await run_layered_analysis(
            project_path=job.project_path,
            project_id=job.project_id,
            languages=job.languages,
            layers=HOT_LAYERS,
            job_id=job.job_id,
            changed_files=job.changed_files,
            vectorize=job.vectorize,
        )
