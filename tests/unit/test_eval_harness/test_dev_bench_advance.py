"""A bench copy's own tree, and the accepted result of a task moved into it (owner decision 2026-10-29).

Real git in a temporary directory stands for the host's projects directory and for the VM's tree; the services
are doubles answering with the real wire messages (`ai_council_proto`). What the analysis makes of the files it
is sent is the product's own road (the hooks' session batch) and is checked on the live stand, not here.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval.dev_bench import accepted, own_tree
from ai_council_eval.dev_bench.own_tree import OwnTree, ProjectsDir, TreeRefusedError
from ai_council_eval.dev_bench.project_copy import COPY_MARK, CopyRefusedError, Polling, Stubs
from ai_council_proto.ai_council.orchestrator.v1 import StartAnalysisResponse
from ai_council_proto.ai_council.state.v1 import (
    AnalysisJob,
    GetJobResponse,
    GetProjectResponse,
    JobStatus,
    Project,
    Repository,
)

COPY = "22222222-2222-4222-8222-222222222222"
REPO = "keycloak-bench"
SOURCE_PATH = f"/projects/{REPO}"


@pytest.fixture(autouse=True)
def _plain_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """The person's own git configuration (signing, hooks, templates) stays out of both sides."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(tree: Path, files: dict[str, str | None], message: str) -> str:
    for rel, text in files.items():
        if text is None:
            _git(tree, "rm", "-q", rel)
            continue
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text(text)
        _git(tree, "add", rel)
    _git(tree, "-c", "user.name=bench", "-c", "user.email=bench@bench.invalid", "commit", "-q", "-m", message)
    return _git(tree, "rev-parse", "HEAD")


@pytest.fixture
def projects(tmp_path: Path) -> ProjectsDir:
    """`/projects` on the host: the frozen source's tree at its base commit."""
    source = tmp_path / "projects" / REPO
    source.mkdir(parents=True)
    _git(source, "init", "-q", "-b", "main")
    _commit(source, {"src/A.java": "class A {}\n", "src/Gone.java": "class Gone {}\n"}, "base")
    return ProjectsDir(tmp_path / "projects")


def _vm(tmp_path: Path, projects: ProjectsDir) -> Path:
    """The VM's tree: a clone of the source at the same base, where the agent's result is committed."""
    vm = tmp_path / "vm"
    _git(tmp_path, "clone", "-q", str(projects.host / REPO), str(vm))
    return vm


def _bundle(vm: Path, base: str, name: str = "accepted.bundle") -> Path:
    path = vm.parent / name
    _git(vm, "bundle", "create", "-q", str(path), f"{base}..HEAD")
    return path


class _State:
    def __init__(self, tree: OwnTree | None, statuses: list[JobStatus], commits: dict[str, Any] | None = None,
                 mark: dict[str, Any] | None = None) -> None:
        settings = {COPY_MARK: {"source_project_id": "src"} | ({"tree": tree.mark()} if tree else {})}
        self.project = Project(
            id=COPY, name="keycloak-bench-b", owner_id="u-1",
            settings_json=json.dumps(settings if mark is None else mark),
            repositories=[Repository(id="r-1", name=REPO, local_path=tree.local_path if tree else SOURCE_PATH)])
        self.statuses = statuses
        self.commits = commits
        self.asked = 0

    async def get_project(self, request: Any) -> GetProjectResponse:  # noqa: ANN401
        return GetProjectResponse(project=self.project)

    async def get_job(self, request: Any) -> GetJobResponse:  # noqa: ANN401
        status = self.statuses[min(self.asked, len(self.statuses) - 1)]
        self.asked += 1
        return GetJobResponse(job=AnalysisJob(id=request.id, project_id=COPY, status=status,
                                              error_message="layer L3 failed" if status == JobStatus.FAILED else "",
                                              commits_json=json.dumps(self.commits) if self.commits else ""))


class _Orchestrator:
    def __init__(self) -> None:
        self.requests: list[Any] = []

    async def start_analysis(self, request: Any) -> StartAnalysisResponse:  # noqa: ANN401
        self.requests.append(request)
        return StartAnalysisResponse(job_id=f"job-{len(self.requests)}", workflow_id="w")


async def _no_sleep(_: float) -> None:
    return None


async def _advance(state: _State, orchestrator: _Orchestrator, projects: ProjectsDir, bundle: Path, commit: str,
                   wait_s: float = 3_600.0) -> accepted.AdvanceReport:
    return await accepted.advance(Stubs(state, None, None, orchestrator), projects, COPY,
                                  accepted.Accepted(bundle, commit), Polling(wait_s, 0, _no_sleep))


@pytest.mark.asyncio
class TestTheCopysOwnTree:
    async def test_it_is_the_source_at_its_head_on_its_branch_with_no_remote_and_marked(
        self, projects: ProjectsDir,
    ) -> None:
        source = projects.host / REPO
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")

        assert tree.path == projects.host / "keycloak-bench-b" and tree.local_path == "/projects/keycloak-bench-b"
        assert _git(tree.path, "rev-parse", "HEAD") == _git(source, "rev-parse", "HEAD")
        assert _git(tree.path, "symbolic-ref", "--short", "HEAD") == "main"
        assert _git(tree.path, "remote") == "", "a copy's tree fetches from nowhere"
        assert _git(tree.path, "status", "--porcelain", "--ignored") == "", "the marks live inside .git"
        assert (tree.path / ".git" / own_tree.MARK_FILE).read_text().strip() == tree.token
        assert own_tree.analysed(tree) == _git(source, "rev-parse", "HEAD"), "its graph is the source's"

    @pytest.mark.parametrize("stray", ["untracked.txt", "ignored.log"])
    async def test_a_source_holding_what_its_commit_does_not_gives_no_tree(
        self, projects: ProjectsDir, stray: str,
    ) -> None:
        source = projects.host / REPO
        _commit(source, {".gitignore": "*.log\n"}, "ignore logs")
        (source / stray).write_text("left by a build\n")
        with pytest.raises(TreeRefusedError, match="its commit does not"):
            await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        assert not (projects.host / "keycloak-bench-b").exists()

    @pytest.mark.parametrize("name", ["../outside", "a/b", ".hidden", ""])
    async def test_a_name_that_is_not_a_directory_beside_the_source_is_refused(
        self, projects: ProjectsDir, name: str,
    ) -> None:
        with pytest.raises(TreeRefusedError, match="not a directory name"):
            await own_tree.make_tree(projects, SOURCE_PATH, name)

    async def test_a_tree_is_never_made_over_an_existing_directory(self, projects: ProjectsDir) -> None:
        taken = projects.host / "keycloak-bench-b"
        taken.mkdir()
        (taken / "someone-else.txt").write_text("mine\n")
        with pytest.raises(TreeRefusedError, match="already exists"):
            await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        assert (taken / "someone-else.txt").read_text() == "mine\n"

    async def test_a_tree_whose_mark_is_not_the_copys_is_not_held(self, projects: ProjectsDir) -> None:
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        (tree.path / ".git" / own_tree.MARK_FILE).write_text("another copy\n")
        with pytest.raises(TreeRefusedError, match="not this copy's tree"):
            own_tree.held_tree(projects, {"tree": tree.mark()})


@pytest.mark.asyncio
class TestAdvance:
    async def test_the_accepted_commit_moves_the_tree_and_the_files_it_changed_are_analysed(
        self, tmp_path: Path, projects: ProjectsDir,
    ) -> None:
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        vm = _vm(tmp_path, projects)
        base = _git(vm, "rev-parse", "HEAD")
        result = _commit(vm, {"src/A.java": "class A { int x; }\n", "src/B.java": "class B {}\n",
                              "src/Gone.java": None}, "task 1")
        state, orchestrator = _State(tree, [JobStatus.RUNNING, JobStatus.COMPLETED]), _Orchestrator()

        report = await _advance(state, orchestrator, projects, _bundle(vm, base), result)

        assert _git(tree.path, "rev-parse", "HEAD") == result
        assert _git(tree.path, "symbolic-ref", "--short", "HEAD") == "main"
        assert _git(tree.path, "status", "--porcelain") == ""
        [asked] = orchestrator.requests
        assert (asked.project_id, asked.user_id) == (COPY, "u-1")
        assert sorted(asked.changed_files) == [f"{REPO}/src/A.java", f"{REPO}/src/B.java", f"{REPO}/src/Gone.java"], (
            "every file between the two commits, the deleted one too, under the repository's name")
        assert state.asked == 2, "the job is followed to its end"
        assert (report.status, report.known) == ("COMPLETED", True)
        assert own_tree.analysed(tree) == result

    @pytest.mark.parametrize("rewrite", ["amend", "orphan"])
    async def test_a_result_that_does_not_build_on_what_council_knows_is_refused_and_moves_nothing(
        self, tmp_path: Path, projects: ProjectsDir, rewrite: str,
    ) -> None:
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        known = own_tree.analysed(tree)
        vm = _vm(tmp_path, projects)
        if rewrite == "amend":
            (vm / "src/A.java").write_text("class A { /* history rewritten */ }\n")
            _git(vm, "-c", "user.name=b", "-c", "user.email=b@b.invalid", "commit", "-q", "-a", "--amend", "-m", "x")
            bundle = vm.parent / "rewritten.bundle"
            _git(vm, "bundle", "create", "-q", str(bundle), "HEAD")
        else:
            _git(vm, "checkout", "-q", "--orphan", "elsewhere")
            bundle = vm.parent / "elsewhere.bundle"
            _commit(vm, {"other.txt": "unrelated\n"}, "unrelated history")
            _git(vm, "bundle", "create", "-q", str(bundle), "HEAD")
        orchestrator = _Orchestrator()

        with pytest.raises(TreeRefusedError, match="does not descend"):
            await _advance(_State(tree, [JobStatus.COMPLETED]), orchestrator, projects, bundle,
                           _git(vm, "rev-parse", "HEAD"))

        assert _git(tree.path, "rev-parse", "HEAD") == known and own_tree.analysed(tree) == known
        assert orchestrator.requests == []

    async def test_a_failed_analysis_leaves_what_council_knows_and_the_next_advance_asks_again(
        self, tmp_path: Path, projects: ProjectsDir,
    ) -> None:
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        known = own_tree.analysed(tree)
        vm = _vm(tmp_path, projects)
        result = _commit(vm, {"src/B.java": "class B {}\n"}, "task 1")
        bundle = _bundle(vm, known)
        orchestrator = _Orchestrator()

        failed = await _advance(_State(tree, [JobStatus.FAILED]), orchestrator, projects, bundle, result)
        assert (failed.status, failed.error, failed.known) == ("FAILED", "layer L3 failed", False)
        assert _git(tree.path, "rev-parse", "HEAD") == result, "the tree moved"
        assert own_tree.analysed(tree) == known, "what Council knows did not"

        again = await _advance(_State(tree, [JobStatus.COMPLETED]), orchestrator, projects, bundle, result)
        assert [list(r.changed_files) for r in orchestrator.requests] == [[f"{REPO}/src/B.java"]] * 2
        assert again.known and own_tree.analysed(tree) == result

    async def test_the_same_commit_again_is_a_no_op_that_says_so(
        self, tmp_path: Path, projects: ProjectsDir,
    ) -> None:
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        vm = _vm(tmp_path, projects)
        result = _commit(vm, {"src/B.java": "class B {}\n"}, "task 1")
        bundle = _bundle(vm, own_tree.analysed(tree))
        orchestrator = _Orchestrator()
        await _advance(_State(tree, [JobStatus.COMPLETED]), orchestrator, projects, bundle, result)

        again = await _advance(_State(tree, [JobStatus.COMPLETED]), orchestrator, projects, bundle, result)

        assert len(orchestrator.requests) == 1
        assert (again.asked, again.known, again.job_id, again.changed_files) == (False, True, "", [])

    async def test_a_job_that_checked_out_another_commit_is_not_taken_as_knowing_this_one(
        self, tmp_path: Path, projects: ProjectsDir,
    ) -> None:
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        known = own_tree.analysed(tree)
        vm = _vm(tmp_path, projects)
        result = _commit(vm, {"src/B.java": "class B {}\n"}, "task 1")
        state = _State(tree, [JobStatus.COMPLETED], commits={REPO: {"sha": known, "subject": "base"}})

        report = await _advance(state, _Orchestrator(), projects, _bundle(vm, known), result)

        assert (report.status, report.analysed_head, report.known) == ("COMPLETED", known, False)
        assert own_tree.analysed(tree) == known

    async def test_a_job_still_running_when_the_wait_ends_names_itself_and_moves_nothing_council_knows(
        self, tmp_path: Path, projects: ProjectsDir,
    ) -> None:
        tree = await own_tree.make_tree(projects, SOURCE_PATH, "keycloak-bench-b")
        known = own_tree.analysed(tree)
        vm = _vm(tmp_path, projects)
        result = _commit(vm, {"src/B.java": "class B {}\n"}, "task 1")

        with pytest.raises(CopyRefusedError, match="job-1 is still RUNNING"):
            await _advance(_State(tree, [JobStatus.RUNNING]), _Orchestrator(), projects, _bundle(vm, known), result,
                           wait_s=0)
        assert own_tree.analysed(tree) == known

    @pytest.mark.parametrize(("mark", "says"), [
        ({"knowledge_review": {}}, "not a bench copy"),
        ({COPY_MARK: {"source_project_id": "src"}}, "no tree of its own"),
    ])
    async def test_a_project_with_no_tree_of_its_own_is_refused(
        self, tmp_path: Path, projects: ProjectsDir, mark: dict[str, Any], says: str,
    ) -> None:
        orchestrator = _Orchestrator()
        with pytest.raises(CopyRefusedError, match=says):
            await _advance(_State(None, [JobStatus.COMPLETED], mark=mark), orchestrator, projects,
                           tmp_path / "none.bundle", "HEAD")
        assert orchestrator.requests == []
