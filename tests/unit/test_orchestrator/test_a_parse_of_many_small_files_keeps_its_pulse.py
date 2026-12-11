"""A parse of thousands of small files keeps its heartbeat without flooding it, and a parse that
fails says what failed (found by the review load run, ADR-169).

The ten-times review world (2 700 + 2 940 small Python files) failed its analysis in one second:
``Parse error: `` — and nothing after the colon. `parse_project` heartbeated once per streamed
file. Temporal's SDK queues heartbeat details locally (a queue of 1 000, temporalio 1.31.0) and
drains it from a task that runs only when the activity yields to the event loop; a parser that
streams small files faster than they are read hands the loop messages that are already buffered,
so the `async for` never suspends, the thousand-and-first beat raises ``asyncio.QueueFull``, and
``str(QueueFull())`` is the empty string the job record then carried.

Held here, through a REAL worker on Temporal's test server — the queue belongs to the SDK's
worker, so a fake activity environment could not show it:

* a stream of five thousand files that never suspends is parsed to the end;
* a failure whose exception carries no message is recorded by its class.

**What this does NOT show.** Whether the other heartbeating activities are safe: those found by
the gate below heartbeat on a timer, and helpers handed a heartbeat as a callback (the branch
sweep's `_beat`) are called between awaited git processes — neither is a stream read here.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from ai_council_proto.ai_council.parser.v1 import ParseProjectResponse
from orchestrator_service.activities import parse
from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

QUEUE = "parse-pulse-test"

#: More than the SDK's local heartbeat queue holds (1 000), and than a beat per file could.
_FILES = 5_000


class _Channel:
    def close(self) -> None:
        return None


class _Stub:
    def __init__(self, *, files: int, fail_with: BaseException | None) -> None:
        self._files = files
        self._fail_with = fail_with

    async def parse_project(self, _request: object) -> AsyncIterator[ParseProjectResponse]:
        # Never suspends: every message is "already buffered", as a fast parser's stream is.
        for _ in range(self._files):
            yield ParseProjectResponse()
        if self._fail_with is not None:
            raise self._fail_with


@workflow.defn(name="ParsePulseTestWorkflow")
class ParsePulseTestWorkflow:
    @workflow.run
    async def run(self) -> dict[str, Any]:
        return await workflow.execute_activity(
            parse.parse_project,
            args=["p", "/clones/p", []],
            start_to_close_timeout=timedelta(minutes=5),
            heartbeat_timeout=timedelta(minutes=1),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


async def _parse(monkeypatch: pytest.MonkeyPatch, *, files: int,
                 fail_with: BaseException | None = None) -> dict[str, Any]:
    monkeypatch.setattr(
        parse, "create_stub",
        lambda *_a, **_k: (_Stub(files=files, fail_with=fail_with), _Channel()),
    )

    async def _close(_channel: object) -> None:
        return None

    monkeypatch.setattr(parse, "close_channel_safely", _close)
    async with await WorkflowEnvironment.start_time_skipping() as env:
        worker = Worker(
            env.client, task_queue=QUEUE, workflows=[ParsePulseTestWorkflow],
            activities=[parse.parse_project], workflow_runner=UnsandboxedWorkflowRunner(),
        )
        async with worker:
            return await env.client.execute_workflow(
                ParsePulseTestWorkflow.run, id=f"parse-pulse-{uuid.uuid4()}", task_queue=QUEUE,
                execution_timeout=timedelta(minutes=2),
            )


@pytest.mark.asyncio
async def test_five_thousand_files_that_never_yield_are_parsed_to_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = await _parse(monkeypatch, files=_FILES)

    assert result.get("success") is True, result
    assert result["file_count"] == _FILES


@pytest.mark.asyncio
async def test_a_failure_with_no_message_is_recorded_by_its_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = await _parse(monkeypatch, files=3, fail_with=TimeoutError())

    assert result.get("success") is False
    assert "TimeoutError" in result["error"], result
