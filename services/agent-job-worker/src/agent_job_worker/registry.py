"""Host-activity registry for the multi-consumer agent-job-worker (ADR-055).

Each service job (document ingest, ticket distillation, …) lives in its OWN
module under ``agent_job_worker.activities`` and marks its Temporal activity
with BOTH ``@activity.defn(name=...)`` and ``@register_host_activity``. At
startup :func:`collect_host_activities` imports every module in that package so
their decorators run, then returns the aggregated list for the Worker.

Why a registry + auto-discovery rather than a hard-coded list in ``main.py``:
adding a second job is then "drop a new module in ``activities/``" with ZERO
edits to any shared file — no two agents ever touch the same ``Worker(...)``
call or import list, so there is no merge-conflict surface between the
document-source and ticketing (ADR-056) work that both plug in here.
"""
from __future__ import annotations

import importlib
import logging
import pkgutil
from collections.abc import Callable
from typing import TypeVar

logger = logging.getLogger(__name__)

_HOST_ACTIVITIES: list[Callable] = []

F = TypeVar("F", bound=Callable)


def register_host_activity(fn: F) -> F:
    """Register a Temporal activity to be served by the worker.

    Apply BELOW ``@activity.defn`` so the wrapped activity function (the one
    Temporal recognises) is what gets registered::

        @register_host_activity
        @activity.defn(name="run_document_ingest")
        async def run_document_ingest(...): ...
    """
    if fn not in _HOST_ACTIVITIES:
        _HOST_ACTIVITIES.append(fn)
    return fn


def collect_host_activities() -> list[Callable]:
    """Import every ``agent_job_worker.activities`` submodule (so registrations
    run) and return the aggregated activity list."""
    from agent_job_worker import activities as pkg

    for module in pkgutil.iter_modules(pkg.__path__):
        if module.name.startswith("_"):
            continue
        importlib.import_module(f"{pkg.__name__}.{module.name}")
    logger.info(
        "Registered %d host activities: %s",
        len(_HOST_ACTIVITIES),
        [getattr(a, "__name__", repr(a)) for a in _HOST_ACTIVITIES],
    )
    return list(_HOST_ACTIVITIES)


__all__ = ["collect_host_activities", "register_host_activity"]
