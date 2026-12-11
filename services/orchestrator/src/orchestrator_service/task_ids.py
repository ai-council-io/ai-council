"""Deterministic Temporal workflow-id constructors (ADR-025).

Shared helpers so every caller — the orchestrator servicer (which starts
and signals workflows from gRPC handlers) and the poll sweep (which
signals them from inside another workflow) — constructs the same id
from the same inputs.  If the id format ever drifts between callers the
signal goes to a non-existent workflow and the failure is invisible
until an end-to-end test fails, which is exactly the class of bug
centralising the format prevents.

The module is deliberately lean (no workflow, proto, or grpc imports)
so the cost of importing it is minimal.  Workflow-side callers still
import it inside ``workflow.unsafe.imports_passed_through()`` to match
the project convention that all ``orchestrator_service.*`` imports
from workflow modules go through the sandbox gate (see every file in
``workflows/``).  Plain async callers (servicer) import it normally.
"""

from __future__ import annotations


def task_workflow_id(task_id: str) -> str:
    """Workflow id for ``TaskLifecycleWorkflow`` (T4.2, ADR-025).

    The lifecycle workflow is started with this id by
    ``OrchestratorService.StartTaskLifecycle`` (T4.2.a) and addressed by
    the same id from ``AbandonTask`` and the ``TaskMrPollSweepWorkflow``
    (T1.9.b).  Must be deterministic so no external registry is needed.
    """
    return f"task-lifecycle-{task_id}"
