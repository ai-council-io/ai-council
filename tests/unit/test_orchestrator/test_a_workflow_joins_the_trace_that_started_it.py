"""An activity continues the trace of the request that started its workflow — inside the sandbox.

WHAT THIS DOES NOT DO: it builds its own client, so it says nothing about whether a service passes
the interceptor (``test_every_service_starts_tracing.py`` does). It pins the risk of passing it:
the orchestrator's worker runs workflows in Temporal's DEFAULT sandbox, which does not pass
``opentelemetry`` through, and a workflow that cannot import its tracing fails every task it runs.

## Why it exists

Tracing was switched on across the stack on 2026-09-15 after it had never run (see
``test_a_trace_crosses_the_grpc_hop.py``). The Temporal hop is the one where turning it on can
break work rather than merely fail to observe it, so it is proven on the real sandboxed runner
before any worker gets the interceptor.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from tests.unit.test_orchestrator._traced_workflow import TracedEchoWorkflow, traced_echo


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    provider = trace.get_tracer_provider()
    if not isinstance(provider, TracerProvider):
        provider = TracerProvider()
        trace.set_tracer_provider(provider)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield exporter
    exporter.shutdown()


async def _run_echo(env: WorkflowEnvironment, *, traced: bool) -> tuple[str, int]:
    """Start the workflow inside a request span; return its result and that span's trace id."""
    config = env.client.config()
    if traced:
        config["interceptors"] = [TracingInterceptor()]
    client = Client(**config)
    queue = f"traced-echo-{uuid.uuid4().hex}"
    async with Worker(client, task_queue=queue, workflows=[TracedEchoWorkflow], activities=[traced_echo]):
        with trace.get_tracer("test").start_as_current_span("request") as request:
            result = await client.execute_workflow(
                TracedEchoWorkflow.run, "ping", id=f"traced-echo-{uuid.uuid4().hex}", task_queue=queue,
            )
    return result, request.get_span_context().trace_id


@pytest.mark.asyncio
async def test_an_activity_joins_the_trace_that_started_its_workflow(spans: InMemorySpanExporter) -> None:
    async with await WorkflowEnvironment.start_time_skipping() as env:
        result, trace_id = await _run_echo(env, traced=True)

    assert result == "ping", "the sandboxed workflow did not complete with tracing on"
    activity_spans = [s for s in spans.get_finished_spans() if s.name == "RunActivity:traced_echo"]
    assert len(activity_spans) == 1, [s.name for s in spans.get_finished_spans()]
    context = activity_spans[0].context
    assert context is not None
    assert context.trace_id == trace_id, "the activity started a trace of its own"


@pytest.mark.asyncio
async def test_without_the_interceptor_the_activity_is_not_in_any_trace(spans: InMemorySpanExporter) -> None:
    """CONTROL: the span above must come from the interceptor, not from something else in the path."""
    async with await WorkflowEnvironment.start_time_skipping() as env:
        result, _ = await _run_echo(env, traced=False)

    assert result == "ping"
    assert [s.name for s in spans.get_finished_spans() if s.name.startswith("RunActivity")] == []
