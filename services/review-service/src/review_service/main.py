"""review-service entrypoint.

Boots a FastAPI health surface and a grpclib gRPC server hosting
:class:`ReviewServicer`. Mirrors docsource-service's main.

**The service is stateless.** Review state lives in the branch overlay and is
read through graph-service, so there is no database, no migration and no store
of its own — deliberately: a second answer to "is this line still alive" is the
defect `_drop_overlays_of_vanished` already answers once.

ONE graph channel for the process lifetime. A reader that opened its own would
be a second place deciding the transport deadline, which is how the shortest cap
comes to win silently.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging

import uvicorn
from ai_council_proto.ai_council.forge.v1 import ForgeServiceStub
from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI

from review_service.change_measurer import (
    MeasuredHunkReader,
    TemporalChangeMeasurer,
)
from review_service.config import settings
from review_service.dismissals import GraphReviewDismissals
from review_service.domain.review_settings import ReviewerOffer, ReviewSettings
from review_service.graph_reader import GraphReviewStateReader
from review_service.graph_writer import GraphReviewStateWriter
from review_service.group_judge import TemporalGroupJudge
from review_service.health import router as health_router
from review_service.host_models import TemporalModelCatalog
from review_service.knowledge_measurements import GraphKnowledgeMeasurements, GraphKnowledgeQueues
from review_service.overlay_demand import GraphOverlayDemand
from review_service.project_settings import StateProjectSettings
from review_service.publication import Publisher
from review_service.review_requests import StateReviewRequests
from review_service.rules_reader import ReviewRuleSetReader
from review_service.run_registry import ReviewRunRegistry
from review_service.runner import ReviewRunner
from review_service.second_pass_judge import TemporalSecondPassJudge
from review_service.servicer import ReviewServicer
from review_service.ticket_queues import StateTicketQueues

logger = logging.getLogger(__name__)


def create_app() -> FastAPI:
    app = FastAPI(
        title="Review Service",
        description="Automatic code review: a line's review state",
        version="0.1.0",
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


async def serve_http() -> None:
    config = uvicorn.Config(
        create_app(),
        host="0.0.0.0",
        port=settings.http_port,
        log_level=settings.log_level,
    )
    await uvicorn.Server(config).serve()


def build_servicer(
    graph_stub: GraphServiceStub,
    forge_stub: ForgeServiceStub,
    state_stub: StateServiceStub,
) -> ReviewServicer:
    """Compose the servicer this process serves, from its graph, forge and state channels.

    Split out of `main` so the COMPOSITION can be exercised without a socket.
    What a service is wired with is a decision of the same kind as what its code
    does — a `measurer=None` here is not a smaller feature, it is a road that
    answers "this installation cannot measure a branch" on every call — and until
    this was a function, nothing but a reading of `main` could say which pieces
    the shipped configuration actually gets.

    Every Temporal client below connects LAZILY, so building all of this touches
    no network: that is what makes the gate around it cheap and honest.
    """
    reader = GraphReviewStateReader(graph_stub)
    # Built ONCE and shared by every run; only the reviewer changes per request.
    # The judge holds a lazily-connected Temporal client on purpose: a service
    # that connected at boot could not start while Temporal was down, and reads
    # must be served regardless of whether anything can be reviewed right now.
    judge = TemporalGroupJudge(
        host=settings.temporal_host,
        namespace=settings.temporal_namespace,
        task_queue=settings.orchestrator_task_queue,
    )
    # Block B6's model half, built once beside the first-pass judge and for the
    # same reasons — lazy client, one instance shared by every run. Passing it is
    # what makes `may_publish_unconfirmed` reachable at all: with `None` here the
    # pass reports SKIPPED on every run, which is honest and is also the state
    # this deployment was stuck in before the judge existed.
    second_pass = TemporalSecondPassJudge(
        host=settings.temporal_host,
        namespace=settings.temporal_namespace,
        task_queue=settings.orchestrator_task_queue,
    )
    # The BRANCH road's two asks, both through one client. Built here for the
    # same reasons as the judges beside it — lazy connection, one instance shared
    # by every run — and held by TWO different components: the servicer asks what
    # changed, the runner asks for the material of a finding. Neither can reach
    # the other's question, so the two asks stay two.
    measurer = TemporalChangeMeasurer(
        host=settings.temporal_host,
        namespace=settings.temporal_namespace,
        task_queue=settings.orchestrator_task_queue,
    )
    # Addressless: `ReviewRunner` binds the run's own two ends to every read, so
    # a shared instance cannot serve one run the material of another.
    late_hunks = MeasuredHunkReader(measurer)
    rules = ReviewRuleSetReader(graph_stub)
    writer = GraphReviewStateWriter(graph_stub)

    def make_runner(*, settings: ReviewSettings) -> ReviewRunner:
        """One run's runner, signed by the reviewer the project chose (ADR-165).

        `review_service.runner.reviewer_for` is the only producer of a
        `ReviewerIdentity` in this service; the runner calls it per road, because
        which instruction the host activity sends — sighted or blind — is decided by
        the run's address, which only the road knows. So editing the prompt stales
        every unit instead of silently reusing verdicts obtained under different
        words (the AF-221 shape), and the model named here is the one the host
        worker runs.
        """
        return ReviewRunner(
            rules=rules,
            results=reader,
            writer=writer,
            judge=judge,
            model=settings.model,
            language=settings.language,
            second_pass=second_pass,
            # `None` on the supplied roads is not a degradation — their caller
            # handed the hunks over. This is the road that has none in hand.
            hunks=late_hunks,
        )

    return ReviewServicer(
        reader=reader,
        make_runner=make_runner,
        measurer=measurer,
        # Built HERE, beside the judges, because its lifetime is the process's:
        # a dispatched run is an `asyncio.Task` in this interpreter, and the
        # registry is the only thing that can say whether that task is still
        # going. Passed explicitly rather than left to the servicer's default so
        # that every collaborator this process serves with is visible in one
        # place — which is also what lets the wiring gate derive its subjects
        # from the constructor instead of enumerating them.
        runs=ReviewRunRegistry(),
        # Orders the analysis of a branch nobody has analysed, so the refusal
        # a review of it gets is followed by the analysis that ends it (ADR-146).
        overlays=GraphOverlayDemand(graph_stub),
        # Publishes into a merge request and reads what it already holds — the
        # merge request's own notes are the publication journal (design B7 rule 5).
        # Line comments are placed by the STORED review, read by the same reader the
        # state RPCs use (ADR-162).
        publisher=Publisher(forge_stub, reviews=reader),
        # Writes a person's "not an issue" beside the finding it marks (ADR-162).
        dismissals=GraphReviewDismissals(graph_stub),
        # Where the project's choice of model and language lives (ADR-165): read at
        # the start of every run, written by the settings page.
        project_settings=StateProjectSettings(state_stub),
        # What a project may choose from — this installation's models (ADR-166). Parsed
        # HERE, at startup: a list that cannot be read stops the service with the
        # variable's name instead of offering Claude ids to a gateway that runs Qwen.
        offer=ReviewerOffer.from_setting(settings.review_models),
        # Keeps a person's press that could not start a run yet, where the MR sweep
        # serves it and the page reads it back after a reload (ADR-184). The same
        # state-service channel the settings use: one channel per peer.
        review_requests=StateReviewRequests(state_stub),
        # How each knowledge reviewer measured on a project (R-KR-39): the model a project that
        # chose no knowledge reviewer gets is the best measured one, so its settings need it.
        knowledge_measurements=GraphKnowledgeMeasurements(graph_stub),
        knowledge_queues=GraphKnowledgeQueues(graph_stub),
        # What waits for a project's ticket distillation and what it spent today (KC-2.18): the
        # records and the journal are state-service's.
        ticket_queues=StateTicketQueues(state_stub),
    )


async def main() -> None:
    setup_tracing(settings)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
    )
    # Plain unary reads with no budget anywhere in the path: the generic default
    # is the liveness guard, and naming which of the four cases this is here is
    # what the budgeted-RPC rule asks for.
    graph_stub, graph_channel = create_stub(
        GraphServiceStub,
        f"{settings.graph_service_host}:{settings.graph_service_port}",
    )
    # Case 1 too: listing a merge request's notes and posting one are plain unary
    # calls with no budget in their path, so the generic deadline is the guard.
    forge_stub, forge_channel = create_stub(ForgeServiceStub, settings.forge_service_host)
    # Case 1 as well: reading a project and merging one settings section are plain
    # unary calls with no budget in their path (ADR-165).
    state_stub, state_channel = create_stub(StateServiceStub, settings.state_service_host)
    servicer = build_servicer(graph_stub, forge_stub, state_stub)
    # The installation's model list may be the host CLI's own (ADR-166): ask the host
    # worker, which is the only process that can read `~/.claude/settings.json`.
    # `AI_COUNCIL_REVIEW_MODELS` set explicitly disables the ask — a pinned list wins.
    # The refresher is a BACKGROUND task: a settings read never waits on Temporal, and
    # a failed ask keeps the last list (see `host_models`).
    catalog = TemporalModelCatalog(
        host=settings.temporal_host,
        namespace=settings.temporal_namespace,
        task_queue=settings.orchestrator_task_queue,
        fallback=servicer.offer,
        refresh_seconds=settings.claude_models_refresh_seconds,
        enabled=not settings.review_models.strip(),
    )
    refresh = asyncio.create_task(catalog.run(servicer.apply_offer), name="claude-models")
    try:
        await asyncio.gather(
            serve_grpc([servicer], port=settings.grpc_port),
            serve_http(),
        )
    finally:
        refresh.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await refresh
        await close_channel_safely(graph_channel)
        await close_channel_safely(forge_channel)
        await close_channel_safely(state_channel)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
