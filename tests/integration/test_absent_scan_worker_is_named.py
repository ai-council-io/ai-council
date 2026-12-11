"""An analysis must not hang when a scan flavor's worker is simply absent.

Separated from ``tests/unit/test_orchestrator/test_analyze_project_external_sources.py``
for WALL-CLOCK, not for Docker — it needs no container, only the in-process
Temporal test server. The test server cannot skip time while an activity task is
pending, because it has no way to know that a worker will never arrive, so
verifying a sixty-second queue budget costs sixty real seconds. That is too slow
for the unit suite and too valuable to drop: the fast structural guard lives
there (``test_the_probe_bounds_the_time_it_waits_for_a_poller``), and this is the
end-to-end proof that the bound produces the intended verdict.

The incident: 2026-08-10, project ``b4000000``. ``describe_scan_worker`` sat in
state ``Scheduled`` for over an hour against an offline ``dotnet-fw`` box — the
hand-deployed Windows machine — and would have sat there until the workflow
expired four hours in. The probe carried only a ``start_to_close_timeout``, which
does not start counting until a worker PICKS THE TASK UP.

Note this is a different failure from an out-of-date worker, which the unit suite
covers: an old worker IS polling, so Temporal fails the task against it for the
missing registration, in milliseconds. An absent worker leaves nobody to fail it
against.
"""
from __future__ import annotations

import asyncio

import pytest
from orchestrator_service.workflows.source_scan import legacy_scan_route
from temporalio.testing import WorkflowEnvironment

from tests.unit.test_orchestrator.test_analyze_project_external_sources import (
    _calls,
    _input,
    _run,
    _selections,
)

#: The budget is 60 s; allow the run its full cost plus room for worker startup
#: before calling it a hang. This guard is what turns a regression into a failing
#: test instead of a suite that never finishes.
_HANG_GUARD_SECONDS = 180


@pytest.fixture(autouse=True)
def _reset() -> None:
    _calls.clear()
    _selections.clear()


@pytest.mark.asyncio
async def test_an_absent_worker_is_named_rather_than_waited_for() -> None:
    """No worker on the queue ends in a verdict naming it, never a silent wait."""
    _selections.append({
        "source_id": "sonarqube", "project_key": "k", "scan": "true",
        "flavor": "dotnet", "language": "csharp", "build_command": "",
    })

    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await asyncio.wait_for(
            _run(env, _input("p-absent-worker"), dotnet_worker_absent=True),
            timeout=_HANG_GUARD_SECONDS,
        )

    # Degraded, never silent: the run finishes and carries the reason.
    assert out.status == "completed_with_errors"
    message = " ".join(out.errors)
    # Names the queue, so the reader knows WHICH worker to go and start.
    assert "ai-council-scan-dotnet" in message
    # Nobody polled at all, so the worker is ABSENT, not old: the record carries the route's
    # remedy for an absent worker and not its remedy for an old one. Both are asked of the
    # PRODUCER — a check spelled in the words of one text stayed green with the other appended
    # (mutation, 2026-09-17). What SonarQube's remedies say is checked with the paid build.
    remedy = legacy_scan_route({"flavor": "dotnet"}).remedy
    assert "predates" not in message
    assert remedy.not_polling in message
    assert remedy.out_of_date not in message
    # The scan never ran: asking first is the whole point of the pre-flight.
    assert "scan_dotnet" not in _calls
