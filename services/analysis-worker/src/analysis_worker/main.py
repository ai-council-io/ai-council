from __future__ import annotations

import asyncio
import io
import logging
import signal
from collections.abc import Callable

import uvicorn
from ai_council_shared.extensions import load_extension
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.worker import Worker

from analysis_worker.activities.external_analysis import ExternalAnalysisActivities
from analysis_worker.activities.full_analysis import run_full_analysis
from analysis_worker.activities.vectorize import vectorize_project
from analysis_worker.batch import run_batch_analysis
from analysis_worker.branch_overlay import run_branch_overlay_analysis
from analysis_worker.config import settings
from analysis_worker.extension import AnalysisWorkerExtension
from analysis_worker.external_source_table import OPEN_SOURCES, SourceTable, table_with
from analysis_worker.health import router as health_router
from analysis_worker.health import set_temporal_client
from analysis_worker.hot import run_hot_analysis
from analysis_worker.routes.analysis_sources import install_sources
from analysis_worker.routes.analysis_sources import router as analysis_sources_router
from analysis_worker.routes.reanalyze import router as reanalyze_router
from analysis_worker.source_health import run_source_health_loop
from analysis_worker.task_snapshot import run_task_snapshot_analysis

logger = logging.getLogger(__name__)


def _dump_asyncio_tasks() -> None:
    """Log the stack of every live asyncio task (SIGUSR1 handler).

    A thread dump (py-spy) only shows the event loop parked in ``select`` — it
    cannot reveal which coroutine is suspended on an ``await``. This dumps the
    actual task stacks so a hang (e.g. a store step that never returns) can be
    pinned to an exact line in production: ``kill -USR1 <pid>`` and read the log.
    """
    try:
        tasks = asyncio.all_tasks()
    except RuntimeError:
        logger.warning("SIGUSR1 task dump: no running event loop")
        return
    logger.warning("=== SIGUSR1 asyncio task dump: %d task(s) ===", len(tasks))
    for i, task in enumerate(tasks, 1):
        buf = io.StringIO()
        try:
            task.print_stack(file=buf)
        except Exception as exc:  # noqa: BLE001 — diagnostics must never raise
            buf.write(f"<failed to format stack: {exc!r}>")
        logger.warning("--- task %d/%d %r ---\n%s", i, len(tasks), task, buf.getvalue())
    logger.warning("=== SIGUSR1 asyncio task dump: end ===")


def create_app(sources: SourceTable) -> FastAPI:
    """Create FastAPI application for health endpoints."""
    app = FastAPI(
        title="Analysis Worker",
        description="Code analysis worker (Temporal activities)",
        version="0.1.0",
    )
    install_sources(app, sources)
    app.include_router(health_router)
    app.include_router(reanalyze_router)
    app.include_router(analysis_sources_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


def worker_activities(sources: SourceTable) -> list[Callable[..., object]]:
    """Every activity this worker registers; the external-analysis ones hold the build's table."""
    external = ExternalAnalysisActivities(sources)
    return [
        run_full_analysis,
        run_hot_analysis,
        run_batch_analysis,
        vectorize_project,
        run_task_snapshot_analysis,
        run_branch_overlay_analysis,
        external.get_enabled_external_sources,
        external.run_external_analysis,
    ]


async def run_temporal_worker(sources: SourceTable) -> None:
    """Start the Temporal activity worker."""
    logger.info("Connecting to Temporal: %s", settings.temporal_host)

    client = await Client.connect(
        settings.temporal_host,
        namespace=settings.temporal_namespace,
        interceptors=[TracingInterceptor()],
    )
    set_temporal_client(client)

    worker = Worker(
        client,
        task_queue=settings.task_queue,
        activities=worker_activities(sources),
    )

    logger.info("Temporal activity worker started: queue=%s", settings.task_queue)
    await worker.run()


async def serve_http(sources: SourceTable) -> None:
    """Start the HTTP server for health endpoints."""
    app = create_app(sources)
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=settings.http_port,
        log_level="info",
    )
    server = uvicorn.Server(config)
    await server.serve()


async def main() -> None:
    """Start Temporal worker and HTTP server concurrently."""
    # First, before anything starts: an extension that is installed and cannot be
    # loaded stops the service here (ADR-230).
    extension = load_extension("analysis_worker", AnalysisWorkerExtension)
    sources = table_with(OPEN_SOURCES, extension.external_sources())
    logging.basicConfig(level=logging.INFO)
    setup_tracing(settings)
    logger.info(
        "Starting %s: HTTP=%d, Temporal=%s, queue=%s",
        settings.service_name,
        settings.http_port,
        settings.temporal_host,
        settings.task_queue,
    )
    # SIGUSR1 → dump asyncio task stacks (hang diagnostics; see _dump_asyncio_tasks).
    try:
        asyncio.get_running_loop().add_signal_handler(
            signal.SIGUSR1, _dump_asyncio_tasks,
        )
    except (NotImplementedError, RuntimeError):  # pragma: no cover — non-unix / no loop
        logger.warning("Could not install SIGUSR1 task-dump handler")
    await asyncio.gather(
        run_temporal_worker(sources),
        serve_http(sources),
        # Watches every external analysis source with the scanner's own probe, so a
        # dead token reaches System Health instead of three weeks of failed scans.
        run_source_health_loop(sources),
    )


if __name__ == "__main__":
    asyncio.run(main())
