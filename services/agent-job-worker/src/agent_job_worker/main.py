"""Entry point for the host-side agent-job-worker (ADR-055).

Polls the host-jobs task queue and advertises the host-only activities that need the local
``claude`` binary + vendor OAuth: the jobs discovered in ``agent_job_worker.activities``, then the
ones the build's extension adds (`extension.AgentJobWorkerExtension`, ADR-230).

The workflows live in orchestrator-service and dispatch to these activities by
NAME — no compile-time coupling in either direction.
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal
from datetime import timedelta
from typing import Any

from ai_council_shared.claude_cli_calls import ClaudeCallMeter, serve_metrics
from ai_council_shared.extensions import load_extension
from ai_council_shared.host_claude import read_host_claude_settings
from temporalio.client import Client
from temporalio.worker import Worker

from agent_job_worker import agent_runner
from agent_job_worker.config import settings
from agent_job_worker.extension import AgentJobWorkerExtension
from agent_job_worker.heartbeat import BEAT_EVERY_S, HeartbeatInterceptor
from agent_job_worker.registry import collect_host_activities

logger = logging.getLogger(__name__)

#: The model every job asks for when neither the operator nor the host's Claude CLI
#: names one. Kept as the long-standing default rather than "whatever the CLI picks".
FALLBACK_CLAUDE_MODEL = "claude-sonnet-5"


def resolve_claude_model(configured: str) -> tuple[str, str]:
    """The model every job asks for, and a human-readable answer to "from where".

    The precedence is the operator's explicit setting, the ``ANTHROPIC_MODEL``
    already exported to this process (the distribution mirrors it into the worker's
    env file), the host CLI's own ``ANTHROPIC_MODEL``, then
    :data:`FALLBACK_CLAUDE_MODEL`. The process env sits above the file because it is
    the more deliberate statement — it is what the installer wrote — and the CLI
    itself applies its environment over its settings file.

    This is the worker's half of the rule that a job must run the model the
    operator's CLI runs: the ``--model`` flag beats ``ANTHROPIC_MODEL``, so leaving
    it at a built-in id makes every job ask an operator gateway for a model it does
    not serve.

    ``configured`` comes from ``AI_COUNCIL_CLAUDE_MODEL``. The source is returned
    rather than logged here so the start-up line can say it once, where an operator
    looks after a restart.
    """
    explicit = configured.strip()
    if explicit:
        return explicit, "AI_COUNCIL_CLAUDE_MODEL"
    exported = (os.environ.get("ANTHROPIC_MODEL") or "").strip()
    if exported:
        return exported, "ANTHROPIC_MODEL in the worker's environment"
    host = read_host_claude_settings()
    if host.problem:
        logger.warning(
            "Cannot read the host's Claude settings at %s (%s) — jobs run with the "
            "built-in model", host.path, host.problem,
        )
    named = host.primary_model("")
    if named:
        return named, str(host.path)
    return FALLBACK_CLAUDE_MODEL, "the built-in default"


async def build_worker(client: Client, extension: AgentJobWorkerExtension) -> Worker:
    # Open activities are auto-discovered from ``agent_job_worker.activities`` — a new
    # service job just drops a module there with @register_host_activity; no edit
    # to this file (zero merge-conflict surface between jobs). See registry.py. The build's
    # extension's activities follow; Temporal refuses one named like an open job.
    #
    # Every one of them heartbeats (`heartbeat.HeartbeatInterceptor`), and the SDK may send a beat
    # as often as one is made: the server's "I no longer hold this attempt" travels back only on a
    # heartbeat's answer, and a job that never hears it spends the model on a reply nobody takes.
    return Worker(
        client,
        task_queue=settings.task_queue,
        activities=[*collect_host_activities(), *extension.activities()],
        interceptors=[HeartbeatInterceptor()],
        default_heartbeat_throttle_interval=timedelta(seconds=BEAT_EVERY_S),
    )


async def main() -> None:
    # First, before any side effect: an extension that does not load stops the worker here.
    extension = load_extension("agent_job_worker", AgentJobWorkerExtension)
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Resolve ONCE, before any activity can read the value: a settings file that changes while the
    # worker runs is picked up by the NEXT start, never halfway through a batch. The environment
    # handed to every child is still read per spawn (agent_runner), so the credential is current.
    settings.claude_model, model_source = resolve_claude_model(settings.claude_model)
    start_call_metrics(settings.metrics_host, settings.metrics_port)
    logger.info(
        "Starting %s: temporal=%s namespace=%s queue=%s model=%s (from %s)",
        settings.service_name, settings.temporal_host, settings.temporal_namespace,
        settings.task_queue, settings.claude_model, model_source,
    )
    client = await Client.connect(
        settings.temporal_host, namespace=settings.temporal_namespace,
    )
    worker = await build_worker(client, extension)

    stop_event = asyncio.Event()

    def _handle_signal(*_args: Any) -> None:  # noqa: ANN401 — signal handler proto
        logger.info("Shutdown signal received")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, _handle_signal)

    async with worker:
        logger.info("Worker ready; waiting for tasks on %s", settings.task_queue)
        await stop_event.wait()
        logger.info("Worker shutting down")


def start_call_metrics(host: str, port: int) -> None:
    """Count how every `claude` run of this worker ends, and publish the counts (RN-1.0)."""
    agent_runner.count_calls_with(ClaudeCallMeter(settings.service_name))
    if port:
        serve_metrics(host, port)
        logger.info("claude run counts published on %s:%d/metrics", host, port)


def run() -> None:
    asyncio.run(main())


if __name__ == "__main__":
    run()
