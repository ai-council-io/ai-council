"""Reading Temporal's transport errors, in one place.

A tiny module with no heavy imports, so both async service code and Temporal
activities can use it without dragging the servicer's import graph along —
the same reason ``task_ids.py`` exists.

It holds ONE decision: what "that workflow does not exist" looks like on the
wire. Two callers now answer questions that hinge on it (cancellation walks a
workflow that may already be gone; the analysis-job reconciliation sweep treats
absence as evidence that a row is orphaned), and two copies of a status check
are two answers to one question.
"""
from __future__ import annotations

from temporalio.service import RPCError, RPCStatusCode


def is_workflow_not_found(exc: BaseException) -> bool:
    """True iff ``exc`` is a Temporal ``RPCError`` with NOT_FOUND status.

    In temporalio 1.23 there is no dedicated ``WorkflowNotFoundError`` class — a
    request that targets a terminated / never-started workflow surfaces as
    ``temporalio.service.RPCError`` with ``status == RPCStatusCode.NOT_FOUND``.
    Earlier callsites matched the error class by ``type(exc).__name__ in
    ("RPCError", "WorkflowNotFoundError")``, which (a) had a dead
    ``"WorkflowNotFoundError"`` branch and (b) silently downgraded any other
    RPCError status (UNAVAILABLE / INTERNAL / etc.) to the "workflow gone"
    outcome — masking real Temporal outages as terminal workflow state.

    Using isinstance + an explicit status check makes the semantics
    surface-true: only NOT_FOUND maps to "the workflow is gone". Other RPCErrors
    are a different fact and must reach the caller as one — the reconciliation
    sweep in particular writes a terminal job status off this answer, so
    "Temporal is unreachable" must never read as "the workflow is gone".
    """
    return isinstance(exc, RPCError) and exc.status == RPCStatusCode.NOT_FOUND
