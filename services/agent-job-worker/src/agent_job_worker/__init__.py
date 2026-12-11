"""agent-job-worker — host-side runner for internal/service LLM-agent jobs (ADR-055).

A single Temporal worker on the HOST that advertises host-only activities (they
need the local ``claude`` binary + vendor OAuth) on the shared
``ai-council-orchestrator`` queue. Orchestrator workflows dispatch to them BY
NAME — no compile-time coupling either way.

Multi-consumer by design. Adding a new service job (e.g. ticket distillation,
ADR-056) is a self-contained drop-in — NO edit to any shared file:

  1. Add ``agent_job_worker/activities/<job>.py`` with an activity marked::

        @register_host_activity
        @activity.defn(name="run_<job>")
        async def run_<job>(...): ...

  2. Reuse the generic ``claude -p`` machinery in
     :mod:`agent_job_worker.agent_runner` (``run_agent`` + ``find_summary``);
     supply only the job's prompt, tool allowlist, and JSON-summary schema.

``main.build_worker`` auto-discovers every module in ``activities/`` via the
:mod:`agent_job_worker.registry`, so two jobs never touch the same ``Worker(...)``
call or import list.
"""
from __future__ import annotations
