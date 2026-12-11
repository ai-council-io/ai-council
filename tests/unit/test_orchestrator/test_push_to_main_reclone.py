"""T2.6 — push-to-main re-clone / re-pull acceptance test.

The wiring already landed in T2.5.d:

* ``ProjectMainPollSweepWorkflow`` (T1.8.b) detects a new SHA on main and
  starts ``AnalyzeProjectWorkflow`` as a child workflow with the project's
  forge identity attached (T2.5.d input shape).
* ``AnalyzeProjectWorkflow`` step 0 (T2.5.d) calls the idempotent
  ``clone_or_pull_repo`` activity (T2.5.c). Existing ``/clones/<id>/.git``
  triggers ``git fetch + git checkout``; the working tree advances in
  place — no re-clone from scratch.

T2.6 is the explicit acceptance check for that flow at the workflow level:
two consecutive ``AnalyzeProjectWorkflow`` runs against the same
``project_id`` with a real ``file://`` upstream, with a new commit added
between runs. We assert that the second run leaves the first clone's
``.git`` directory intact (proves no rm+reclone), advances HEAD to the
new commit, and propagates the same on-disk path to the parser.

Real ``git`` binary against ``file://`` upstream — same convention as
``test_clone_or_pull_activity.py`` and ``test_analyze_project_clone_e2e.py``.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ForgePushCredential,
    GetPushCredentialResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    SetProjectLocalClonePathResponse,
)
from ai_council_shared.analysis_contract import LayeredAnalysisInput, VectorizeProjectInput
from orchestrator_service.activities.clone_repo import clone_or_pull_repo
from orchestrator_service.activities.forge_credentials import (
    get_forge_push_credential,
)
from orchestrator_service.activities.persist_clone_path import (
    persist_local_clone_path,
)
from orchestrator_service.analysis_request import AnalyzeProjectInput
from orchestrator_service.workflows.analyze_project import (
    AnalyzeProjectOutput,
    AnalyzeProjectWorkflow,
)
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

from .analysis_tail_fakes import (
    fake_detect_and_persist_languages,
    fake_no_external_sources,
    fake_set_project_last_batch_sha,
    fake_version_project_edges,
)

QUEUE = "test-push-to-main-reclone"
ANALYSIS_QUEUE = "ai-council-analysis"

_HERMETIC_GIT_ENV: dict[str, str] = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True, text=True, check=False,
        env={**os.environ, **_HERMETIC_GIT_ENV},
    )
    assert result.returncode == 0, (
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def upstream_repo(tmp_path: Path) -> Iterator[tuple[Path, str, str]]:
    """Build an upstream with one commit on main; yield ``(repo, file_url, head_sha)``."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _run_git(upstream, "init", "--initial-branch=main")
    (upstream / "README.md").write_text("v1\n")
    _run_git(upstream, "add", ".")
    _run_git(upstream, "commit", "-m", "initial")
    head = _run_git(upstream, "rev-parse", "HEAD")
    yield upstream, f"file://{upstream.resolve()}", head


@pytest.fixture
def clones_dir(tmp_path: Path) -> Path:
    d = tmp_path / "clones"
    d.mkdir()
    return d


# ---------------------------------------------------------------------------
# Stubs for downstream activities the workflow runs but T2.6 doesn't care
# about.  Same shape as test_analyze_project_clone_e2e.py.
# ---------------------------------------------------------------------------


_parse_calls: list[tuple[str, str, list[str]]] = []
_analyze_calls: list[Any] = []


@activity.defn(name="parse_project")
async def fake_parse(
    project_id: str, repository_url: str, languages: list[str],
) -> dict[str, Any]:
    _parse_calls.append((project_id, repository_url, languages))
    return {
        "success": True, "project_id": project_id,
        "project_path": repository_url, "file_count": 1, "errors": [],
    }


@activity.defn(name="run_full_analysis")
async def fake_run_full_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    _analyze_calls.append(job)
    return {"layers_completed": ["L1"], "errors": [], "stats": {}}


# The REAL payload type on both sides: a fake taking a bare id would have gone on
# passing while the workflow sent an object, and proved the shape it invented (AF-254).
@activity.defn(name="vectorize_project")
async def fake_vectorize_project(job: VectorizeProjectInput) -> dict[str, Any]:
    return {"vectors": 0, "duration_seconds": 0.0}


@activity.defn(name="rebind_conventions")
async def fake_rebind_conventions(project_id: str) -> None:
    pass


@activity.defn(name="rebind_knowledge")
async def fake_rebind_knowledge(project_id: str) -> None:
    pass


@activity.defn(name="publish_event")
async def fake_publish(project_id: str, status: str, errors: list[str]) -> None:
    pass


@activity.defn(name="update_job_progress")
async def fake_update_progress(*args: Any) -> None:
    pass


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    return "job-test"


@pytest.fixture(autouse=True)
def _reset() -> None:
    _parse_calls.clear()
    _analyze_calls.clear()


def _make_forge_stub() -> tuple[MagicMock, MagicMock]:
    stub = MagicMock()

    async def get_push_credential(_req: Any) -> GetPushCredentialResponse:
        return GetPushCredentialResponse(
            credential=ForgePushCredential(
                username="oauth2",
                token="tok-xyz",
                expires_at=Timestamp(seconds=2000000000),
            ),
        )

    stub.get_push_credential = AsyncMock(side_effect=get_push_credential)
    return stub, MagicMock()


def _make_state_stub() -> tuple[MagicMock, MagicMock]:
    stub = MagicMock()
    stub.set_project_local_clone_path = AsyncMock(
        return_value=SetProjectLocalClonePathResponse(updated=True),
    )
    return stub, MagicMock()


async def _run_one_analysis(
    env: WorkflowEnvironment,
    *,
    project_id: str,
    canonical_url: str,
    suffix: str,
) -> AnalyzeProjectOutput:
    """Run a single AnalyzeProjectWorkflow with the real clone activities."""

    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    main_activities = [
        clone_or_pull_repo,
        get_forge_push_credential,
        persist_local_clone_path,
        fake_parse,
        fake_run_full_analysis,
        fake_rebind_conventions,
        fake_rebind_knowledge,
        fake_publish,
        fake_update_progress,
        fake_create_job,
        # Steps 1.5, 2.6c and 2.7 run on every analysis; unregistered they were
        # swallowed and this "real clone" run exercised none of them (AF-203).
        fake_detect_and_persist_languages,
        fake_version_project_edges,
        fake_set_project_last_batch_sha,
    ]
    main_worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[AnalyzeProjectWorkflow],
        activities=main_activities,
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
            AnalyzeProjectInput(
                project_id=project_id,
                repository_url="",
                languages=[],
                provider="gitlab",
                canonical_url=canonical_url,
                default_branch="main",
                clone_user_id="user-1",
                provider_project_id="acme/foo",
            ),
            id=f"test-push-to-main-{project_id}-{suffix}",
            task_queue=QUEUE,
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
class TestPushToMainAdvancesExistingClone:
    async def test_second_run_after_push_advances_via_fetch_checkout(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
    ) -> None:
        """T2.6 acceptance: push detected → second analysis fetches+checks out the new tip."""
        upstream, file_url, sha_v1 = upstream_repo
        forge_stub, forge_channel = _make_forge_stub()
        state_stub, state_channel = _make_state_stub()

        with patch(
            "orchestrator_service.activities.clone_repo.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(forge_stub, forge_channel),
        ), patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(state_stub, state_channel),
        ):
            async with await WorkflowEnvironment.start_time_skipping() as env:
                # Run 1 — initial clone.
                out1 = await _run_one_analysis(
                    env,
                    project_id="proj-push",
                    canonical_url=file_url,
                    suffix="initial",
                )
                assert out1.status == "completed"

                target = clones_dir / "proj-push"
                # Stamp the .git directory's inode so we can later prove
                # the second run did NOT rm+reclone (which would replace
                # the tree wholesale and change the inode).
                git_dir = target / ".git"
                assert git_dir.exists()
                git_dir_inode_v1 = git_dir.stat().st_ino
                # On-disk HEAD matches the upstream's first commit.
                head_v1 = subprocess.run(
                    ["git", "-C", str(target), "rev-parse", "HEAD"],
                    capture_output=True, text=True, check=True,
                ).stdout.strip()
                assert head_v1 == sha_v1

                # --- simulated push to main ---
                (upstream / "module.py").write_text("def f():\n    return 2\n")
                _run_git(upstream, "add", ".")
                _run_git(upstream, "commit", "-m", "second")
                sha_v2 = _run_git(upstream, "rev-parse", "HEAD")
                assert sha_v2 != sha_v1

                # Run 2 — second analysis, mirrors what
                # ProjectMainPollSweepWorkflow triggers on push detection.
                out2 = await _run_one_analysis(
                    env,
                    project_id="proj-push",
                    canonical_url=file_url,
                    suffix="post-push",
                )
                assert out2.status == "completed"

        # 1. The clone tree advanced to the new commit.
        head_v2 = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert head_v2 == sha_v2
        # 2. The new file from upstream is on disk — confirms working
        #    tree was checked out, not just the ref updated.
        assert (target / "module.py").read_text() == "def f():\n    return 2\n"
        # 3. The first run's .git directory was NOT wiped — same inode
        #    proves fetch+checkout ran in place rather than rm+reclone.
        git_dir_inode_v2 = git_dir.stat().st_ino
        assert git_dir_inode_v2 == git_dir_inode_v1
        # 4. parse_project saw the SAME on-disk path on both runs (the
        #    workflow doesn't re-mint a new clones subdir per run).
        assert len(_parse_calls) == 2
        assert _parse_calls[0][1] == str(target)
        assert _parse_calls[1][1] == str(target)
        # 5. State-service was called twice — once per run — both times
        #    with the same path, since the row is upsert-style on the
        #    SetProjectLocalClonePath RPC (T2.5.a contract).
        assert state_stub.set_project_local_clone_path.await_count == 2
