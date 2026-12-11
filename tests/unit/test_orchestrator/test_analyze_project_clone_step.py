"""Tests for ``AnalyzeProjectWorkflow``'s T2.5.d clone-step branching.

The workflow has many activities; tests stub every one of them with a
capture-style fake and exercise the three branches:

* ``provider=""`` or ``provider='local'`` → skip clone, go straight to parse
  with the supplied ``repository_url``.
* ``provider='gitlab'/'github'`` → call cred + clone + persist activities
  in order, then pass the ``local_clone_path`` to parse.
* Clone failure → workflow returns ``status='failed'`` BEFORE parse runs.

Activities run outside the Temporal sandbox so capture state is
test-visible (same pattern as ``test_project_main_poll_workflow.py``).
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from ai_council_shared.analysis_contract import LayeredAnalysisInput, VectorizeProjectInput
from orchestrator_service.activities.clone_repo import CloneOrPullResult
from orchestrator_service.activities.forge_credentials import ForgeCredentialResult
from orchestrator_service.activities.persist_clone_path import PersistClonePathResult
from orchestrator_service.analysis_request import AnalyzeProjectInput
from orchestrator_service.workflows.analyze_project import AnalyzeProjectWorkflow
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from .analysis_tail_fakes import (
    fake_detect_and_persist_languages,
    fake_no_external_sources,
    fake_set_project_last_batch_sha,
    fake_version_project_edges,
)

QUEUE = "test-analyze-project"
ANALYSIS_QUEUE = "ai-council-analysis"


# ---------------------------------------------------------------------------
# Capture-style fakes for every activity the workflow touches.
# ---------------------------------------------------------------------------


_calls: dict[str, list[Any]] = {}
_clone_result: list[CloneOrPullResult] = []
_creds_result: list[ForgeCredentialResult] = []


def _record(name: str, *args: Any) -> None:
    _calls.setdefault(name, []).append(args)


@activity.defn(name="get_forge_push_credential")
async def fake_get_creds(
    user_id: str, provider: str, provider_repo_id: str,
) -> ForgeCredentialResult:
    _record("creds", user_id, provider, provider_repo_id)
    # FIFO: each call consumes one queued result. Tests that don't queue
    # anything get the default success. Tests that queue multiple results
    # exercise retry sequences (transient → eventually success or fail).
    if _creds_result:
        return _creds_result.pop(0)
    return ForgeCredentialResult(username="oauth2", token="tok-123")


@activity.defn(name="clone_or_pull_repo")
async def fake_clone(
    project_id: str,
    canonical_url: str,
    branch: str,
    git_username: str,
    git_token: str,
) -> CloneOrPullResult:
    _record("clone", project_id, canonical_url, branch, git_username, git_token)
    # FIFO — see fake_get_creds.
    if _clone_result:
        return _clone_result.pop(0)
    return CloneOrPullResult(
        local_clone_path=f"/clones/{project_id}",
        head_sha="deadbeef",
    )


@activity.defn(name="persist_local_clone_path")
async def fake_persist(
    project_id: str, local_clone_path: str,
) -> PersistClonePathResult:
    _record("persist", project_id, local_clone_path)
    return PersistClonePathResult(persisted=True)


@activity.defn(name="parse_project")
async def fake_parse(
    project_id: str, repository_url: str, languages: list[str],
) -> dict[str, Any]:
    _record("parse", project_id, repository_url, languages)
    return {
        "success": True,
        "project_id": project_id,
        "project_path": repository_url,
        "file_count": 1,
        "errors": [],
    }


@activity.defn(name="run_full_analysis")
async def fake_run_full_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    _record(
        "analyze", job.project_path, job.project_id, job.languages, job.layers,
        job.job_id, job.changed_files,
    )
    return {
        "layers_completed": ["L1", "L2"],
        "errors": [],
        "stats": {"nodes": 0, "edges": 0, "vectors": 0},
    }


# The REAL payload type on both sides: a fake taking a bare id would have gone on
# passing while the workflow sent an object, and proved the shape it invented (AF-254).
@activity.defn(name="vectorize_project")
async def fake_vectorize_project(job: VectorizeProjectInput) -> dict[str, Any]:
    return {"vectors": 0, "duration_seconds": 0.0}


@activity.defn(name="rebind_conventions")
async def fake_rebind_conventions(project_id: str) -> None:
    _record("rebind_conv", project_id)


@activity.defn(name="rebind_knowledge")
async def fake_rebind_knowledge(project_id: str) -> None:
    _record("rebind_know", project_id)


@activity.defn(name="publish_event")
async def fake_publish(
    project_id: str, status: str, errors: list[str],
) -> None:
    _record("publish", project_id, status, errors)


@activity.defn(name="update_job_progress")
async def fake_update_progress(
    job_id: str,
    status: str,
    current_layer: str,
    progress: float,
    error_message: str = "",
    repo_heads_json: str = "",
    notices: list[str] | None = None,
    commits_json: str = "",
) -> None:
    _record("progress", job_id, status, current_layer, progress, error_message)


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    return "job-test"


@pytest.fixture(autouse=True)
def _reset() -> None:
    _calls.clear()
    _clone_result.clear()
    _creds_result.clear()


async def _run(env: WorkflowEnvironment, inp: AnalyzeProjectInput) -> Any:
    """Spin up worker on both queues and execute the workflow."""

    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    activities = [
        fake_get_creds,
        fake_clone,
        fake_persist,
        fake_parse,
        fake_run_full_analysis,
        fake_rebind_conventions,
        fake_rebind_knowledge,
        fake_publish,
        fake_update_progress,
        fake_create_job,
        # Steps 2.6c and 2.7 run on every analysis. Unregistered they failed as
        # "activity not registered" and their own handlers ate it (AF-203).
        fake_detect_and_persist_languages,
        fake_version_project_edges,
        fake_set_project_last_batch_sha,
    ]
    # Workflow dispatches ``run_full_analysis`` to a separate task queue —
    # register the same fake worker on that queue too.
    main_worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[AnalyzeProjectWorkflow],
        activities=activities,
    )
    analysis_worker = Worker(
        env.client,
        task_queue=ANALYSIS_QUEUE,
        activities=[
            fake_run_full_analysis, fake_vectorize_project, fake_no_external_sources,
        ],
    )
    tasks = [
        asyncio.create_task(_serve(main_worker)),
        asyncio.create_task(_serve(analysis_worker)),
    ]
    try:
        return await env.client.execute_workflow(
            AnalyzeProjectWorkflow.run,
            inp,
            id=f"test-analyze-{inp.project_id}",
            task_queue=QUEUE,
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
class TestLocalProviderSkipsClone:
    async def test_provider_local_no_clone(self) -> None:
        # Legacy local row — repository_url is the on-host filesystem path.
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-local",
                    repository_url="/projects/legacy",
                    languages=["python"],
                    provider="local",
                ),
            )
        assert out.status == "completed"
        # Clone-related activities never fire.
        assert "creds" not in _calls
        assert "clone" not in _calls
        assert "persist" not in _calls
        # Parse received the repository_url unchanged.
        assert _calls["parse"] == [("proj-local", "/projects/legacy", ["python"])]

    async def test_provider_empty_no_clone(self) -> None:
        # Empty provider also takes the legacy path (defensive — pre-T2.5
        # rows or test fixtures without forge identity).
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-empty",
                    repository_url="/projects/legacy",
                    languages=[],
                    provider="",
                ),
            )
        assert out.status == "completed"
        assert "clone" not in _calls


@pytest.mark.asyncio
class TestForgeProviderRunsClonePipeline:
    async def test_gitlab_forge_calls_creds_clone_persist_then_parse(self) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-1",
                    repository_url="",
                    languages=["python"],
                    provider="gitlab",
                    canonical_url="https://gitlab.com/acme/foo.git",
                    default_branch="main",
                    clone_user_id="user-1",
                    provider_project_id="acme/foo",
                ),
            )
        assert out.status == "completed"
        # Activity ordering reflected in the per-activity capture lists.
        assert _calls["creds"] == [("user-1", "gitlab", "acme/foo")]
        assert _calls["clone"] == [
            ("proj-1", "https://gitlab.com/acme/foo.git", "main", "oauth2", "tok-123"),
        ]
        assert _calls["persist"] == [("proj-1", "/clones/proj-1")]
        # Parse receives the clone path, not the canonical URL.
        assert _calls["parse"] == [("proj-1", "/clones/proj-1", ["python"])]

    async def test_default_branch_defaults_to_main(self) -> None:
        # Defensive fallback when default_branch is blank — same pattern
        # the poll sweep uses (project_main_poll.py).
        async with await WorkflowEnvironment.start_time_skipping() as env:
            await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-2",
                    repository_url="",
                    provider="github",
                    canonical_url="https://github.com/acme/x",
                    default_branch="",
                    clone_user_id="user-1",
                    provider_project_id="acme/x",
                ),
            )
        # Clone branch arg is the third positional in the tuple.
        assert _calls["clone"][0][2] == "main"

    async def test_cred_failure_proceeds_with_empty_creds(self) -> None:
        # Public-repo path — forge says "no creds available", workflow
        # logs and clones with empty username/token. Public repo clone
        # works; private would fail at clone with auth error.
        _creds_result.append(ForgeCredentialResult(error="user not connected"))
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-pub",
                    repository_url="",
                    provider="github",
                    canonical_url="https://github.com/public/repo",
                    default_branch="main",
                    clone_user_id="user-1",
                    provider_project_id="public/repo",
                ),
            )
        assert out.status == "completed"
        # Clone called with empty creds.
        assert _calls["clone"][0][3] == ""
        assert _calls["clone"][0][4] == ""

    async def test_owner_no_token_falls_back_to_requester(self) -> None:
        # Owner-token model: the owner's cred mint fails (no forge token), so
        # the workflow retries with the requester's token (same company), then
        # clones with the requester's creds. Never an admin.
        _creds_result.append(ForgeCredentialResult(error="owner not connected"))
        _creds_result.append(ForgeCredentialResult(username="oauth2", token="tok-req"))
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-fb",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.com/acme/x",
                    default_branch="main",
                    clone_user_id="owner-x",
                    fallback_clone_user_id="req-user",
                    provider_project_id="42",
                ),
            )
        assert out.status == "completed"
        # Two cred mints: owner first (failed), then the requester fallback.
        assert _calls["creds"][0][0] == "owner-x"
        assert _calls["creds"][1][0] == "req-user"
        # Clone used the requester's resolved token.
        assert _calls["clone"][0][4] == "tok-req"


@pytest.mark.asyncio
class TestCloneFailureAbortsBeforeParse:
    async def test_clone_error_returns_failed_no_parse(self) -> None:
        _clone_result.append(
            CloneOrPullResult(
                local_clone_path="/clones/proj-bad",
                error="git clone failed (exit=128): authentication failed",
            ),
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-bad",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.com/acme/bad.git",
                    default_branch="main",
                    clone_user_id="user-1",
                    provider_project_id="acme/bad",
                ),
            )
        assert out.status == "failed"
        # The user reads this on the analysis page: it must carry git's own
        # error, not a pointer to logs they cannot open.
        assert any("authentication failed" in e for e in out.errors)
        assert not any("see prior activity errors" in e for e in out.errors)
        # Parse must NOT have run.
        assert "parse" not in _calls
        # Persist also skipped (only fires after a successful clone).
        assert "persist" not in _calls

    async def test_credential_outage_is_named_as_the_cause(self) -> None:
        """The 2026-07-23 shape: forge-service down, private repo.

        git can only report "could not read Username" — it was handed no
        credentials — and that reads like a broken GitLab connection. The
        failure the user sees must name the credential mint as the cause and
        point at forge-service, not send them re-authorising a healthy grant.
        """
        cred_error = "forge GetPushCredential failed: UNKNOWN: Internal Server Error"
        git_error = (
            "git fetch failed (exit=128): fatal: could not read Username for "
            "'https://gitlab.example.com': No such device or address"
        )
        # "could not read Username" classifies as transient → all 3 attempts.
        for _ in range(3):
            _creds_result.append(ForgeCredentialResult(error=cred_error))
            _clone_result.append(
                CloneOrPullResult(local_clone_path="/clones/p", error=git_error),
            )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-outage",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.example.com/odoo/northwind.git",
                    default_branch="develop",
                    clone_user_id="user-1",
                    provider_project_id="188",
                ),
            )
        assert out.status == "failed"
        message = "\n".join(out.errors)
        assert "could not read Username" in message  # the symptom is kept
        assert "Root cause" in message
        assert "Internal Server Error" in message  # …the cause is named
        assert "forge-service" in message  # …and the right owner is pointed at
        assert "re-authorised" not in message


@pytest.mark.asyncio
class TestCloneTransientErrorRetries:
    """Workflow-level retry on transient clone errors (gitlab.example.com TCP
    reset incident, 2026-04-29). The clone activity packs every git failure
    into ``CloneOrPullResult.error`` and never raises, so Temporal's
    per-activity ``RetryPolicy`` cannot see it. The workflow inspects the
    error string and re-runs the cred+clone block on transient network
    failures with exponential backoff (5s, 15s)."""

    async def test_transient_error_retries_then_succeeds(self) -> None:
        # First clone returns a TCP-reset (transient); second clone succeeds.
        _clone_result.extend([
            CloneOrPullResult(
                local_clone_path="/clones/proj-flap",
                error=(
                    "git clone failed (exit=128): fatal: unable to access "
                    "'https://gitlab.example.com/dwh/northwind/airflow.git/': "
                    "Recv failure: Connection reset by peer"
                ),
            ),
            CloneOrPullResult(
                local_clone_path="/clones/proj-flap",
                head_sha="abc123",
            ),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-flap",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.example.com/dwh/northwind/airflow.git",
                    default_branch="develop",
                    clone_user_id="user-1",
                    provider_project_id="dwh/northwind/airflow",
                ),
            )
        assert out.status == "completed"
        # Two clone attempts and two cred mints (one per attempt).
        assert len(_calls["clone"]) == 2
        assert len(_calls["creds"]) == 2
        # Persist + parse fired after the eventual success.
        assert "parse" in _calls
        assert "persist" in _calls

    async def test_two_transient_then_success(self) -> None:
        # Stress: two transient blips, third attempt wins. Confirms the
        # loop honors _CLONE_MAX_ATTEMPTS=3 (not just 2).
        _clone_result.extend([
            CloneOrPullResult(
                local_clone_path="",
                error="fatal: unable to access '...': Could not resolve host",
            ),
            CloneOrPullResult(
                local_clone_path="",
                error="forge GetPushCredential failed: UNAVAILABLE: ConnectTimeout",
            ),
            CloneOrPullResult(
                local_clone_path="/clones/proj-3rd",
                head_sha="cafef00d",
            ),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-3rd",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.example.com/x/y.git",
                    default_branch="main",
                    clone_user_id="user-1",
                    provider_project_id="x/y",
                ),
            )
        assert out.status == "completed"
        assert len(_calls["clone"]) == 3

    async def test_permanent_error_no_retry(self) -> None:
        # Auth failure is permanent — must fail fast without burning the
        # retry budget. Workflow returns failed after attempt 1.
        _clone_result.append(
            CloneOrPullResult(
                local_clone_path="",
                error="git clone failed (exit=128): fatal: Authentication failed",
            ),
        )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-auth",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.com/private/repo.git",
                    default_branch="main",
                    clone_user_id="user-1",
                    provider_project_id="private/repo",
                ),
            )
        assert out.status == "failed"
        assert len(_calls["clone"]) == 1
        assert "parse" not in _calls
        assert "persist" not in _calls

    async def test_all_attempts_transient_returns_failed(self) -> None:
        # Persistent outage — workflow exhausts retries and surfaces failure.
        for _ in range(3):
            _clone_result.append(
                CloneOrPullResult(
                    local_clone_path="",
                    error=(
                        "git clone failed (exit=128): fatal: unable to access "
                        "'https://gitlab.example.com/...': Recv failure: Connection "
                        "reset by peer"
                    ),
                ),
            )
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-down",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.example.com/x/y.git",
                    default_branch="main",
                    clone_user_id="user-1",
                    provider_project_id="x/y",
                ),
            )
        assert out.status == "failed"
        assert len(_calls["clone"]) == 3
        assert "parse" not in _calls
        assert "persist" not in _calls

    async def test_transient_cred_failure_alone_also_retries(self) -> None:
        # Forge UNAVAILABLE on cred mint, clone then fails (private repo
        # without creds). Both errors flagged as transient → retry; on the
        # second attempt forge recovers and clone succeeds.
        _creds_result.extend([
            ForgeCredentialResult(
                error="forge GetPushCredential failed: UNAVAILABLE: ConnectTimeout",
            ),
            ForgeCredentialResult(username="oauth2", token="tok-recovered"),
        ])
        _clone_result.extend([
            CloneOrPullResult(
                local_clone_path="",
                error=(
                    "git clone failed (exit=128): fatal: unable to access "
                    "'...': Recv failure: Connection reset by peer"
                ),
            ),
            CloneOrPullResult(
                local_clone_path="/clones/proj-recover",
                head_sha="0123abcd",
            ),
        ])
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-recover",
                    repository_url="",
                    provider="gitlab",
                    canonical_url="https://gitlab.example.com/private/repo.git",
                    default_branch="main",
                    clone_user_id="user-1",
                    provider_project_id="private/repo",
                ),
            )
        assert out.status == "completed"
        # Cred mint re-issued on retry — recovered token reaches the second clone.
        assert len(_calls["creds"]) == 2
        assert _calls["clone"][0][3] == ""  # first attempt: empty creds (fallback)
        assert _calls["clone"][1][3] == "oauth2"  # retry: recovered creds
        assert _calls["clone"][1][4] == "tok-recovered"
