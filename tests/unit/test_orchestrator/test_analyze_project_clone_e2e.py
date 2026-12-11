"""End-to-end integration test for the T2.5 forge-clone workflow path.

Unlike ``test_analyze_project_clone_step.py`` (which mocks every activity
to assert *branching* logic), this test exercises the **real**
``clone_or_pull_repo`` + ``get_forge_push_credential`` + ``persist_local_clone_path``
activities through ``AnalyzeProjectWorkflow``. The only external mocks
are forge-service and state-service gRPC stubs (we don't run them in
this test process); ``parse_project`` and ``run_full_analysis`` are
stubbed because their real implementations would require parser-service
and analysis-worker to be reachable.

What this test catches that the unit tests don't
-------------------------------------------------

* Workflow ↔ activity wire shape drift (a refactor that changes
  ``CloneOrPullResult`` would break this without breaking the all-mocked
  branching test).
* Credentials actually reaching the ``git`` subprocess via env vars when
  driven through the workflow (not just the unit-test isolation path).
* ``persist_local_clone_path`` actually firing with the real path the
  clone activity computed.
* The clone tree appearing on disk where parser-service would later look
  for it under its ``/clones:ro`` mount.

Real git binary against ``file://`` upstream — same convention as
``test_clone_or_pull_activity.py``. Operates entirely in tmp dirs, no
network, no Docker.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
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
from orchestrator_service.activities.prepare_project_root import (
    RepoToPrepare,
    prepare_project_root,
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
    FastFakeBranchSync,
    fake_detect_and_persist_languages,
    fake_no_external_sources,
    fake_set_project_last_batch_sha,
    fake_sync_project_branches,
    fake_version_project_edges,
)

QUEUE = "test-analyze-clone-e2e"
ANALYSIS_QUEUE = "ai-council-analysis"


# ---------------------------------------------------------------------------
# Fixture: build a real file:// git upstream so clone_or_pull_repo has
# something to clone. Same pattern as test_clone_or_pull_activity.py.
# ---------------------------------------------------------------------------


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
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    _run_git(upstream, "init", "--initial-branch=main")
    (upstream / "README.md").write_text("hello\n")
    (upstream / "module.py").write_text("def f(): return 1\n")
    _run_git(upstream, "add", ".")
    _run_git(upstream, "commit", "-m", "initial")
    head = _run_git(upstream, "rev-parse", "HEAD")
    file_url = f"file://{upstream.resolve()}"
    yield upstream, file_url, head


@pytest.fixture
def clones_dir(tmp_path: Path) -> Path:
    d = tmp_path / "clones"
    d.mkdir()
    return d


# ---------------------------------------------------------------------------
# Stubs for downstream activities the workflow runs but T2.5.g doesn't care
# about.  These are NOT the activities under test; they exist to let the
# workflow run to completion without parser/analysis-worker being live.
# ---------------------------------------------------------------------------


_parse_calls: list[tuple[str, str, list[str]]] = []
_analyze_calls: list[Any] = []
#: The steps of the tail in the order they ran, by activity name (a published event with its status).
_tail_steps: list[str] = []
_described_commits: list[tuple[str, dict[str, str]]] = []


@activity.defn(name="parse_project")
async def fake_parse(
    project_id: str, repository_url: str, languages: list[str],
) -> dict[str, Any]:
    _parse_calls.append((project_id, repository_url, languages))
    return {
        "success": True, "project_id": project_id,
        "project_path": repository_url, "file_count": 2, "errors": [],
    }


@activity.defn(name="run_full_analysis")
async def fake_run_full_analysis(job: LayeredAnalysisInput) -> dict[str, Any]:
    _analyze_calls.append(job)
    return {"layers_completed": ["L1"], "errors": [], "stats": {}}


# The REAL payload type on both sides: a fake taking a bare id would have gone on
# passing while the workflow sent an object, and proved the shape it invented (AF-254).
@activity.defn(name="vectorize_project")
async def fake_vectorize_project(job: VectorizeProjectInput) -> dict[str, Any]:
    _tail_steps.append("vectorize_project")
    return {"vectors": 0, "duration_seconds": 0.0}


@activity.defn(name="record_described_commits")
async def fake_record_described_commits(project_id: str, commits: dict[str, str]) -> dict[str, Any]:
    """The analysis's last graph write (KR-66), with the real answer's shape."""
    _tail_steps.append("record_described_commits")
    _described_commits.append((project_id, commits))
    return {"recorded_repo_ids": sorted(commits), "without_base_line": []}


@activity.defn(name="rebind_conventions")
async def fake_rebind_conventions(project_id: str) -> None:
    pass


@activity.defn(name="rebind_knowledge")
async def fake_rebind_knowledge(project_id: str) -> None:
    pass


@activity.defn(name="publish_event")
async def fake_publish(project_id: str, status: str, errors: list[str]) -> None:
    _tail_steps.append(f"publish_event:{status}")


_progress_calls: list[tuple[Any, ...]] = []
_repo_batch_stamps: list[tuple[str, str]] = []


@activity.defn(name="update_job_progress")
async def fake_update_progress(*args: Any) -> None:
    _progress_calls.append(args)


@activity.defn(name="set_repository_batch_sha")
async def fake_set_repository_batch_sha(repository_id: str, sha: str) -> bool:
    _repo_batch_stamps.append((repository_id, sha))
    return True


@activity.defn(name="create_analysis_job")
async def fake_create_job(project_id: str) -> str:
    return "job-test"


@pytest.fixture(autouse=True)
def _reset() -> None:
    _parse_calls.clear()
    _analyze_calls.clear()
    _progress_calls.clear()
    _repo_batch_stamps.clear()
    _tail_steps.clear()
    _described_commits.clear()


# ---------------------------------------------------------------------------
# Stubs for the gRPC calls inside get_forge_push_credential + persist_local_clone_path.
# We patch ``create_stub`` at the activity-module level so each activity
# spins up a mock stub that returns synthetic responses.
# ---------------------------------------------------------------------------


def _make_forge_stub(
    *, username: str = "oauth2", token: str = "synthetic-token-123",
) -> tuple[MagicMock, MagicMock, dict[str, Any]]:
    captured: dict[str, Any] = {}
    stub = MagicMock()

    async def get_push_credential(req: Any) -> GetPushCredentialResponse:
        captured["request"] = req
        return GetPushCredentialResponse(
            credential=ForgePushCredential(
                username=username,
                token=token,
                expires_at=Timestamp(seconds=2000000000),
            ),
        )

    stub.get_push_credential = AsyncMock(side_effect=get_push_credential)
    channel = MagicMock()
    return stub, channel, captured


def _make_state_stub() -> tuple[MagicMock, MagicMock, dict[str, Any]]:
    captured: dict[str, Any] = {}
    stub = MagicMock()

    async def set_path(req: Any) -> SetProjectLocalClonePathResponse:
        captured["request"] = req
        return SetProjectLocalClonePathResponse(updated=True)

    stub.set_project_local_clone_path = AsyncMock(side_effect=set_path)
    channel = MagicMock()
    return stub, channel, captured


# ---------------------------------------------------------------------------
# Worker harness — registers the THREE activities under test (real impls)
# alongside the stubbed downstream ones.
# ---------------------------------------------------------------------------


async def _run(
    env: WorkflowEnvironment, inp: AnalyzeProjectInput,
) -> AnalyzeProjectOutput:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    main_activities = [
        # Real activities under test:
        clone_or_pull_repo,
        prepare_project_root,
        get_forge_push_credential,
        persist_local_clone_path,
        # Stubs:
        fake_parse,
        fake_run_full_analysis,
        fake_rebind_conventions,
        fake_rebind_knowledge,
        fake_publish,
        fake_update_progress,
        fake_set_repository_batch_sha,
        fake_record_described_commits,
        fake_create_job,
        fake_version_project_edges,
        fake_sync_project_branches,
        fake_set_project_last_batch_sha,
        fake_detect_and_persist_languages,
    ]
    main_worker = Worker(
        env.client,
        task_queue=QUEUE,
        workflows=[AnalyzeProjectWorkflow, FastFakeBranchSync],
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
            inp,
            id=f"test-analyze-clone-e2e-{inp.project_id}",
            task_queue=QUEUE,
        )
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.mark.asyncio
class TestForgeCloneEndToEnd:
    async def test_full_pipeline_clones_persists_and_parses(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
    ) -> None:
        _, file_url, expected_sha = upstream_repo
        forge_stub, forge_channel, forge_captured = _make_forge_stub()
        state_stub, state_channel, state_captured = _make_state_stub()

        # Pin clones_dir to our tmp dir for the duration of the run.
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
                out = await _run(
                    env,
                    AnalyzeProjectInput(
                        project_id="proj-e2e",
                        repository_url="",  # forge flow ignores this
                        languages=["python"],
                        provider="gitlab",
                        canonical_url=file_url,
                        default_branch="main",
                        clone_user_id="user-1",
                        provider_project_id="acme/foo",
                    ),
                )

        assert out.status == "completed"

        # 1. Forge cred fetch happened with the right tuple.
        forge_stub.get_push_credential.assert_awaited_once()
        forge_req = forge_captured["request"]
        assert forge_req.user_id == "user-1"
        assert forge_req.provider == "gitlab"
        assert forge_req.provider_repo_id == "acme/foo"

        # 2. The clone landed on disk at the expected path with real content.
        target = clones_dir / "proj-e2e"
        assert (target / ".git").exists()
        assert (target / "README.md").read_text() == "hello\n"
        assert (target / "module.py").exists()

        # 3. State-service was called with that exact path.
        state_stub.set_project_local_clone_path.assert_awaited_once()
        state_req = state_captured["request"]
        assert state_req.project_id == "proj-e2e"
        assert state_req.local_clone_path == str(target)

        # 4. parse_project saw the local clone path, NOT the canonical URL.
        assert _parse_calls == [("proj-e2e", str(target), ["python"])]
        # 5. run_full_analysis received the same path as project_path.
        assert _analyze_calls
        assert _analyze_calls[0].project_path == str(target)

        # 6. The HEAD SHA on disk matches the upstream we built — confirms
        #    the activity actually pointed at the right ref.
        head = subprocess.run(
            ["git", "-C", str(target), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        assert head == expected_sha

    async def test_credentials_reach_git_via_env_when_clone_runs(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
    ) -> None:
        # The full pipeline test above would already have failed if the
        # token leaked into argv; this test explicitly verifies the
        # subprocess env carries the token while argv does NOT.
        _, file_url, _ = upstream_repo
        forge_stub, forge_channel, _ = _make_forge_stub(
            username="oauth2", token="DO-NOT-LEAK-XYZ",
        )
        state_stub, state_channel, _ = _make_state_stub()

        captured_argv: list[list[str]] = []
        captured_env: list[dict[str, str] | None] = []
        real_create = asyncio.create_subprocess_exec

        async def capturing_exec(*args: str, **kwargs: Any) -> Any:  # noqa: ANN401
            captured_argv.append(list(args))
            captured_env.append(kwargs.get("env"))
            return await real_create(*args, **kwargs)

        with patch(
            "orchestrator_service.activities.clone_repo.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(forge_stub, forge_channel),
        ), patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(state_stub, state_channel),
        ), patch(
            "orchestrator_service.activities.clone_repo.asyncio.create_subprocess_exec",
            side_effect=capturing_exec,
        ):
            async with await WorkflowEnvironment.start_time_skipping() as env:
                await _run(
                    env,
                    AnalyzeProjectInput(
                        project_id="proj-e2e-creds",
                        repository_url="",
                        languages=[],
                        provider="github",
                        canonical_url=file_url,
                        default_branch="main",
                        clone_user_id="user-1",
                        provider_project_id="acme/bar",
                    ),
                )

        # Token never appears on any argv.
        for argv in captured_argv:
            assert "DO-NOT-LEAK-XYZ" not in " ".join(argv)
        # Token DOES appear in the clone subprocess's env (first call).
        assert captured_env[0] is not None
        assert captured_env[0].get("AI_COUNCIL_GIT_TOKEN") == "DO-NOT-LEAK-XYZ"


# ---------------------------------------------------------------------------
# ADR-046 (M2.2): multi-repo root preparation through the workflow.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestMultiRepoRootEndToEnd:
    async def test_two_repos_prepare_root_and_parse_it(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
        tmp_path: Path,
    ) -> None:
        """Forge repo clones into a subdir, local repo symlinks; parse walks the root."""
        _, file_url, _ = upstream_repo
        live = tmp_path / "projects" / "web"
        live.mkdir(parents=True)
        (live / "app.py").write_text("x = 1\n")
        forge_stub, forge_channel, forge_captured = _make_forge_stub()
        state_stub, state_channel, state_captured = _make_state_stub()

        with patch(
            "orchestrator_service.activities.clone_repo.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.projects_dir",
            tmp_path / "projects",
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(forge_stub, forge_channel),
        ), patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(state_stub, state_channel),
        ):
            async with await WorkflowEnvironment.start_time_skipping() as env:
                out = await _run(
                    env,
                    AnalyzeProjectInput(
                        project_id="proj-multi",
                        repository_url="",
                        languages=["python"],
                        clone_user_id="user-1",
                        repos=[
                            RepoToPrepare(
                                name="api", provider="gitlab",
                                canonical_url=file_url, branch="main",
                                provider_repo_id="acme/api",
                            ),
                            RepoToPrepare(
                                name="web", provider="local",
                                local_path=str(live),
                            ),
                        ],
                        repos_resolved=True,
                    ),
                )

        assert out.status == "completed"
        root = clones_dir / "proj-multi"
        # Layout: forge clone in a subdir, local repo as a symlink.
        assert (root / "api" / ".git").exists()
        assert (root / "api" / "README.md").read_text() == "hello\n"
        assert (root / "web").is_symlink()
        assert (root / "web" / "app.py").exists()
        # Parse walked the project ROOT (container dir), not a repo subdir.
        assert _parse_calls, "parse_project was never invoked"
        assert _parse_calls[0][1] == str(root)
        # Per-repo creds were minted with the repo's identity.
        forge_req = forge_captured["request"]
        assert forge_req.provider_repo_id == "acme/api"
        # The ROOT was persisted as the project path.
        state_req = state_captured["request"]
        assert state_req.local_clone_path == str(root)

    async def test_legacy_single_repo_root_heals_and_run_completes(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
        tmp_path: Path,
    ) -> None:
        """The prod wedge (project 3d451972 / v2rayN), driven through the workflow.

        A project left on the pre-ADR-046 layout — the clone AT the root, its
        own top-level source folder named like the repository — used to fail
        the run permanently in ``prepare_project_root`` ("target directory
        exists and is not a git repo — refuse to overwrite"), with no retry
        and no way out: the disk state guaranteed the same failure forever.
        The run must now heal the layout itself and complete.
        """
        _, file_url, _ = upstream_repo
        root = clones_dir / "proj-legacy"
        root.mkdir(parents=True)
        _run_git(root, "init", "--initial-branch=main")
        (root / "LICENSE").write_text("MIT")
        (root / "package.sh").write_text("#!/bin/sh\n")
        (root / "api").mkdir()
        (root / "api" / "api.sln").write_text("legacy source tree\n")

        forge_stub, forge_channel, _ = _make_forge_stub()
        state_stub, state_channel, _ = _make_state_stub()

        with patch(
            "orchestrator_service.activities.clone_repo.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.projects_dir",
            tmp_path / "projects",
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(forge_stub, forge_channel),
        ), patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(state_stub, state_channel),
        ):
            async with await WorkflowEnvironment.start_time_skipping() as env:
                out = await _run(
                    env,
                    AnalyzeProjectInput(
                        project_id="proj-legacy",
                        repository_url="",
                        languages=["python"],
                        clone_user_id="user-1",
                        repos=[
                            RepoToPrepare(
                                name="api", provider="gitlab",
                                canonical_url=file_url, branch="main",
                                provider_repo_id="acme/api",
                            ),
                        ],
                        repos_resolved=True,
                    ),
                )

        assert out.status == "completed"
        # The slot holds a real clone now, not the legacy source folder.
        assert (root / "api" / ".git").exists()
        assert (root / "api" / "README.md").read_text() == "hello\n"
        assert not (root / "api" / "api.sln").exists()
        # The root is a clean container: the old clone's .git and loose files
        # are gone, so the parse walk cannot index them as repo-less files.
        assert not (root / ".git").exists()
        assert not (root / "LICENSE").exists()
        assert not (root / "package.sh").exists()
        # And the pipeline actually got to parse the healed root.
        assert _parse_calls, "parse_project was never invoked"
        assert _parse_calls[0][1] == str(root)

    async def test_zero_repo_project_completes_without_parse(
        self, clones_dir: Path,
    ) -> None:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            out = await _run(
                env,
                AnalyzeProjectInput(
                    project_id="proj-empty",
                    repository_url="",
                    repos=[],
                    repos_resolved=True,
                ),
            )
        assert out.status == "completed"
        assert out.errors == []
        assert not _parse_calls, "zero-repo project must not parse"

    async def test_one_bad_repo_fails_run_before_parse(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
        tmp_path: Path,
    ) -> None:
        _, file_url, _ = upstream_repo
        forge_stub, forge_channel, _ = _make_forge_stub()
        state_stub, state_channel, _ = _make_state_stub()
        with patch(
            "orchestrator_service.activities.clone_repo.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.projects_dir",
            tmp_path / "projects",
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(forge_stub, forge_channel),
        ), patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(state_stub, state_channel),
        ):
            async with await WorkflowEnvironment.start_time_skipping() as env:
                out = await _run(
                    env,
                    AnalyzeProjectInput(
                        project_id="proj-partial",
                        repository_url="",
                        clone_user_id="user-1",
                        repos=[
                            RepoToPrepare(
                                name="good", provider="gitlab",
                                canonical_url=file_url, branch="main",
                            ),
                            RepoToPrepare(
                                name="bad", provider="gitlab",
                                canonical_url=f"file://{tmp_path}/nonexistent",
                                branch="main",
                            ),
                        ],
                        repos_resolved=True,
                    ),
                )
        assert out.status == "failed"
        assert not _parse_calls, "partial root must never reach parse"
        # The failure the user reads must name the repo and what git said —
        # "see prior activity errors" pointed at logs no UI user can open.
        message = "\n".join(out.errors)
        assert "bad" in message
        assert "see prior activity errors" not in message


@pytest.mark.asyncio
class TestRepoBatchStampsAndHeads:
    """ADR-046 (M3.2): per-repo batch watermarks + job repo_heads snapshot."""

    async def test_full_run_stamps_each_repo_and_reports_heads(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
        tmp_path: Path,
    ) -> None:
        _, file_url, expected_sha = upstream_repo
        forge_stub, forge_channel, _ = _make_forge_stub()
        state_stub, state_channel, _ = _make_state_stub()

        with patch(
            "orchestrator_service.activities.clone_repo.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.projects_dir",
            tmp_path / "projects",
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(forge_stub, forge_channel),
        ), patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(state_stub, state_channel),
        ):
            async with await WorkflowEnvironment.start_time_skipping() as env:
                out = await _run(
                    env,
                    AnalyzeProjectInput(
                        project_id="proj-heads",
                        repository_url="",
                        clone_user_id="user-1",
                        repos=[RepoToPrepare(
                            name="api", provider="gitlab",
                            canonical_url=file_url, branch="main",
                            provider_repo_id="acme/api",
                            repository_id="repo-uuid-1",
                        )],
                        repos_resolved=True,
                    ),
                )

        assert out.status == "completed"
        # Per-repo batch watermark stamped with the ACTUAL cloned head.
        assert _repo_batch_stamps == [("repo-uuid-1", expected_sha)]
        # Final completed progress update carries the repo_heads snapshot.
        completed = [c for c in _progress_calls if len(c) >= 2 and c[1] == "completed"]
        assert completed, "no completed progress update captured"
        final = completed[-1]
        assert len(final) >= 6, "repo_heads_json arg missing on final update"
        assert json.loads(final[5]) == {"api": expected_sha}


@pytest.mark.asyncio
class TestTheEndOfTheAnalysisTellsTheGraphTheCommitItRead:
    """KR-66: the base line's nodes are signed with a commit only once the analysis said which."""

    async def test_the_commit_the_clone_was_read_at_is_recorded_as_the_last_graph_write(
        self,
        upstream_repo: tuple[Path, str, str],
        clones_dir: Path,
        tmp_path: Path,
    ) -> None:
        _, file_url, read_sha = upstream_repo
        named_by_the_request = "f" * 40
        forge_stub, forge_channel, _ = _make_forge_stub()
        state_stub, state_channel, _ = _make_state_stub()

        with patch(
            "orchestrator_service.activities.clone_repo.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.clones_dir",
            clones_dir,
        ), patch(
            "orchestrator_service.activities.prepare_project_root.settings.projects_dir",
            tmp_path / "projects",
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub",
            return_value=(forge_stub, forge_channel),
        ), patch(
            "orchestrator_service.activities.persist_clone_path.create_stub",
            return_value=(state_stub, state_channel),
        ):
            async with await WorkflowEnvironment.start_time_skipping() as env:
                out = await _run(
                    env,
                    AnalyzeProjectInput(
                        project_id="proj-described",
                        repository_url="",
                        clone_user_id="user-1",
                        commit_sha=named_by_the_request,
                        repos=[RepoToPrepare(
                            name="api", provider="gitlab",
                            canonical_url=file_url, branch="main",
                            provider_repo_id="acme/api",
                            repository_id="repo-uuid-1",
                        )],
                        repos_resolved=True,
                    ),
                )

        assert out.status == "completed", out.errors
        assert _described_commits == [("proj-described", {"repo-uuid-1": read_sha})]
        # After everything that writes code nodes or vectors, before the job is called done.
        assert _tail_steps[-3:] == [
            "publish_event:vectors_ready", "record_described_commits", "publish_event:completed",
        ]
        assert _tail_steps.index("vectorize_project") < _tail_steps.index("record_described_commits")
