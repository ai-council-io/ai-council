"""An analysis records the commit it starts from — sha, subject and date, per repository (ADR-203).

Measured 2026-10-12: the analysis page and `GET /analysis/{job_id}` named no commit for a running
or a finished run, and the history named none at all. The heads were known — the workflow keeps
them in `_prepared_heads` — but reached `analysis_jobs.repo_heads` only on the final COMPLETED
update (ADR-046 M3.2), and no subject line was read anywhere.

What holds now:

* the clone step reads HEAD's sha, subject line and committer date with one `git log -1` (real
  git below, not a double), for a forge clone and for a local repository's working tree alike;
* `head_sha` keeps its meaning — the clone head the batch watermark is stamped from (M3.2): a
  local repository still has none, although its start commit is read;
* the workflow sends the commits on the "parsing" update — before the first layer runs, so a run
  that stops later still names what it started from — as one more ARGUMENT of
  `update_job_progress` (replay compares commands, not arguments);
* the activity puts them on the wire as `commits_json`, and only when there are any.

The local-provider legacy path (pre-ADR-046 single repository) records nothing: its jobs read
"commit not recorded", which is true.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from orchestrator_service.activities.clone_repo import HeadCommit, _git_head_commit
from orchestrator_service.activities.prepare_project_root import (
    PreparedRepo,
    PrepareProjectRootResult,
    RepoToPrepare,
    _prepare_project_root,
)
from orchestrator_service.activities.update_progress import update_job_progress
from temporalio import activity
from temporalio.testing import WorkflowEnvironment

from tests.unit.grpc_stub_seam import fake_create_stub
from tests.unit.test_orchestrator import test_analyze_project_modes as modes

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_COMMITTER_DATE": "2026-10-11T09:30:00+02:00",
}
SUBJECT = "Fix the Organizations domain lookup"


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
        env={**os.environ, **_GIT_ENV},
    )
    return out.stdout.strip()


def _repo(path: Path) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "--initial-branch=main")
    (path / "README.md").write_text("# r\n")
    _git(path, "add", "-A")
    # A body under the subject: the record carries the subject line, never the body.
    _git(path, "commit", "-m", f"{SUBJECT}\n\nThe body says why, at length.")
    return _git(path, "rev-parse", "HEAD")


class TestTheHeadCommitIsReadOffGit:
    async def test_sha_subject_and_date(self, tmp_path: Path) -> None:
        sha = _repo(tmp_path / "r")
        commit = await _git_head_commit(tmp_path / "r")
        assert commit.sha == sha
        assert commit.subject == SUBJECT, "the subject line, without the body"
        assert datetime.fromisoformat(commit.committed_at) == datetime.fromisoformat(
            "2026-10-11T09:30:00+02:00",
        )

    async def test_a_directory_that_is_not_git_answers_nothing(self, tmp_path: Path) -> None:
        (tmp_path / "plain").mkdir()
        assert await _git_head_commit(tmp_path / "plain") == HeadCommit()


def _prepare(tmp_path: Path, repos: list[RepoToPrepare]) -> PrepareProjectRootResult:
    projects = tmp_path / "projects"
    projects.mkdir(exist_ok=True)
    return asyncio.run(_prepare_project_root(
        project_id="proj1", repos=repos, clones_dir=tmp_path / "clones",
        projects_dir=projects, depth=0,
    ))


class TestEveryPreparedRepositoryNamesItsStartCommit:
    def test_a_forge_clone(self, tmp_path: Path) -> None:
        sha = _repo(tmp_path / "upstream")
        result = _prepare(tmp_path, [RepoToPrepare(
            name="api", provider="gitlab", canonical_url=f"file://{tmp_path / 'upstream'}",
            branch="main",
        )])
        [repo] = result.repos
        assert not repo.error
        assert (repo.head_sha, repo.commit_sha, repo.commit_subject) == (sha, sha, SUBJECT)
        assert repo.commit_committed_at

    def test_a_local_repository_s_working_tree(self, tmp_path: Path) -> None:
        sha = _repo(tmp_path / "projects" / "web")
        result = _prepare(tmp_path, [RepoToPrepare(
            name="web", provider="local", local_path=str(tmp_path / "projects" / "web"),
        )])
        [repo] = result.repos
        assert not repo.error
        assert (repo.commit_sha, repo.commit_subject) == (sha, SUBJECT)
        assert repo.head_sha == "", (
            "head_sha stays the CLONE head the batch watermark is stamped from (M3.2) — a local "
            "working tree is not one"
        )

    def test_a_local_tree_that_is_not_git_names_no_commit_and_does_not_fail(
        self, tmp_path: Path,
    ) -> None:
        (tmp_path / "projects" / "plain").mkdir(parents=True)
        result = _prepare(tmp_path, [RepoToPrepare(
            name="plain", provider="local", local_path=str(tmp_path / "projects" / "plain"),
        )])
        [repo] = result.repos
        assert not repo.error and not result.error
        assert (repo.commit_sha, repo.commit_subject, repo.commit_committed_at) == ("", "", "")


class TestTheActivityPutsTheCommitsOnTheWire:
    async def _sent(self, *args: Any) -> Any:
        stub = AsyncMock()
        channel = MagicMock()
        with patch(
            "orchestrator_service.activities.update_progress.create_stub",
            side_effect=fake_create_stub(StateServiceStub=stub, channel=channel),
        ):
            result = await update_job_progress(*args)
        assert result["success"] is True
        return stub.update_job_status.await_args.args[0]

    async def test_the_commits_travel_when_there_are_some(self) -> None:
        commits = json.dumps({"api": {"sha": "a" * 40, "subject": SUBJECT, "committed_at": "x"}})
        sent = await self._sent("job-1", "running", "parsing", 0.1, "", "", None, commits)
        assert sent.commits_json == commits

    async def test_an_update_without_commits_leaves_them_alone(self) -> None:
        sent = await self._sent("job-1", "running", "analyzing", 0.5)
        assert sent.commits_json is None, "absent means 'leave the stored commits as they are'"


# --- the workflow, with the activity fakes of test_analyze_project_modes ------------------

_progress: list[tuple[str, str]] = []


@activity.defn(name="update_job_progress")
async def _recording_progress(
    job_id: str, status: str, current_layer: str, progress: float,
    error_message: str = "", repo_heads_json: str = "",
    notices: list[str] | None = None, commits_json: str = "",
) -> None:
    _progress.append((current_layer, commits_json))


@activity.defn(name="prepare_project_root")
async def _prepared_with_commits(
    project_id: str, repos: list[RepoToPrepare], project_name: str = "",
) -> PrepareProjectRootResult:
    return PrepareProjectRootResult(
        project_root=f"/clones/{project_id}",
        repos=[
            PreparedRepo(
                name=r.name, path=f"/clones/{project_id}/{r.name}",
                head_sha="" if r.provider == "local" else f"sha-{r.name}",
                commit_sha=f"sha-{r.name}" if r.name != "docs" else "",
                commit_subject=f"Subject of {r.name}" if r.name != "docs" else "",
                commit_committed_at="2026-10-11T07:30:00+00:00" if r.name != "docs" else "",
                resolved_branch=r.branch or "main",
            )
            for r in repos
        ],
    )


@pytest.mark.asyncio
async def test_the_workflow_sends_the_start_commits_before_the_first_layer() -> None:
    _progress.clear()
    replaced = {"update_job_progress", "prepare_project_root"}

    def name_of(fn: Any) -> str:  # noqa: ANN401 — an activity callable of any signature
        definition = activity._Definition.from_callable(fn)  # noqa: SLF001
        assert definition is not None, f"{fn!r} is not an activity"
        return str(definition.name)

    activities = [
        a for a in modes._ALL_ACTIVITIES  # noqa: SLF001
        if name_of(a) not in replaced
    ] + [_recording_progress, _prepared_with_commits]
    inp = modes._repos_input("proj-commits")  # noqa: SLF001
    inp.job_id = "job-commits"
    async with await WorkflowEnvironment.start_time_skipping() as env:
        out = await modes._run(env, inp, activities=activities)  # noqa: SLF001
    assert out.status == "completed", out.errors
    parsing = [commits for layer, commits in _progress if layer == "parsing"]
    assert parsing, f"no parsing update among {[layer for layer, _ in _progress]}"
    assert json.loads(parsing[0]) == {
        "api": {"sha": "sha-api", "subject": "Subject of api",
                "committed_at": "2026-10-11T07:30:00+00:00"},
        "web": {"sha": "sha-web", "subject": "Subject of web",
                "committed_at": "2026-10-11T07:30:00+00:00"},
    }, "every repository whose commit was read; one that names none is left out, not invented"
    # Every other update leaves the stored commits alone.
    assert all(commits == "" for layer, commits in _progress if layer != "parsing")
