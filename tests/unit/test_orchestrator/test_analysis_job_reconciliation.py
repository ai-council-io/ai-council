"""Every row the analysis-job sweep may and may not close.

The sweep writes a terminal status on somebody's analysis, so the interesting
surface is not "does it work" but "on what evidence does it write". One test per
branch of the decision, and — deliberately — a test for each way the evidence can
be MISSING, because those are the branches whose bug is invisible: a sweep that
closes a live run reports the same counters as one that closed a dead one.

The two seams that touch the network (``_open_jobs``, ``_close_job``) are
monkeypatched; the RPC wiring behind them is held by
``test_activity_budget_deadlines.py`` and by the live run. What is exercised here
is the judgement, including the exact sentence the row ends up carrying — the
reason a person reads when the analysis page finally says FAILED.
"""
from __future__ import annotations

import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from ai_council_proto.ai_council.state.v1 import AnalysisJob
from orchestrator_service.activities import analysis_job_reconciliation as mod
from orchestrator_service.analysis_request import ACTIVE_JOB_IDS_QUERY
from prometheus_client import REGISTRY
from temporalio.client import WorkflowExecutionStatus
from temporalio.service import RPCError, RPCStatusCode

PROJECT = "11111111-1111-1111-1111-111111111111"
JOB = "22222222-2222-2222-2222-222222222222"


def _job(job_id: str = JOB, project_id: str = PROJECT) -> AnalysisJob:
    return AnalysisJob(id=job_id, project_id=project_id)


def _not_found() -> RPCError:
    return RPCError("no such workflow", RPCStatusCode.NOT_FOUND, b"")


def _unavailable() -> RPCError:
    return RPCError("temporal down", RPCStatusCode.UNAVAILABLE, b"")


class _FakeDescription:
    """What ``describe()`` returns, down to the field the stall gate reads."""

    def __init__(
        self, status: WorkflowExecutionStatus, attempt: int = 1, run_id: str = "run-1",
    ) -> None:
        self.status = status
        self.run_id = run_id
        # ``object`` and not the synthesized type: one test replaces this with a
        # shape that has no ``pending_workflow_task`` at all, which is the case the
        # stall gate has to survive.
        self.raw_description: object = type(
            "_Raw", (), {"pending_workflow_task": type("_P", (), {"attempt": attempt})()},
        )()


class _FakeHandle:
    def __init__(
        self,
        description: _FakeDescription | BaseException | None,
        query_result: list[str] | BaseException | None = None,
        history: list[Any] | None = None,
    ) -> None:
        self._description = description
        self._query_result = query_result
        self._history = history or []

    async def describe(self) -> _FakeDescription:
        if isinstance(self._description, BaseException):
            raise self._description
        assert self._description is not None
        return self._description

    async def query(self, query: Any, *, result_type: Any = None) -> list[str]:
        assert (query, result_type) == (ACTIVE_JOB_IDS_QUERY, list[str]), (query, result_type)
        if isinstance(self._query_result, BaseException):
            raise self._query_result
        assert self._query_result is not None
        return self._query_result

    def fetch_history_events(self) -> AsyncIterator[Any]:
        async def _gen() -> AsyncIterator[Any]:
            for event in self._history:
                yield event

        return _gen()


class _FakeClient:
    """Routes by workflow id, because the sweep asks about two different things."""

    def __init__(
        self,
        analysis: _FakeHandle,
        queue: _FakeHandle | None = None,
    ) -> None:
        self._analysis = analysis
        self._queue = queue

    def get_workflow_handle(self, workflow_id: str, **_kwargs: Any) -> _FakeHandle:
        if workflow_id.startswith("analysis-queue-"):
            assert self._queue is not None, "the sweep asked the queue unexpectedly"
            return self._queue
        return self._analysis


def _task_failed_event(message: str) -> Any:
    """A history event shaped like ``WorkflowTaskFailed``."""
    failure = type("_F", (), {"message": message})()
    attributes = type("_A", (), {"failure": failure})()
    return type(
        "_E", (), {"workflow_task_failed_event_attributes": attributes},
    )()


@pytest.fixture()
def closed() -> list[tuple[str, str]]:
    return []


@pytest.fixture(autouse=True)
def _wire(
    monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
) -> None:
    async def _fake_close(job_id: str, reason: str) -> bool:
        closed.append((job_id, reason))
        return True

    monkeypatch.setattr(mod, "_close_job", _fake_close)
    monkeypatch.setattr(mod.settings, "analysis_job_stall_attempt_threshold", 5)


def _serve(
    monkeypatch: pytest.MonkeyPatch,
    jobs: list[AnalysisJob],
    client: _FakeClient | None,
) -> None:
    async def _fake_open_jobs(_age: int, _limit: int) -> list[AnalysisJob]:
        return jobs

    monkeypatch.setattr(mod, "_open_jobs", _fake_open_jobs)
    monkeypatch.setattr(mod, "_resolve_temporal_client", lambda: client)


@pytest.mark.asyncio
class TestAWorkflowThatEnded:
    """A closed workflow that never reported is the plain orphan case."""

    @pytest.mark.parametrize(
        ("status", "expected_word"),
        [
            (WorkflowExecutionStatus.TIMED_OUT, "timed out"),
            (WorkflowExecutionStatus.TERMINATED, "terminated"),
            (WorkflowExecutionStatus.FAILED, "failed"),
            (WorkflowExecutionStatus.CANCELED, "cancelled"),
            (WorkflowExecutionStatus.COMPLETED, "completed"),
        ],
    )
    async def test_the_row_is_closed_and_names_how_the_run_ended(
        self,
        monkeypatch: pytest.MonkeyPatch,
        closed: list[tuple[str, str]],
        status: WorkflowExecutionStatus,
        expected_word: str,
    ) -> None:
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(_FakeHandle(_FakeDescription(status, run_id="r-9"))),
        )
        result = await mod.reconcile_analysis_jobs()

        assert result.reaped == 1
        assert result.examined == 1
        job_id, reason = closed[0]
        assert job_id == JOB
        # The status is IN the sentence: "failed" with no cause is the thing
        # this sweep exists to stop producing.
        assert expected_word in reason
        assert "r-9" in reason

    async def test_a_run_that_handed_off_is_left_alone(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """CONTINUED_AS_NEW is a run that continues, not one that ended."""
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(
                    _FakeDescription(WorkflowExecutionStatus.CONTINUED_AS_NEW),
                ),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert closed == []
        assert result.skipped_running == 1


@pytest.mark.asyncio
class TestALiveWorkflow:
    async def test_a_healthy_run_is_never_touched(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(
                    _FakeDescription(WorkflowExecutionStatus.RUNNING, attempt=1),
                ),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert closed == []
        assert result.skipped_running == 1

    async def test_one_retry_is_not_a_stall(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """A worker restart costs attempt 2; that is not a broken run."""
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(
                    _FakeDescription(WorkflowExecutionStatus.RUNNING, attempt=2),
                ),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert closed == []
        assert result.skipped_running == 1

    async def test_a_stalled_run_is_closed_with_its_own_failure_text(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """The 2026-08-18 case: alive, retrying forever, reporting nothing.

        The message must come from the workflow's own last failure — "Failed
        decoding arguments" is what makes the row actionable, where "not
        progressing" would only restate the counter.
        """
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(
                    _FakeDescription(WorkflowExecutionStatus.RUNNING, attempt=15),
                    history=[
                        _task_failed_event("something older"),
                        _task_failed_event("Failed decoding arguments"),
                    ],
                ),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert result.stalled == 1
        assert result.reaped == 0
        _job_id, reason = closed[0]
        assert "15" in reason
        assert "Failed decoding arguments" in reason

    async def test_an_unreadable_history_still_closes_the_row(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """The attempt count is already evidence; the text is a bonus."""
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(
                    _FakeDescription(WorkflowExecutionStatus.RUNNING, attempt=9),
                    history=[],
                ),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert result.stalled == 1
        assert "9" in closed[0][1]

    async def test_an_unreadable_attempt_counter_reads_as_healthy(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """Guessing upwards on a shape we cannot read would close live runs."""
        description = _FakeDescription(WorkflowExecutionStatus.RUNNING)
        description.raw_description = object()  # no pending_workflow_task
        _serve(monkeypatch, [_job()], _FakeClient(_FakeHandle(description)))

        result = await mod.reconcile_analysis_jobs()

        assert closed == []
        assert result.skipped_running == 1


@pytest.mark.asyncio
class TestAMissingWorkflow:
    """No workflow by that id. Only the project's queue can say what it means."""

    async def test_a_job_the_queue_still_owns_is_never_reaped(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """A queued request has no child workflow yet — at any age."""
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(_not_found()),
                queue=_FakeHandle(None, query_result=[JOB]),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert closed == []
        assert result.skipped_queued == 1

    async def test_no_workflow_and_no_queue_means_the_job_was_lost(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(_not_found()),
                queue=_FakeHandle(None, query_result=_not_found()),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert result.reaped == 1
        assert "nothing was ever going to run it" in closed[0][1]

    async def test_a_live_queue_that_does_not_hold_the_job_says_so_differently(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """The common case for an old row, and it must not be described as the
        rare one.

        Its workflow ran and aged out of Temporal's retention while the project's
        queue is alive and busy with other work. Reporting that as "neither its
        workflow nor its project queue exists" states something false about a
        live queue — and the first live sweep wrote exactly that on 33 rows
        before this case was split out.
        """
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(_not_found()),
                queue=_FakeHandle(None, query_result=["some-other-job"]),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert result.reaped == 1
        reason = closed[0][1]
        assert "no longer in Temporal" in reason
        assert "nothing was ever going to run it" not in reason

    async def test_a_queue_that_cannot_answer_freezes_the_verdict(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """A zombied or unreachable queue is not evidence of anything."""
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(_not_found()),
                queue=_FakeHandle(None, query_result=_unavailable()),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert closed == []
        assert result.queue_unreachable == 1

    async def test_the_queue_is_asked_once_per_project(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        asked: list[str] = []

        class _CountingQueue(_FakeHandle):
            async def query(self, query: Any, *, result_type: Any = None) -> list[str]:
                assert (query, result_type) == (ACTIVE_JOB_IDS_QUERY, list[str])
                asked.append("q")
                return [JOB]

        jobs = [_job(), _job(job_id="33333333-3333-3333-3333-333333333333")]
        _serve(
            monkeypatch,
            jobs,
            _FakeClient(_FakeHandle(_not_found()), queue=_CountingQueue(None)),
        )
        result = await mod.reconcile_analysis_jobs()

        assert len(asked) == 1, "one query per project, not per row"
        assert result.skipped_queued == 1
        assert result.reaped == 1  # the second job is not in the queue's list


@pytest.mark.asyncio
class TestWhenNothingIsCertain:
    async def test_a_describe_failure_leaves_the_row_alone(
        self, monkeypatch: pytest.MonkeyPatch, closed: list[tuple[str, str]],
    ) -> None:
        """Temporal being unreachable must never read as "the workflow is gone"."""
        _serve(monkeypatch, [_job()], _FakeClient(_FakeHandle(_unavailable())))

        result = await mod.reconcile_analysis_jobs()

        assert closed == []
        assert result.uncertain == 1

    async def test_a_failed_write_is_counted_and_the_sweep_continues(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _refuse(_job_id: str, _reason: str) -> bool:
            return False

        monkeypatch.setattr(mod, "_close_job", _refuse)
        jobs = [_job(), _job(job_id="44444444-4444-4444-4444-444444444444")]
        _serve(
            monkeypatch,
            jobs,
            _FakeClient(
                _FakeHandle(_FakeDescription(WorkflowExecutionStatus.TIMED_OUT)),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert result.write_failed == 2
        assert result.reaped == 0
        assert result.affected_job_ids == []

    async def test_nothing_open_needs_no_temporal_client(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The common case must not fail for a reason that does not apply."""
        _serve(monkeypatch, [], None)

        result = await mod.reconcile_analysis_jobs()

        assert result.examined == 0

    async def test_a_missing_client_with_work_to_do_fails_loudly(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A silent no-op would hide a broken sweep exactly as long as it lasts."""
        _serve(monkeypatch, [_job()], None)

        with pytest.raises(RuntimeError, match="Temporal client unavailable"):
            await mod.reconcile_analysis_jobs()


@pytest.mark.asyncio
class TestTheIdListIsBounded:
    async def test_counts_stay_exact_while_the_id_list_is_capped(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        jobs = [_job(job_id=f"{i:08d}-0000-0000-0000-000000000000") for i in range(60)]
        _serve(
            monkeypatch,
            jobs,
            _FakeClient(
                _FakeHandle(_FakeDescription(WorkflowExecutionStatus.TIMED_OUT)),
            ),
        )
        result = await mod.reconcile_analysis_jobs()

        assert result.reaped == 60
        assert len(result.affected_job_ids) == mod._MAX_IDS_IN_OUTPUT


@pytest.mark.asyncio
class TestTheFindingsReachMetrics:
    """A finding that only exists in a log line is not a discovery channel.

    The row the sweep writes is the truth, and it is a pull surface: the
    2026-08-18 outage was found by a person opening a page. These assertions
    pin that the same facts also leave the process on ``/metrics``, which is the
    only surface an alert can read — measured as DELTAS, because Prometheus
    counters are process-global and other tests share them.
    """

    @staticmethod
    def _counter(name: str, labels: dict[str, str]) -> float:
        return REGISTRY.get_sample_value(name, labels) or 0.0

    async def test_a_reaped_row_increments_the_counter(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        before = self._counter(
            "ai_council_analysis_jobs_reconciled_total", {"outcome": "reaped"},
        )
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(_FakeDescription(WorkflowExecutionStatus.TIMED_OUT)),
            ),
        )
        await mod.reconcile_analysis_jobs()

        after = self._counter(
            "ai_council_analysis_jobs_reconciled_total", {"outcome": "reaped"},
        )
        assert after - before == 1.0

    async def test_blindness_is_published_separately_from_findings(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The dangerous silence gets its own series.

        A sweep that cannot see is indistinguishable, in the findings counter,
        from a sweep with nothing to find — so "I could not judge this row" must
        be countable on its own or the alert cannot tell health from blindness.
        """
        before_blind = self._counter(
            "ai_council_analysis_jobs_reconcile_blind_total", {"reason": "uncertain"},
        )
        before_found = self._counter(
            "ai_council_analysis_jobs_reconciled_total", {"outcome": "reaped"},
        )
        _serve(monkeypatch, [_job()], _FakeClient(_FakeHandle(_unavailable())))
        await mod.reconcile_analysis_jobs()

        assert self._counter(
            "ai_council_analysis_jobs_reconcile_blind_total", {"reason": "uncertain"},
        ) - before_blind == 1.0
        assert self._counter(
            "ai_council_analysis_jobs_reconciled_total", {"outcome": "reaped"},
        ) == before_found

    async def test_the_backlog_gauge_returns_to_zero(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A gauge stuck at its last non-zero value reports a drained backlog."""
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(
                _FakeHandle(_FakeDescription(WorkflowExecutionStatus.RUNNING)),
            ),
        )
        await mod.reconcile_analysis_jobs()
        assert REGISTRY.get_sample_value(
            "ai_council_analysis_jobs_open_beyond_floor",
        ) == 1.0

        _serve(monkeypatch, [], None)
        await mod.reconcile_analysis_jobs()
        assert REGISTRY.get_sample_value(
            "ai_council_analysis_jobs_open_beyond_floor",
        ) == 0.0


@pytest.mark.asyncio
class TestTheSweepSaysWhenItLastRan:
    """The one number here that can report the sweep's own death.

    WHY IT EXISTS, measured 2026-09-10. Every other counter this module
    publishes is refreshed BY a sweep, so none of them can say that sweeps
    stopped: a live orchestrator keeps exporting the last value on every scrape.
    `AnalysisReconciliationNotRunning` was written as
    `absent(ai_council_analysis_jobs_open_beyond_floor)` and therefore could not
    fire while the process lived — and the `analysis-job-reconciliation` schedule
    was dead from 2026-08-22 to 2026-09-10 with that series carrying thousands of
    samples a day throughout. Nineteen days, no alert, every unit test green.

    The alert's half of this is `infrastructure/configs/prometheus-rules/tests/
    analysis_liveness_test.yml`, which feeds promtool a present-but-frozen gauge
    and demands the alert fire.
    """

    @staticmethod
    def _stamp() -> float:
        return REGISTRY.get_sample_value(
            "ai_council_analysis_jobs_reconcile_last_success_timestamp_seconds",
        ) or 0.0

    async def test_a_pass_stamps_the_time_it_finished(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _serve(
            monkeypatch,
            [_job()],
            _FakeClient(_FakeHandle(_FakeDescription(WorkflowExecutionStatus.RUNNING))),
        )
        before = time.time()
        await mod.reconcile_analysis_jobs()
        assert before <= self._stamp() <= time.time() + 1.0

    async def test_a_sweep_that_found_nothing_still_stamps(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An empty sweep is a SUCCESSFUL sweep, and this is the branch whose bug
        would be invisible: stamping only when rows were judged makes the
        staleness alarm fire on a healthy, quiet installation — a false red that
        teaches everyone to ignore the one alert that matters."""
        _serve(monkeypatch, [], None)
        before = time.time()
        await mod.reconcile_analysis_jobs()
        assert before <= self._stamp() <= time.time() + 1.0

    async def test_a_second_pass_moves_the_stamp(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The discriminating control. A gauge written once and never again is
        exactly the defect this metric exists to end, and it satisfies both
        assertions above — only movement separates the two."""
        ticks = iter((1_000.0, 2_000.0))
        monkeypatch.setattr(mod.time, "time", lambda: next(ticks))

        _serve(monkeypatch, [], None)
        await mod.reconcile_analysis_jobs()
        first = self._stamp()
        await mod.reconcile_analysis_jobs()

        assert first == 1_000.0
        assert self._stamp() == 2_000.0
