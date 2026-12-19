"""Tests for ``AnalyzeProjectWorkflow`` Step 2.8 — external analysis sources (ADR-040).

Step 2.8 is source-first and generic: the workflow asks
``get_enabled_external_sources`` which sources are selected (global ∩ per-project
opt-in) and loops, calling ``run_external_analysis`` once per selection — with no
vendor name hard-coded. It runs only on full/batch (retrospective, off the
latency-sensitive hot path) and is best-effort.

All test projects use ``provider="local"`` so the clone step is skipped. The
external-source activities live on the analysis task queue, like the analysis
activities themselves.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.analysis_contract import (
    ExternalAnalysisInput,
    ExternalSourceSelectionInput,
    LayeredAnalysisInput,
    VectorizeProjectInput,
)
from orchestrator_service.activities.detect_languages import DetectLanguagesResult
from orchestrator_service.analysis_request import AnalyzeProjectInput
from orchestrator_service.workflows.analyze_project import (
    AnalyzeProjectWorkflow,
    _is_cancellation,
)
from orchestrator_service.workflows.out_of_band import OUT_OF_BAND_PICKUP_BUDGET
from orchestrator_service.workflows.source_scan import (
    ScanUnitInput,
    ScanWorkerAnswer,
    legacy_scan_route,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError, CancelledError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from .analysis_tail_fakes import (
    FastFakeBranchSync,
    fake_sync_project_branches,
    fake_version_project_edges,
)

QUEUE = "test-analyze-external"
ANALYSIS_QUEUE = "ai-council-analysis"
SCAN_CLI_QUEUE = "ai-council-scan-cli"
SCAN_DOTNET_QUEUE = "ai-council-scan-dotnet"

_calls: dict[str, list[Any]] = {}
#: Selections returned by the fake ``get_enabled_external_sources`` — set per test.
_selections: list[dict[str, str]] = []


def _record(name: str, *args: Any) -> None:
    _calls.setdefault(name, []).append(args)


# --- workflow activity fakes (minimal set to run the workflow end-to-end) ---


@activity.defn(name="parse_project")
async def fake_parse(
    project_id: str, repository_url: str, languages: list[str],
) -> dict[str, Any]:
    return {
        "success": True, "project_id": project_id,
        "project_path": repository_url, "file_count": 1, "errors": [],
    }


_ANALYSIS_RESULT = {
    "layers_completed": ["L1"], "errors": [],
    "stats": {"nodes": 0, "edges": 0, "vectors": 0},
}


@activity.defn(name="run_full_analysis")
async def fake_run_full_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    return _ANALYSIS_RESULT


@activity.defn(name="run_batch_analysis")
async def fake_run_batch_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    return _ANALYSIS_RESULT


@activity.defn(name="run_hot_analysis")
async def fake_run_hot_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    return _ANALYSIS_RESULT


# The REAL payload type on both sides: a fake taking a bare id would have gone on
# passing while the workflow sent an object, and proved the shape it invented (AF-254).
@activity.defn(name="vectorize_project")
async def fake_vectorize_project(job: VectorizeProjectInput) -> dict[str, Any]:
    return {"vectors": 0, "duration_seconds": 0.0}


@activity.defn(name="rebind_conventions")
async def fake_rebind_conventions(project_id: str) -> None: ...


@activity.defn(name="rebind_knowledge")
async def fake_rebind_knowledge(project_id: str) -> None: ...


@activity.defn(name="publish_event")
async def fake_publish(project_id: str, status: str, errors: list[str]) -> None: ...


@activity.defn(name="update_job_progress")
async def fake_update_progress(
    job_id: str, status: str, current_layer: str, progress: float,
    error_message: str = "", repo_heads_json: str = "",
    notices: list[str] | None = None,
    commits_json: str = "",
) -> None:
    _record("progress", job_id, current_layer, round(progress, 4))


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    return "job-test"


@activity.defn(name="set_project_last_batch_sha")
async def fake_set_last_batch_sha(project_id: str, sha: str) -> bool:
    return True


@activity.defn(name="detect_and_persist_languages")
async def fake_detect_languages(
    project_id: str, project_path: str,
) -> DetectLanguagesResult:
    # Step 1.5 — only runs when the project row has no languages.
    _record("detect_languages", project_id, project_path)
    return DetectLanguagesResult(languages=["csharp"], persisted=True)


# --- the source-first activities under test (Step 2.8) ----------------------


@activity.defn(name="get_enabled_external_sources")
async def fake_get_enabled_external_sources(
    job: ExternalSourceSelectionInput,
) -> list[dict[str, str]]:
    # project_path / repo_dirs threading is asserted in test_external_analysis (the
    # repo dirs are what make scan exclusions resolve against each REPO root); here
    # we only care about the selection loop, so record just the id.
    _record("get_sources", job.project_id)
    return list(_selections)


@activity.defn(name="run_external_analysis")
async def fake_run_external_analysis(job: ExternalAnalysisInput) -> dict[str, Any]:
    _record(
        "run_external", job.project_id, job.source_id, job.project_key,
        job.path_prefix, job.known_units)
    return {"source_id": job.source_id, "skipped": False, "findings": 0, "measures": 0}


# Every current scan worker answers the version pre-flight; a queue without it
# is, by definition, running an image older than the probe. Registered on both
# flavor queues here so the tests exercise the up-to-date-worker path — the
# stale-worker path has its own test.
#: The version a selection recorded before routes is scanned under, asked of the reader of
#: such selections rather than restated.
LEGACY_VERSION = legacy_scan_route({}).contract_version


@activity.defn(name="describe_scan_worker")
async def fake_describe_scan_worker() -> ScanWorkerAnswer:
    return ScanWorkerAnswer(flavor="cli", contract_version=LEGACY_VERSION)


@activity.defn(name="describe_scan_worker")
async def fake_describe_stale_worker() -> ScanWorkerAnswer:
    """A worker built before the current contract — new enough to answer, too
    old to honour the request."""
    return ScanWorkerAnswer(flavor="dotnet-fw", contract_version=LEGACY_VERSION - 1)


_NOBODY_CONNECTED = "No Windows scan worker for the 'dotnet-fw' flavor is connected to AI Council."


@activity.defn(name="describe_scan_worker")
async def fake_describe_relay_without_a_worker() -> ScanWorkerAnswer:
    """A relay (ADR-237): it polls the queue and answers the probe itself, refusing in its own words."""
    raise ApplicationError(_NOBODY_CONNECTED, type="ScanWorkerNotConnected", non_retryable=True)


# Two scan fakes with the SAME activity name on DIFFERENT flavor queues — the
# workflow routes to ``ai-council-scan-<flavor>`` so which fake records the call
# proves the language → flavor routing (§6.7).
@activity.defn(name="run_sonarqube_scan")
async def fake_scan_cli(job: ScanUnitInput) -> dict[str, Any]:
    _record(
        "scan_cli", job.project_id, job.source_id, job.project_path, job.language,
        job.build_command, job.scan_exclusions)
    # Apart from the tuple above, so the existing assertions on it stay exact.
    _record("scan_clone", job.project_key, job.repo_url, job.commit)
    return {"source_id": job.source_id, "skipped": False, "ce_status": "SUCCESS"}


@activity.defn(name="run_sonarqube_scan")
async def fake_scan_dotnet(job: ScanUnitInput) -> dict[str, Any]:
    _record(
        "scan_dotnet", job.project_id, job.source_id, job.project_path, job.language,
        job.build_command, job.scan_exclusions)
    return {"source_id": job.source_id, "skipped": False, "ce_status": "SUCCESS"}


# A scan/pull that fails the way a dead SonarQube fails: the activity raises with
# the pre-flight's actionable message. Registered on the flavor queue by the tests
# that need it (see ``_run(..., failing_scan=True)``).
_DEAD_SERVER = (
    "SonarQube at http://sonarqube:9000 is not operational "
    "(status=DB_MIGRATION_NEEDED, version=26.7.0.124771). "
    "See docs/troubleshooting.md §32."
)

#: How a broken C# build surfaces across the activity boundary: Temporal stamps the
#: exception's class name onto the ApplicationError, and ``ScanBuildError`` is
#: raised by the build step alone (scan_service.scanners.base).
_BUILD_FAILED = (
    "dotnet build exited 1: Models/User.cs(7,2): error CS0246: "
    "The type or namespace name 'TableAttribute' could not be found"
)


@activity.defn(name="run_sonarqube_scan")
async def fake_scan_cli_fails(job: ScanUnitInput) -> dict[str, Any]:
    _record(
        "scan_cli", job.project_id, job.source_id, job.project_path, job.language,
        job.build_command, job.scan_exclusions)
    raise ApplicationError(_DEAD_SERVER, non_retryable=True)


@activity.defn(name="run_sonarqube_scan")
async def fake_scan_dotnet_build_fails(job: ScanUnitInput) -> dict[str, Any]:
    _record(
        "scan_dotnet", job.project_id, job.source_id, job.project_path, job.language,
        job.build_command, job.scan_exclusions)
    raise ApplicationError(
        _BUILD_FAILED, type="ScanBuildError", non_retryable=True)


@activity.defn(name="run_sonarqube_scan")
async def fake_scan_dotnet_server_dead(job: ScanUnitInput) -> dict[str, Any]:
    _record(
        "scan_dotnet", job.project_id, job.source_id, job.project_path, job.language,
        job.build_command, job.scan_exclusions)
    # A ScanError, NOT a ScanBuildError — nothing language-specific about it.
    raise ApplicationError(_DEAD_SERVER, type="ScanError", non_retryable=True)


@activity.defn(name="run_external_analysis")
async def fake_run_external_analysis_fails(job: ExternalAnalysisInput) -> dict[str, Any]:
    _record(
        "run_external", job.project_id, job.source_id, job.project_key,
        job.path_prefix, job.known_units)
    raise ApplicationError(_DEAD_SERVER, non_retryable=True)




@activity.defn(name="prepare_project_root")
async def fake_prepare_project_root(
    project_id: str, repos: list[Any], project_name: str = "",
) -> Any:
    from orchestrator_service.activities.prepare_project_root import (
        PreparedRepo,
        PrepareProjectRootResult,
        RepoToPrepare,
    )
    # Untyped ``list[Any]`` deserializes as raw dicts — normalise.
    specs = [
        r if isinstance(r, RepoToPrepare) else RepoToPrepare(**r) for r in repos
    ]
    return PrepareProjectRootResult(
        project_root=f"/clones/{project_id}",
        repos=[
            PreparedRepo(
                name=r.name, path=f"/clones/{project_id}/{r.name}",
                head_sha="deadbeef" if r.provider not in ("", "local") else "",
            )
            for r in specs
        ],
    )


@activity.defn(name="get_forge_push_credential")
async def fake_get_forge_push_credential(*args: Any) -> Any:
    from orchestrator_service.activities.forge_credentials import (
        ForgeCredentialResult,
    )
    return ForgeCredentialResult(username="oauth2", token="tkn")


@activity.defn(name="persist_local_clone_path")
async def fake_persist_local_clone_path(*args: Any) -> Any:
    return None


@activity.defn(name="set_repository_batch_sha")
async def fake_set_repository_batch_sha(repository_id: str, sha: str) -> bool:
    return True


_MAIN_ACTIVITIES = [
    fake_parse, fake_run_full_analysis, fake_run_batch_analysis,
    fake_run_hot_analysis, fake_vectorize_project,
    fake_rebind_conventions, fake_rebind_knowledge,
    fake_publish, fake_update_progress, fake_set_last_batch_sha,
    fake_detect_languages, fake_create_job,
    # ADR-046: repos-mode step-0 + per-repo batch stamps run on the MAIN queue.
    fake_prepare_project_root, fake_get_forge_push_credential,
    fake_persist_local_clone_path, fake_set_repository_batch_sha,
    fake_version_project_edges, fake_sync_project_branches,
]
def _analysis_activities(*, failing_pull: bool) -> list[Any]:
    return [
        fake_run_full_analysis, fake_run_batch_analysis, fake_run_hot_analysis,
        fake_vectorize_project, fake_get_enabled_external_sources,
        fake_run_external_analysis_fails if failing_pull
        else fake_run_external_analysis,
    ]


@pytest.fixture(autouse=True)
def _reset() -> None:
    _calls.clear()
    _selections.clear()


async def _run(
    env: WorkflowEnvironment,
    inp: AnalyzeProjectInput,
    *,
    failing_scan: bool = False,
    failing_pull: bool = False,
    dotnet_scan: Any = None,
    cli_describe: Any = None,
    dotnet_describe: Any = None,
    dotnet_describe_registered: bool = True,
    dotnet_worker_absent: bool = False,
) -> Any:
    """Drive the workflow against fake workers.

    ``dotnet_scan`` swaps the C#-queue fake, so a test can make the BUILD fail
    (``fake_scan_dotnet_build_fails``) and assert the source-text degradation.
    ``cli_describe``/``dotnet_describe`` swap the version pre-flight, and
    ``dotnet_describe_registered=False`` models a worker so old it has no probe
    at all — the shape the live Windows box was in on 2026-07-28.

    ``dotnet_worker_absent=True`` starts NO worker on the C# queue at all — the
    shape the box was in on 2026-08-10, and a different failure from an
    unregistered activity: nobody polls, so Temporal has no one to fail the task
    against and it simply waits.
    """
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    main_worker = Worker(
        env.client, task_queue=QUEUE,
        workflows=[AnalyzeProjectWorkflow, FastFakeBranchSync],
        activities=_MAIN_ACTIVITIES,
    )
    analysis_worker = Worker(
        env.client, task_queue=ANALYSIS_QUEUE,
        activities=_analysis_activities(failing_pull=failing_pull),
    )
    scan_cli_worker = Worker(
        env.client, task_queue=SCAN_CLI_QUEUE,
        activities=[
            fake_scan_cli_fails if failing_scan else fake_scan_cli,
            cli_describe or fake_describe_scan_worker,
        ],
    )
    workers = [main_worker, analysis_worker, scan_cli_worker]
    # Temporal 1.31 can start polling when a never-started worker is garbage collected.
    if not dotnet_worker_absent:
        dotnet_activities = [dotnet_scan or fake_scan_dotnet]
        if dotnet_describe is not None:
            dotnet_activities.append(dotnet_describe)
        elif dotnet_describe_registered:
            dotnet_activities.append(fake_describe_scan_worker)
        workers.append(Worker(
            env.client, task_queue=SCAN_DOTNET_QUEUE, activities=dotnet_activities,
        ))
    tasks = [asyncio.create_task(_serve(w)) for w in workers]
    try:
        return await env.client.execute_workflow(
            AnalyzeProjectWorkflow.run, inp,
            id=f"test-analyze-external-{inp.project_id}", task_queue=QUEUE,
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _input(
    project_id: str,
    mode: str | None = None,
    languages: list[str] | None = None,
) -> AnalyzeProjectInput:
    kwargs: dict[str, Any] = {
        "project_id": project_id, "repository_url": "/projects/legacy",
        "languages": ["python"] if languages is None else languages,
        "provider": "local",
    }
    if mode is not None:
        kwargs["mode"] = mode
    return AnalyzeProjectInput(**kwargs)


@pytest.mark.asyncio
class TestExternalSourcesStep:
    async def test_full_mode_loops_over_selected_sources(self) -> None:
        _selections.extend([
            {"source_id": "sonarqube", "project_key": "ai_council"},
            {"source_id": "semgrep", "project_key": "ai_council"},
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-full"))
        assert out.status == "completed"
        # selection resolved once, then one run per selected source — generic loop
        assert _calls["get_sources"] == [("p-full",)]
        assert _calls["run_external"] == [
            ("p-full", "sonarqube", "ai_council", "", [""]),
            ("p-full", "semgrep", "ai_council", "", [""]),
        ]

    async def test_batch_mode_runs_external_sources(self) -> None:
        _selections.append({"source_id": "sonarqube", "project_key": "key-x"})
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-batch", mode="batch"))
        assert _calls["run_external"] == [("p-batch", "sonarqube", "key-x", "", [""])]

    async def test_empty_selection_runs_no_external_analysis(self) -> None:
        # No source selected (optionality): the resolver is asked, nothing runs.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-none"))
        assert _calls["get_sources"] == [("p-none",)]
        assert "run_external" not in _calls

    async def test_hot_mode_skips_external_sources_entirely(self) -> None:
        # Step 2.8 is gated to full/batch — hot must not even resolve sources.
        _selections.append({"source_id": "sonarqube", "project_key": "k"})
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-hot", mode="hot"))
        assert "get_sources" not in _calls
        assert "run_external" not in _calls

    async def test_self_hosted_scans_via_cli_before_pull(self) -> None:
        # scan="true" + flavor cli → the scan runs (on the cli queue) and the pull
        # follows. project_path + language + build_command are threaded through.
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-scan-cli"))
        assert _calls["scan_cli"] == [
            ("p-scan-cli", "sonarqube", "/projects/legacy", "python", "", "")]
        assert "scan_dotnet" not in _calls
        assert _calls["run_external"] == [("p-scan-cli", "sonarqube", "k", "", [""])]

    async def test_csharp_routes_scan_to_dotnet_flavor(self) -> None:
        # flavor dotnet → dispatched to the dotnet queue; build override threaded.
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp",
            "build_command": "dotnet build App.sln",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-scan-cs"))
        assert _calls["scan_dotnet"] == [
            ("p-scan-cs", "sonarqube", "/projects/legacy", "csharp",
             "dotnet build App.sln", "")]
        assert "scan_cli" not in _calls
        assert _calls["run_external"] == [("p-scan-cs", "sonarqube", "k", "", [""])]

    async def test_empty_languages_triggers_detection_before_scan(self) -> None:
        # Step 1.5 — a project row with no languages (forge default) gets its
        # languages back-filled from the tree BEFORE step 2.8 reads them, so
        # scan-flavor routing sees the real languages on the same run.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-detect", languages=[]))
        assert out.status == "completed"
        assert _calls["detect_languages"] == [("p-detect", "/projects/legacy")]

    async def test_nonempty_languages_skips_detection(self) -> None:
        # An explicit operator-set language list is never overwritten — step 1.5
        # is gated on an empty input.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-nodetect", languages=["python"]))
        assert "detect_languages" not in _calls

    async def test_external_self_scanning_source_pulls_without_scan(self) -> None:
        # scan="false" (an external instance its own CI scans) → pull only.
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "false",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-pullonly"))
        assert "scan_cli" not in _calls
        assert "scan_dotnet" not in _calls
        assert _calls["run_external"] == [("p-pullonly", "sonarqube", "k", "", [""])]


class TestCancellationIsNotAnError:
    """A cancellation must propagate, never be collected as a step error.

    ``temporalio.exceptions.CancelledError`` IS an ``Exception`` subclass, so the
    step's ``except Exception`` catches a BARE one — which has no ``__cause__``.
    A guard that only inspected ``exc.__cause__`` would swallow it, keep
    scheduling activities during the cancellation, and finish the job
    ``completed_with_errors`` instead of ``cancelled``.
    """

    def test_bare_cancelled_error_is_a_cancellation(self) -> None:
        assert _is_cancellation(CancelledError("cancelled")) is True

    def test_activity_wrapped_cancellation_is_a_cancellation(self) -> None:
        wrapped = ApplicationError("Activity task failed")
        wrapped.__cause__ = CancelledError("cancelled")
        assert _is_cancellation(wrapped) is True

    def test_ordinary_failure_is_not_a_cancellation(self) -> None:
        ordinary = ApplicationError(_DEAD_SERVER)
        assert _is_cancellation(ordinary) is False


@pytest.mark.asyncio
class TestExternalSourceFailuresAreSurfaced:
    """A dead external server must not produce a GREEN run (2026-07-11 incident).

    Step 2.8 stays best-effort — the native graph is intact, so the run is not
    failed — but the reason now rides the workflow's ``errors`` list, which turns
    the run into ``completed_with_errors`` and persists the message on the job
    (the same channel the vectorization step already uses).
    """

    async def test_scan_failure_is_reported_and_pull_still_runs(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-scan-dead"), failing_scan=True)

        assert out.status == "completed_with_errors"
        assert len(out.errors) == 1
        # The activity's own message survives — status + runbook pointer included.
        assert "DB_MIGRATION_NEEDED" in out.errors[0]
        assert "docs/troubleshooting.md" in out.errors[0]
        # Best-effort is preserved: the pull is still attempted after a failed scan.
        assert _calls["run_external"] == [("p-scan-dead", "sonarqube", "k", "", [""])]

    async def test_pull_failure_is_reported(self) -> None:
        _selections.append({"source_id": "sonarqube", "project_key": "k"})
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-pull-dead"), failing_pull=True)

        assert out.status == "completed_with_errors"
        assert len(out.errors) == 1
        assert "sonarqube" in out.errors[0]
        assert "DB_MIGRATION_NEEDED" in out.errors[0]

    async def test_scan_and_pull_failures_are_both_reported(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-both-dead"), failing_scan=True, failing_pull=True)

        assert out.status == "completed_with_errors"
        assert len(out.errors) == 2  # one per failed step, not one per run

    async def test_healthy_run_stays_green(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-healthy"))
        assert out.status == "completed"
        assert out.errors == []


@pytest.mark.asyncio
class TestFailedCsharpBuildDegradesToSourceText:
    """A broken C# build must not cost the repo every OTHER language's findings.

    C# analysis is Roslyn-based, so the `dotnet` flavor compiles the project;
    when the build fails, SonarScanner submits NOTHING and a 99%-Python repo ends
    up with zero findings because of a handful of unbuildable .cs files. The
    workflow re-runs the unit on the source-text `cli` queue (which excludes C#)
    and still reports the build failure — degraded, never silent.
    """

    @staticmethod
    def _csharp_selection() -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
            "scan_exclusions": "",
        })

    async def test_build_failure_rescans_on_the_source_text_queue(self) -> None:
        self._csharp_selection()
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-build-broken"),
                dotnet_scan=fake_scan_dotnet_build_fails)

        # The dotnet scan ran and failed; the SAME unit was then scanned as source
        # text — that second scan is what keeps the Python/TS findings.
        assert len(_calls["scan_dotnet"]) == 1
        assert len(_calls["scan_cli"]) == 1
        # And the pull still runs, so the (now non-empty) findings are imported.
        assert _calls["run_external"] == [("p-build-broken", "sonarqube", "k", "", [""])]
        assert out.status == "completed_with_errors"

    async def test_build_failure_is_reported_with_what_is_missing(self) -> None:
        self._csharp_selection()
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-build-broken-msg"),
                dotnet_scan=fake_scan_dotnet_build_fails)

        assert len(out.errors) == 1
        error = out.errors[0]
        # Says what is missing, what still happened, and what to do about it —
        # the compiler's own diagnostic included.
        # ".NET", not "C#": the flavors build VB.NET too, and this is the message a
        # VB operator reads. A C#-only name is what hid VB.NET from the safety gate.
        assert "C#/VB.NET findings are missing" in error
        assert "scanned as source text" in error
        assert "CS0246" in error

    async def test_a_dead_server_does_not_degrade(self) -> None:
        """Only a BUILD failure is recoverable — a dead server fails cli too."""
        self._csharp_selection()
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-dotnet-dead"),
                dotnet_scan=fake_scan_dotnet_server_dead)

        assert len(_calls["scan_dotnet"]) == 1
        assert "scan_cli" not in _calls  # no pointless second scan
        assert out.status == "completed_with_errors"
        assert "DB_MIGRATION_NEEDED" in out.errors[0]

    async def test_both_scans_failing_reports_both(self) -> None:
        self._csharp_selection()
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-build-and-cli-dead"),
                failing_scan=True, dotnet_scan=fake_scan_dotnet_build_fails)

        assert out.status == "completed_with_errors"
        assert len(out.errors) == 2
        assert "CS0246" in out.errors[0]
        assert "fallback scan" in out.errors[1]

    async def test_scan_exclusions_reach_the_scanner(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
            "scan_exclusions": "tests/reference/**",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-exclusions"))

        # _record signature: (project_id, source_id, path, language, build, exclusions)
        assert _calls["scan_cli"][0][-1] == "tests/reference/**"


@pytest.mark.asyncio
class TestPerRepoScanUnits:
    """ADR-046 (M3.3): each repository scans as its own SonarQube project."""

    async def test_two_repos_scan_and_pull_per_repo(self) -> None:
        from orchestrator_service.activities.prepare_project_root import (
            RepoToPrepare,
        )

        _selections.append({
            "source_id": "sonarqube", "project_key": "base", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        inp = _input("p-multi")
        inp.repos = [
            RepoToPrepare(
                name="api", provider="gitlab",
                canonical_url="https://gl.example/org/api.git",
                branch="main", provider_repo_id="1", repository_id="r-1",
            ),
            RepoToPrepare(
                name="web", provider="local", local_path="/projects/web",
                repository_id="r-2",
            ),
        ]
        inp.repos_resolved = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, inp)

        # Scan ran once per repo, rooted at the repo subdir.
        scans = _calls["scan_cli"]
        assert len(scans) == 2
        assert scans[0][2].endswith("/api")
        assert scans[1][2].endswith("/web")
        # Pull imported per repo with per-repo key + path prefix.
        assert _calls["run_external"] == [
            ("p-multi", "sonarqube", "base-api", "api", ["api", "web"]),
            ("p-multi", "sonarqube", "base-web", "web", ["api", "web"]),
        ]

    async def test_a_forge_repo_is_scanned_at_the_commit_the_graph_was_built_from(self) -> None:
        """The scan clone and the graph describe ONE tree.

        ``input.commit_sha`` is what the trigger saw, earlier, of one repository; the branch
        can move before the clone step runs, and on production the clone step once checked out
        a different branch altogether (big-crm, 2026-09-22). The head the clone step
        reports is the tree the graph was built from — the fake prepare reports ``deadbeef``.
        """
        from orchestrator_service.activities.prepare_project_root import (
            RepoToPrepare,
        )

        _selections.append({
            "source_id": "sonarqube", "project_key": "base", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        inp = _input("p-scan-commit")
        inp.commit_sha = "what-the-trigger-saw"
        inp.repos = [
            RepoToPrepare(
                name="api", provider="gitlab",
                canonical_url="https://gl.example/org/api.git",
                branch="main", provider_repo_id="1", repository_id="r-1",
            ),
            RepoToPrepare(
                name="web", provider="local", local_path="/projects/web",
                repository_id="r-2",
            ),
        ]
        inp.repos_resolved = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, inp)

        assert _calls["scan_clone"] == [
            ("base-api", "https://gl.example/org/api.git", "deadbeef"),
            # A local repository is read in place: nothing to clone, no commit to name.
            ("base-web", "", ""),
        ]

    async def test_legacy_run_keeps_base_key_no_prefix(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "base", "scan": "false",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-legacy"))
        assert _calls["run_external"] == [("p-legacy", "sonarqube", "base", "", [""])]


@pytest.mark.asyncio
class TestExternalPhaseProgress:
    """Step 2.8 reports where it is (2026-07-24 incident).

    The static layers stop reporting at ~65% and vectorization only speaks at
    90%, so the scan + pull — the longest stretch of a large run — used to
    leave the job frozen on whatever layer reported last. On the incident run
    that was "L7, 46%" for 25 of the run's 31 minutes, which read as a hung
    analysis stuck in the very layer that had in fact crashed.
    """

    @staticmethod
    def _external_progress() -> list[tuple[str, float]]:
        return [
            (layer, progress)
            for _job, layer, progress in _calls.get("progress", [])
            if layer in ("scanning", "findings")
        ]

    async def test_scan_and_pull_each_report(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-progress"))

        assert self._external_progress() == [("scanning", 0.65), ("findings", 0.775)]

    async def test_pull_only_source_still_reports(self) -> None:
        """A pull-only connection runs no scan; the phase must still be named,
        or the bar keeps showing the last static layer."""
        _selections.append({"source_id": "sonarqube", "project_key": "k"})
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-pull-only"))

        assert self._external_progress() == [("findings", 0.775)]

    async def test_progress_advances_per_repo(self) -> None:
        """26-repo projects exist: the bar must move per unit, not once."""
        from orchestrator_service.activities.prepare_project_root import (
            RepoToPrepare,
        )

        _selections.append({
            "source_id": "sonarqube", "project_key": "base", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
        })
        inp = _input("p-progress-multi")
        inp.repos = [
            RepoToPrepare(name="api", provider="local", local_path="/projects/api",
                          repository_id="r-1"),
            RepoToPrepare(name="web", provider="local", local_path="/projects/web",
                          repository_id="r-2"),
        ]
        inp.repos_resolved = True
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, inp)

        reported = self._external_progress()
        assert [layer for layer, _ in reported] == [
            "scanning", "findings", "scanning", "findings",
        ]
        # Strictly increasing, and inside the phase's band.
        values = [p for _, p in reported]
        assert values == sorted(values) and len(set(values)) == 4
        assert values[0] >= 0.65
        assert values[-1] < 0.90

    async def test_no_external_source_reports_nothing(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-no-source"))
        assert self._external_progress() == []


@pytest.mark.asyncio
class TestScanWorkerVersionPreflight:
    """A stale scan worker is named as stale, before any expensive work.

    The ``dotnet-fw`` worker runs on a hand-deployed Windows box, so it can lag
    the orchestrator arbitrarily. Until 2026-07-28 that surfaced as
    ``TypeError: run_sonarqube_scan() takes from 4 to 11 positional arguments
    but 12 were given`` — after a clone and part of a build, and naming neither
    the worker nor the remedy. The contract is now one payload (so arity cannot
    drift) and a pre-flight asks the queue what it speaks before dispatching.
    """

    @pytest.mark.parametrize("absent", [False, True])
    async def test_only_constructs_a_dotnet_worker_when_present(self, absent: bool) -> None:
        with patch(f"{__name__}.Worker", wraps=Worker) as create_worker:
            async with await WorkflowEnvironment.start_time_skipping() as env:
                await _run(env, _input("p-worker-lifetime"), dotnet_worker_absent=absent)

        queues = {call.kwargs["task_queue"] for call in create_worker.call_args_list}
        assert SCAN_CLI_QUEUE in queues
        assert (SCAN_DOTNET_QUEUE in queues) == (not absent)

    async def test_worker_without_the_probe_is_reported_as_out_of_date(self) -> None:
        """The live shape of the bug: an image old enough to lack the probe."""
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-stale-worker"), dotnet_describe_registered=False,
            )

        assert out.status == "completed_with_errors"
        message = " ".join(out.errors)
        assert "ai-council-scan-dotnet" in message
        # The remedy is the route's own, asked of its producer. What a source's route says
        # about its own workers is checked with that source.
        assert legacy_scan_route({"flavor": "dotnet"}).remedy.out_of_date in message
        # This message reaches the analysis page of a distribution customer, who
        # has no repository — naming an internal doc there is a dead end.
        assert "docs/" not in message
        # The scan itself never ran — that is the point of asking first.
        assert "scan_dotnet" not in _calls

    async def test_the_probe_bounds_the_time_it_waits_for_a_poller(self) -> None:
        """The probe must cap its QUEUE time, not only its execution time.

        Measured 2026-08-10: an analysis sat with ``describe_scan_worker`` in
        state ``Scheduled`` for over an hour against an offline ``dotnet-fw``
        box, and would have sat there until the workflow expired four hours in.
        The dispatch carried only a ``start_to_close_timeout``, which does not
        begin until a worker PICKS THE TASK UP — so a queue with nobody polling
        was bounded by nothing at all.

        Read off the history rather than by running against an absent worker:
        the test server cannot skip time while an activity task is pending (it
        has no way to know a worker will never arrive), so the behavioural
        version costs the whole budget in WALL-CLOCK seconds. It lives in
        ``tests/integration/test_absent_scan_worker_is_named.py`` for that
        reason; this one is the fast guard that fails the moment the bound is
        dropped, and what happens after the timeout is the shared
        ``except Exception`` path the two tests above already pin.
        """
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-probe-bounded"))
            handle = env.client.get_workflow_handle(
                "test-analyze-external-p-probe-bounded")
            probes = [
                event.activity_task_scheduled_event_attributes
                async for event in handle.fetch_history_events()
                if event.HasField("activity_task_scheduled_event_attributes")
                and event.activity_task_scheduled_event_attributes
                .activity_type.name == "describe_scan_worker"
            ]

        assert probes, "the pre-flight was never dispatched"
        for attrs in probes:
            # A schedule_to_START bound, not schedule_to_close: it caps the QUEUE
            # wait only, so an absent worker becomes a verdict while a live-but-busy
            # one keeps its own execution budget. The bound now comes from
            # `execute_out_of_band_activity`, which applies it to every dispatch
            # aimed at a queue served from outside the compose stack.
            assert attrs.schedule_to_start_timeout.seconds == int(
                OUT_OF_BAND_PICKUP_BUDGET.total_seconds()), (
                "the pre-flight has no queue-time bound — an absent worker "
                "would hang the analysis instead of failing it"
            )

    async def test_older_contract_version_is_reported_with_both_numbers(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-old-contract"),
                dotnet_describe=fake_describe_stale_worker,
            )

        assert out.status == "completed_with_errors"
        message = " ".join(out.errors)
        assert f"v{LEGACY_VERSION - 1}" in message
        assert f"v{LEGACY_VERSION}" in message
        assert "scan_dotnet" not in _calls

    async def test_an_up_to_date_worker_scans_normally(self) -> None:
        """The probe must cost nothing when everything is current."""
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-current-worker"))

        assert out.status == "completed"
        assert out.errors == []
        assert _calls["scan_dotnet"][0][0] == "p-current-worker"


def _route(queue: str, **extra: Any) -> str:
    """A source's scan route as the selection carries it (``source_scan.SCAN_ROUTE_KEY``)."""
    return json.dumps({
        "queue": queue,
        "activity": "run_sonarqube_scan",
        "probe_activity": "describe_scan_worker",
        "contract_version": LEGACY_VERSION,
        "worker_not_polling": f"the route's own worker for {queue} is not there",
        "worker_out_of_date": f"Recreate the route's own worker for {queue}.",
        **extra,
    })


@pytest.mark.asyncio
class TestTheScanGoesWhereTheSelectionSays:
    """Where a scan runs is the source's fact, carried by its selection — not the workflow's.

    Each selection here says one thing with ``flavor`` and another with ``scan_route``, so a
    workflow that still derived the queue from the flavor would answer differently.
    """

    async def test_the_scan_runs_on_the_route_s_queue_not_the_flavor_s(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
            "scan_route": _route(SCAN_DOTNET_QUEUE),
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-route"))
        assert out.status == "completed", out.errors
        assert len(_calls["scan_dotnet"]) == 1
        assert "scan_cli" not in _calls

    async def test_a_route_without_a_fallback_does_not_degrade(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
            "scan_route": _route(SCAN_DOTNET_QUEUE),
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-route-no-fallback"), dotnet_scan=fake_scan_dotnet_build_fails)
        assert len(_calls["scan_dotnet"]) == 1
        assert "scan_cli" not in _calls
        assert out.status == "completed_with_errors"

    async def test_a_failure_of_the_named_type_re_runs_on_the_route_s_fallback(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "csharp", "build_command": "",
            "scan_route": _route(
                SCAN_DOTNET_QUEUE, degrade_on="ScanBuildError",
                fallback=json.loads(_route(SCAN_CLI_QUEUE))),
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(
                env, _input("p-route-fallback"), dotnet_scan=fake_scan_dotnet_build_fails)
        assert len(_calls["scan_dotnet"]) == 1
        assert len(_calls["scan_cli"]) == 1

    async def test_an_absent_worker_is_explained_in_the_route_s_words(self) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "csharp", "build_command": "",
            "scan_route": _route(SCAN_DOTNET_QUEUE),
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-route-absent"), dotnet_worker_absent=True)
        assert any(
            f"the route's own worker for {SCAN_DOTNET_QUEUE} is not there" in e
            for e in out.errors
        ), out.errors

    async def test_an_unreadable_route_fails_the_source_s_step_and_dispatches_nothing(
        self,
    ) -> None:
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
            "scan_route": "{not json",
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(env, _input("p-route-unreadable"))
        assert "scan_cli" not in _calls and "scan_dotnet" not in _calls
        assert any("scan route of source 'sonarqube' is unreadable" in e for e in out.errors)

    async def test_a_route_that_asks_for_a_heartbeat_gets_it_and_one_that_does_not_gets_none(
        self,
    ) -> None:
        """A relayed scan beats while a worker holds it; a relay that stopped fails within the beat.

        Read off the history, like the pickup bound above: what is pinned is that the route's number
        reaches the scheduled activity, and that a route without one leaves the scan unbeaten — a
        Linux scan worker never beats, and a heartbeat timeout would kill every one of its scans.
        """
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
            "scan_route": _route(SCAN_DOTNET_QUEUE, heartbeat_seconds=45),
        })
        _selections.append({
            "source_id": "sonarqube-b", "project_key": "k2", "scan": "true",
            "flavor": "cli", "language": "python", "build_command": "",
            "scan_route": _route(SCAN_CLI_QUEUE),
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(env, _input("p-route-heartbeat"))
            handle = env.client.get_workflow_handle("test-analyze-external-p-route-heartbeat")
            scans = {
                event.activity_task_scheduled_event_attributes.task_queue.name:
                    event.activity_task_scheduled_event_attributes.heartbeat_timeout.seconds
                async for event in handle.fetch_history_events()
                if event.HasField("activity_task_scheduled_event_attributes")
                and event.activity_task_scheduled_event_attributes.activity_type.name == "run_sonarqube_scan"
            }

        assert scans == {SCAN_DOTNET_QUEUE: 45, SCAN_CLI_QUEUE: 0}

    async def test_a_worker_s_own_refusal_of_the_probe_is_kept_not_read_as_an_old_worker(self) -> None:
        """A relay with no off-host worker connected says so; "update the worker" would be false."""
        _selections.append({
            "source_id": "sonarqube", "project_key": "k", "scan": "true",
            "flavor": "dotnet", "language": "csharp", "build_command": "",
            "scan_route": _route(SCAN_DOTNET_QUEUE),
        })
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env, _input("p-relay-alone"), dotnet_describe=fake_describe_relay_without_a_worker)

        message = " ".join(out.errors)
        assert _NOBODY_CONNECTED in message, out.errors
        assert f"Recreate the route's own worker for {SCAN_DOTNET_QUEUE}." not in message
        assert "predates" not in message
        assert "scan_dotnet" not in _calls
