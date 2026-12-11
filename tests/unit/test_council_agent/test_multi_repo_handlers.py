"""Multi-repo (container stand) behaviour of the agent git handlers (M5.2).

Real git repos under tmp dirs; the container stand mimics what
``clone_repo``'s multi mode produces: ``task-<id>/<repo>/.git``.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import tarfile
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    CommitRequest,
    GetDiffRequest,
    GetWorkTreeSnapshotRequest,
)
from council_agent.git_identity import GitIdentityError, compute_stand_identity
from council_agent.handlers.commit import commit
from council_agent.handlers.get_diff import get_diff
from council_agent.handlers.work_tree_snapshot import get_work_tree_snapshot
from council_agent.stand_layout import (
    StandRepo,
    split_path_filter,
    stand_repos,
)

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _make_repo(parent: Path, name: str, files: dict[str, str]) -> Path:
    repo = parent / name
    repo.mkdir(parents=True)
    _git(repo, "init", "--initial-branch=main")
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "init")
    return repo


@pytest.fixture
def stand(tmp_path: Path) -> Path:
    """Container stand with two repos, each with one committed file."""
    stand_dir = tmp_path / "task-t1"
    _make_repo(stand_dir, "api", {"src/app.py": "x = 1\n"})
    _make_repo(stand_dir, "web", {"index.html": "<html/>\n"})
    return stand_dir


class TestStandLayout:
    def test_container_stand_lists_repos_sorted(self, stand: Path) -> None:
        repos = stand_repos(stand)
        assert [r.name for r in repos] == ["api", "web"]

    def test_legacy_stand_is_single_unnamed_repo(self, tmp_path: Path) -> None:
        repo = _make_repo(tmp_path, "task-legacy", {"a.txt": "1\n"})
        assert stand_repos(repo) == [StandRepo(name="", path=repo)]

    def test_split_path_filter_by_repo_prefix(self, stand: Path) -> None:
        repos = stand_repos(stand)
        split = split_path_filter(
            ["api/src/app.py", "web", "ghost/x.txt"], repos,
        )
        assert split == {"api": ["src/app.py"], "web": ["."]}


@pytest.mark.asyncio
class TestMultiRepoGetDiff:
    async def test_changes_in_both_repos_aggregate_with_prefixes(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        (stand / "api" / "src" / "app.py").write_text("x = 2\n")
        (stand / "web" / "new.js").write_text("let a;\n")
        out = await get_diff(
            GetDiffRequest(task_id="t1", include_untracked=True),
            work_dir=tmp_path,
        )
        assert out.error == ""
        resp = out.response
        # Tracked change carries the repo prefix in the diff headers.
        assert "a/api/src/app.py" in resp.diff
        assert "b/api/src/app.py" in resp.diff
        # Untracked synthetic block is prefixed too.
        assert "b/web/new.js" in resp.diff
        paths = {f.path for f in resp.files}
        assert paths == {"api/src/app.py", "web/new.js"}
        assert resp.files_changed == 2
        assert resp.head_sha == _git(stand / "api", "rev-parse", "HEAD")

    async def test_repo_anchors_json_scopes_committed_work(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        api = stand / "api"
        base = _git(api, "rev-parse", "HEAD")
        (api / "src" / "app.py").write_text("x = 3\n")
        _git(api, "add", "-A")
        _git(api, "commit", "-m", "change")
        out = await get_diff(
            GetDiffRequest(
                task_id="t1",
                repo_anchors_json=json.dumps({"api": base}),
            ),
            work_dir=tmp_path,
        )
        assert out.error == ""
        # Committed-on-branch change is visible against the per-repo anchor.
        assert "a/api/src/app.py" in out.response.diff

    async def test_paths_filter_selects_single_repo(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        (stand / "api" / "src" / "app.py").write_text("x = 9\n")
        (stand / "web" / "index.html").write_text("<body/>\n")
        out = await get_diff(
            GetDiffRequest(task_id="t1", paths=["web/index.html"]),
            work_dir=tmp_path,
        )
        assert out.error == ""
        assert {f.path for f in out.response.files} == {"web/index.html"}


@pytest.mark.asyncio
class TestMultiRepoCommitDiff:
    """Opening ONE commit from the timeline on a stand with two repos.

    A commit lives in exactly one repository, so on a container stand every
    OTHER repo legitimately lacks the sha. Before 2026-08-26 ``get_diff``
    validated ``commit_sha`` inside the per-repo loop and turned that normal
    answer into a whole-response failure — measured live on git_test/git_test2
    as "repo git_test2: commit 82bd7b9... does not exist in this repository",
    which made every click in the commit timeline a hard error.

    The discriminating inputs are BOTH orders: repos are iterated sorted, so a
    commit in ``web`` fails on ``api`` first, and a commit in ``api`` succeeds
    on ``api`` and then fails on ``web``. Testing one order only would leave
    half the defect alive.
    """

    async def test_commit_in_the_second_repo_opens(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        web = stand / "web"
        (web / "new.js").write_text("let a;\n")
        _git(web, "add", "-A")
        _git(web, "commit", "-m", "web: add new.js")
        sha = _git(web, "rev-parse", "HEAD")

        out = await get_diff(
            GetDiffRequest(task_id="t1", commit_sha=sha), work_dir=tmp_path,
        )

        assert out.error == ""
        # The body is THAT commit's, prefixed with its repo — not an empty
        # response produced by skipping every repo, which is what a `continue`
        # applied one repo too widely would return.
        assert {f.path for f in out.response.files} == {"web/new.js"}
        assert "b/web/new.js" in out.response.diff

    async def test_commit_in_the_first_repo_opens(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        api = stand / "api"
        (api / "src" / "app.py").write_text("x = 42\n")
        _git(api, "add", "-A")
        _git(api, "commit", "-m", "api: bump")
        sha = _git(api, "rev-parse", "HEAD")

        out = await get_diff(
            GetDiffRequest(task_id="t1", commit_sha=sha), work_dir=tmp_path,
        )

        assert out.error == ""
        assert {f.path for f in out.response.files} == {"api/src/app.py"}
        assert "x = 42" in out.response.diff

    async def test_a_sha_no_repo_owns_is_refused_by_name(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        """The positive control: skipping must not swallow a bad sha.

        Without this, deleting the validation entirely would pass the two
        tests above.
        """
        ghost = "0" * 40

        out = await get_diff(
            GetDiffRequest(task_id="t1", commit_sha=ghost), work_dir=tmp_path,
        )

        assert ghost in out.error
        assert "does not exist in any repository of this task" in out.error
        assert out.response.files == []

    async def test_a_revision_expression_is_still_refused(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        """Second control: the hex whitelist is a DIFFERENT error and survives.

        ``HEAD~1`` names an object the operator was never shown. Its rejection
        must stay a per-repo hard failure, not become "no repo owns it" — the
        two say different things to the reader and only one of them is true.
        """
        out = await get_diff(
            GetDiffRequest(task_id="t1", commit_sha="HEAD~1"), work_dir=tmp_path,
        )

        assert "invalid commit_sha" in out.error
        assert "revision expressions are not accepted" in out.error


@pytest.mark.asyncio
class TestMultiRepoCommit:
    async def test_commits_only_dirty_repos(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        (stand / "api" / "src" / "app.py").write_text("x = 5\n")
        before_web = _git(stand / "web", "rev-parse", "HEAD")
        out = await commit(
            CommitRequest(task_id="t1", message="feat: change api"),
            work_dir=tmp_path,
        )
        assert out.error == ""
        assert out.response.commit_sha == _git(stand / "api", "rev-parse", "HEAD")
        assert out.response.commit_subject == "feat: change api"
        # Clean repo untouched.
        assert _git(stand / "web", "rev-parse", "HEAD") == before_web

    async def test_staged_paths_split_by_repo_prefix(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        (stand / "api" / "src" / "app.py").write_text("x = 6\n")
        (stand / "web" / "index.html").write_text("<div/>\n")
        out = await commit(
            CommitRequest(
                task_id="t1", message="feat: web only",
                staged_paths=["web/index.html"],
            ),
            work_dir=tmp_path,
        )
        assert out.error == ""
        # web committed; api stays dirty.
        assert _git(stand / "web", "log", "-1", "--format=%s") == "feat: web only"
        assert "app.py" in _git(stand / "api", "status", "--porcelain")

    async def test_all_clean_surfaces_nothing_to_commit(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        out = await commit(
            CommitRequest(task_id="t1", message="noop"),
            work_dir=tmp_path,
        )
        assert "nothing to commit" in out.error


@pytest.mark.asyncio
class TestMultiRepoSnapshot:
    async def test_snapshot_prefixes_paths_and_includes_root_files(
        self, stand: Path, tmp_path: Path,
    ) -> None:
        (stand / "CLAUDE.md").write_text("intro\n")
        out = await get_work_tree_snapshot(
            GetWorkTreeSnapshotRequest(task_id="t1"),
            work_dir=tmp_path,
        )
        assert out.error == ""
        with tarfile.open(
            fileobj=io.BytesIO(out.response.snapshot_targz), mode="r:gz",
        ) as tar:
            names = set(tar.getnames())
        assert "api/src/app.py" in names
        assert "web/index.html" in names
        assert "CLAUDE.md" in names
        assert out.response.head_sha == _git(stand / "api", "rev-parse", "HEAD")


@pytest.mark.asyncio
class TestStandIdentity:
    async def test_any_repo_change_flips_stand_hash(self, stand: Path) -> None:
        first = await compute_stand_identity(stand)
        (stand / "web" / "index.html").write_text("<p/>\n")
        second = await compute_stand_identity(stand)
        assert first.working_tree_hash != second.working_tree_hash
        assert first.head_sha == second.head_sha  # first repo untouched

    async def test_legacy_stand_matches_single_repo_identity(
        self, tmp_path: Path,
    ) -> None:
        from council_agent.git_identity import compute_diff_identity

        repo = _make_repo(tmp_path, "task-x", {"a.txt": "1\n"})
        (repo / "a.txt").write_text("2\n")
        legacy = await compute_diff_identity(repo)
        stand = await compute_stand_identity(repo)
        assert stand == legacy


# asyncio import kept for parity with sibling handler tests (fixtures may
# extend to event-loop control later).
_ = asyncio


@pytest.mark.asyncio
class TestStandIntroFiles:
    """M5.3: Council-composed intro lands at the stand root."""

    async def test_multi_clone_writes_intro(self, tmp_path: Path) -> None:
        from ai_council_proto.ai_council.agent.v1 import (
            CloneRepoRequest,
            RepoCloneSpec,
        )
        from council_agent.handlers.clone_repo import clone_repo

        up = _make_repo(tmp_path / "ups", "api", {"a.py": "x=1\n"})
        intro = (
            "<!-- generated by AI Council (ADR-046) — do not edit -->\n"
            "# Project: demo\n"
        )
        out = await clone_repo(
            CloneRepoRequest(
                task_id="ti1", branch="feat/i",
                repos=[RepoCloneSpec(
                    name="api", kind="forge",
                    canonical_url=f"file://{up.resolve()}",
                    branch="feat/i", base_branch="main",
                )],
                intro_markdown=intro,
            ),
            work_dir=tmp_path / "work",
        )
        assert out.error == ""
        stand = Path(out.response.stand_path)
        for name in ("CLAUDE.md", "AGENTS.md", "GEMINI.md"):
            assert (stand / name).read_text() == intro

    async def test_user_authored_root_file_preserved(
        self, tmp_path: Path,
    ) -> None:
        from council_agent.intro_files import write_intro_files

        stand = tmp_path / "stand"
        stand.mkdir()
        (stand / "CLAUDE.md").write_text("# operator notes\n")
        written = write_intro_files(
            stand,
            "<!-- generated by AI Council (ADR-046) — do not edit -->\nX\n",
        )
        assert "CLAUDE.md" not in written
        assert (stand / "CLAUDE.md").read_text() == "# operator notes\n"
        assert (stand / "AGENTS.md").exists()

    async def test_bundle_repo_name_mode_writes_intro(
        self, tmp_path: Path,
    ) -> None:
        import subprocess as sp

        from ai_council_proto.ai_council.agent.v1 import FetchLocalBundleRequest
        from council_agent.handlers.fetch_local_bundle import (
            BundleChunk,
            fetch_local_bundle,
        )

        upstream = _make_repo(tmp_path / "ups", "lib", {"x.txt": "1\n"})
        bundle_file = tmp_path / "b.bundle"
        sp.run(["git", "-C", str(upstream), "bundle", "create",
                str(bundle_file), "main"],
               check=True, capture_output=True,
               env={**os.environ, **_GIT_ENV})
        queue: asyncio.Queue[BundleChunk] = asyncio.Queue()
        raw = bundle_file.read_bytes()
        queue.put_nowait(BundleChunk(
            request_id="r1", data=raw, eof=False))
        queue.put_nowait(BundleChunk(request_id="r1", eof=True))
        intro = (
            "<!-- generated by AI Council (ADR-046) — do not edit -->\n# P\n"
        )
        out = await fetch_local_bundle(
            FetchLocalBundleRequest(
                task_id="ti2", branch="main", repo_name="lib",
                intro_markdown=intro,
            ),
            work_dir=tmp_path / "work",
            chunk_queue=queue,
        )
        assert out.error == "", out.error
        stand = Path(out.response.stand_path)
        assert (stand / "CLAUDE.md").read_text() == intro
        assert (stand / "lib" / ".git").is_dir()


class TestUnreadableEntriesAreNotRepos:
    """`Path.exists()` raises on a directory this process cannot search.

    A build running as root inside the task container leaves root-owned,
    mode-0500 directories in the worktree. Probing one for `.git` raised
    PermissionError out of `stand_repos`, through `compute_stand_identity`, out
    of the file watcher's periodic loop — which then simply ended, stopping
    change detection for EVERY task on the VM. Nothing reported a failure; the
    watcher was just gone. Found 2026-07-31 by planting one such stand.

    A directory we cannot look inside is not a repo. That is the whole rule.
    """

    def test_an_unsearchable_sibling_does_not_hide_the_real_repos(
        self, tmp_path: Path,
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        (tmp_path / "repo-a" / ".git").mkdir(parents=True)
        blocked = tmp_path / "repo-b"
        blocked.mkdir()
        blocked.chmod(0o000)
        try:
            assert [r.name for r in stand_repos(tmp_path)] == ["repo-a"]
        finally:
            blocked.chmod(0o700)

    def test_an_unsearchable_stand_root_yields_nothing(
        self, tmp_path: Path,
    ) -> None:
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        stand = tmp_path / "stand"
        stand.mkdir()
        stand.chmod(0o000)
        try:
            assert stand_repos(stand) == []
        finally:
            stand.chmod(0o700)

    async def test_identity_of_such_a_stand_does_not_raise(
        self, tmp_path: Path,
    ) -> None:
        """The full path the watcher takes, not just its first step."""
        if os.geteuid() == 0:
            pytest.skip("running as root — permission semantics don't apply")

        stand = tmp_path / "task-condemned"
        sub = stand / "sub"
        sub.mkdir(parents=True)
        sub.chmod(0o500)
        try:
            with contextlib.suppress(GitIdentityError):
                await compute_stand_identity(stand)
        finally:
            sub.chmod(0o700)
