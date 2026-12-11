"""The end of an analysis tells the graph which commit it read (KR-66).

`record_what_the_analysis_described` is the workflow's last write to the graph. It spends a patch
marker and an activity, so these tests drive it inside a real Temporal workflow and pin what it
sends: the commit each repository was READ at, never the commit the request named.

What they do NOT see:
- where `AnalyzeProjectWorkflow.run` calls it, and that the commits it is handed are the ones the
  preparation step read — ``test_analyze_project_clone_e2e.py`` runs both for real, and the replay
  pair ``analyze_multirepo_full_v4.json`` / ``analyze_multirepo_start_commits_in_flight.json`` holds
  the command's place;
- the activity itself — ``tests/unit/test_contracts/
  test_the_commit_an_analysis_read_reaches_the_base_line.py``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest
from orchestrator_service.activities.prepare_project_root import RepoToPrepare
from orchestrator_service.analysis_request import AnalyzeProjectInput
from orchestrator_service.workflows.described_commit_step import record_what_the_analysis_described
from temporalio import activity, workflow
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError, CancelledError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

pytestmark = pytest.mark.asyncio

QUEUE = "test-end-of-analysis"
PROJECT = "proj-1"
READ_API, READ_WEB = "a" * 40, "b" * 40
NAMED_BY_THE_REQUEST = "f" * 40


@dataclass
class _End:
    input: AnalyzeProjectInput
    start_commits: dict[str, dict[str, str]] = field(default_factory=dict)


@workflow.defn(name="EndOfAnalysis", sandboxed=False)
class _EndOfAnalysis:
    """The step alone. Not sandboxed: the sandbox re-imports the defining module, a pytest one."""

    @workflow.run
    async def run(self, end: _End) -> list[str]:
        return await record_what_the_analysis_described(end.input, end.start_commits)


class _Graph:
    """graph-service as the activity's far side: what it was told, and how it answers."""

    def __init__(self, *failures: BaseException, holds: bool = False) -> None:
        self.told: list[tuple[str, dict[str, str]]] = []
        self.failures = list(failures)
        self.holds = holds
        self.entered = asyncio.Event()
        self.released = asyncio.Event()

    def activity(self) -> Any:  # noqa: ANN401
        @activity.defn(name="record_described_commits")
        async def record_described_commits(project_id: str, commits: dict[str, str]) -> dict[str, Any]:
            self.told.append((project_id, commits))
            self.entered.set()
            if self.holds:
                await self.released.wait()
            if self.failures:
                raise self.failures.pop(0)
            return {"recorded_repo_ids": sorted(commits), "without_base_line": []}

        return record_described_commits


def _repo(name: str, repository_id: str) -> RepoToPrepare:
    return RepoToPrepare(name=name, provider="local", repository_id=repository_id, branch="main")


def _analysis(*repos: RepoToPrepare, repos_resolved: bool = True) -> AnalyzeProjectInput:
    return AnalyzeProjectInput(
        project_id=PROJECT, repository_url="", commit_sha=NAMED_BY_THE_REQUEST,
        repos=list(repos), repos_resolved=repos_resolved,
    )


def _read_at(**commits: str) -> dict[str, dict[str, str]]:
    """What the workflow keeps of the preparation step, by repository name."""
    return {
        name: {"sha": sha, "subject": "a subject", "committed_at": "2026-11-23T10:00:00+00:00"}
        for name, sha in commits.items()
    }


async def _ends(graph: _Graph, end: _End) -> list[str]:
    async with (
        await WorkflowEnvironment.start_time_skipping() as env,
        Worker(env.client, task_queue=QUEUE, workflows=[_EndOfAnalysis], activities=[graph.activity()]),
    ):
        return await env.client.execute_workflow(_EndOfAnalysis.run, end, id="end-of-analysis", task_queue=QUEUE)


class TestWhatTheGraphIsTold:
    async def test_each_repository_at_the_commit_it_was_read_at_not_the_one_the_request_named(self) -> None:
        graph = _Graph()

        errors = await _ends(graph, _End(
            _analysis(_repo("api", "repo-api"), _repo("web", "repo-web")), _read_at(api=READ_API, web=READ_WEB),
        ))

        assert errors == []
        assert graph.told == [(PROJECT, {"repo-api": READ_API, "repo-web": READ_WEB})]

    async def test_a_repository_with_no_id_or_no_commit_read_is_left_out(self) -> None:
        graph = _Graph()

        await _ends(graph, _End(
            _analysis(_repo("api", "repo-api"), _repo("docs", ""), _repo("not-a-work-tree", "repo-plain")),
            _read_at(api=READ_API, docs=READ_WEB),
        ))

        assert graph.told == [(PROJECT, {"repo-api": READ_API})]

    async def test_with_no_commit_read_nothing_is_said(self) -> None:
        graph = _Graph()

        errors = await _ends(graph, _End(_analysis(_repo("api", "repo-api"))))

        assert (errors, graph.told) == ([], [])

    async def test_an_input_that_says_its_repositories_are_not_resolved_says_nothing(self) -> None:
        graph = _Graph()

        errors = await _ends(graph, _End(
            _analysis(_repo("api", "repo-api"), repos_resolved=False), _read_at(api=READ_API),
        ))

        assert (errors, graph.told) == ([], [])


class TestWhenTheGraphCannotBeTold:
    async def test_the_cause_goes_into_the_errors_of_the_job(self) -> None:
        graph = _Graph(ApplicationError("graph-service is away", non_retryable=True))

        errors = await _ends(graph, _End(_analysis(_repo("api", "repo-api")), _read_at(api=READ_API)))

        (error,) = errors
        assert error.startswith("Recording the analysed commit failed: ")
        assert "graph-service is away" in error

    async def test_a_passing_failure_is_tried_again(self) -> None:
        graph = _Graph(ApplicationError("a blip"), ApplicationError("a blip"))

        errors = await _ends(graph, _End(_analysis(_repo("api", "repo-api")), _read_at(api=READ_API)))

        assert errors == []
        assert len(graph.told) == 3

    async def test_a_lasting_failure_stops_at_the_third_attempt(self) -> None:
        graph = _Graph(*(ApplicationError("still away") for _ in range(5)))

        errors = await _ends(graph, _End(_analysis(_repo("api", "repo-api")), _read_at(api=READ_API)))

        assert len(errors) == 1
        assert len(graph.told) == 3

    async def test_a_cancelled_analysis_stays_cancelled(self) -> None:
        graph = _Graph(holds=True)
        end = _End(_analysis(_repo("api", "repo-api")), _read_at(api=READ_API))

        async with (
            await WorkflowEnvironment.start_time_skipping() as env,
            Worker(env.client, task_queue=QUEUE, workflows=[_EndOfAnalysis], activities=[graph.activity()]),
        ):
            handle = await env.client.start_workflow(
                _EndOfAnalysis.run, end, id="end-of-analysis-cancelled", task_queue=QUEUE,
            )
            await asyncio.wait_for(graph.entered.wait(), timeout=30)
            await handle.cancel()
            try:
                with pytest.raises(WorkflowFailureError) as failure:
                    await handle.result()
            finally:
                graph.released.set()

        assert isinstance(failure.value.cause, CancelledError)
