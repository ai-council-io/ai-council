"""The seed's file list comes from the repository the run covers — not from a sibling.

A seed run is per `repositories` row (`SeedInput.repository_id`), and the read that turns a
merge commit into a file list used to take only `project_id`: it walked the project's whole
clone root and returned the first directory that answered. Two things follow from that, and
both are defects rather than shortcuts:

* **it can answer about the wrong repository.** Matching a unit of work across a project's
  repositories by anything weaker than the repository itself was measured on this install's
  own history at 6 wrong hits and 27 ambiguities in 50 (`knowledge/note/9e2886b5`);
* **it cannot answer at all for `provider='local'`.** There the row's path is a symlink into
  `projects_dir`, and what an operator registered as one repository is a directory holding
  several git roots — measured on `northwind-dwh`: `airflow`, `devenv`, `db-setup` under one row.

These tests drive real git repositories, because every behaviour under test is git's: what
`git show --first-parent --name-only` prints, and what a linked worktree's `.git` is. A fake
would only show that the author's idea of git matches the author's idea of git.
"""

from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest
from orchestrator_service.activities.seed_knowledge_from_history import (
    SeedInput,
    _files_from_local_clone,
)

_WORKFLOW = Path(
    "services/orchestrator/src/orchestrator_service/workflows/seed_project_knowledge.py",
)


def _git(cwd: Path, *args: str) -> str:
    out = subprocess.run(  # noqa: S603
        ["git", "-c", "safe.directory=*", "-C", str(cwd), *args],  # noqa: S607
        capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def _repo_with_commit(path: Path, filename: str) -> str:
    """A real repository with one commit touching ``filename``. Returns its sha."""
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "seed@example.invalid")
    _git(path, "config", "user.name", "Seed Test")
    (path / filename).parent.mkdir(parents=True, exist_ok=True)
    (path / filename).write_text("x\n")
    _git(path, "add", filename)
    _git(path, "commit", "-q", "-m", "a commit that touches one file")
    return _git(path, "rev-parse", "HEAD")


@pytest.fixture
def clones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from orchestrator_service.config import settings

    root = tmp_path / "clones"
    root.mkdir()
    monkeypatch.setattr(settings, "clones_dir", str(root))
    return root


class TestTheSeedReadsTheRepositoryItWasGiven:
    async def test_a_commit_of_a_sibling_repository_is_not_answered_for(
        self, clones: Path,
    ) -> None:
        """THE DISCRIMINATING INPUT — the sha lives in a repository we were NOT asked about.

        On a project whose repositories all answer, wrong-repository and right-repository
        are the same bytes, so a test built only from those is green against a reader that
        asks everybody. Here `repo-a` cannot possibly know this commit.
        """
        project = clones / "proj-1"
        _repo_with_commit(project / "repo-a", "a.txt")
        sha_in_b = _repo_with_commit(project / "repo-b", "b.txt")

        assert await _files_from_local_clone("proj-1", "repo-a", sha_in_b) is None

    async def test_the_named_repository_answers_for_its_own_commit(
        self, clones: Path,
    ) -> None:
        """CONTROL for the above: without it, `None` could mean the reader is simply dead."""
        project = clones / "proj-1"
        _repo_with_commit(project / "repo-a", "a.txt")
        sha_in_b = _repo_with_commit(project / "repo-b", "b.txt")

        assert await _files_from_local_clone("proj-1", "repo-b", sha_in_b) == ["b.txt"]

    async def test_a_registered_tree_that_contains_repositories_is_descended_into(
        self, clones: Path,
    ) -> None:
        """The `provider='local'` layout: the row names a container, not a repository.

        This is the case the one-level walk could never reach — `<clones>/<pid>/<name>` has
        no `.git` of its own, so the previous reader skipped it and returned nothing, for
        every commit, forever.
        """
        container = clones / "proj-1" / "northwind-dwh"
        container.mkdir(parents=True)
        sha = _repo_with_commit(container / "airflow", "dags/load.py")

        assert await _files_from_local_clone(
            "proj-1", "northwind-dwh", sha,
        ) == ["dags/load.py"]

    async def test_a_linked_worktree_is_a_repository_too(self, clones: Path) -> None:
        """`.git` may be a FILE — a worktree's `gitdir:` pointer.

        `tree_unreadable_reason` says so where the product decides what a repository is; the
        reader this replaces tested `.is_dir()` and so walked straight past one.
        """
        container = clones / "proj-1" / "container"
        container.mkdir(parents=True)
        # The origin lives OUTSIDE the clone root, so the only thing the seed can find is
        # the worktree. Hiding the origin by moving its `.git` would not work: a worktree's
        # `.git` FILE points into the origin's, so that breaks the worktree instead.
        origin = clones.parent / "origin"
        _repo_with_commit(origin, "kept.txt")
        (origin / "later.txt").write_text("y\n")
        _git(origin, "add", "later.txt")
        _git(origin, "commit", "-q", "-m", "a second commit, so a branch can point at it")
        _git(origin, "branch", "side")
        _git(origin, "worktree", "add", "-q", str(container / "wt"), "side")
        sha = _git(origin, "rev-parse", "side")

        assert (container / "wt" / ".git").is_file()
        assert await _files_from_local_clone("proj-1", "container", sha) == ["later.txt"]

    async def test_without_a_name_the_previous_behaviour_is_kept(
        self, clones: Path,
    ) -> None:
        """CONTROL in the other direction: the change is additive, not a new requirement.

        An in-flight workflow built before this field existed sends no name. That must
        degrade to the sibling walk it already did — not to silence, which would turn a
        deploy into a period where no seeded entry cites anything.
        """
        project = clones / "proj-1"
        _repo_with_commit(project / "repo-a", "a.txt")
        sha_in_b = _repo_with_commit(project / "repo-b", "b.txt")

        assert await _files_from_local_clone("proj-1", "", sha_in_b) == ["b.txt"]

    async def test_a_clone_root_that_does_not_exist_is_not_an_error(
        self, clones: Path,
    ) -> None:
        """Opportunistic by design: no clone means no anchors, never a failed seed."""
        assert await _files_from_local_clone("proj-1", "repo-a", "deadbeef") is None


class TestTheWorkflowHandsTheActivityThatName:
    """Derived from the construction site, not restated.

    The activity cannot ask which repository it covers; the workflow is the only place that
    knows. A test naming the field in a list of its own would be written by the same hand
    that would forget to pass it.
    """

    @staticmethod
    def _seed_input_call() -> ast.Call:
        tree = ast.parse(_WORKFLOW.read_text())
        calls = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "SeedInput"
        ]
        assert len(calls) == 1, f"expected one SeedInput construction, found {len(calls)}"
        return calls[0]

    def test_the_repository_name_reaches_the_activity(self) -> None:
        keywords = {k.arg: k.value for k in self._seed_input_call().keywords}
        assert "repo_name" in keywords, (
            "the workflow builds SeedInput without repo_name, so the activity is back to "
            "guessing which of the project's repositories a commit belongs to"
        )
        value = keywords["repo_name"]
        assert isinstance(value, ast.Attribute)
        assert value.attr == "repository_name"

    def test_the_control_field_is_still_a_different_target_attribute(self) -> None:
        """Without this, a walk that matched anything would satisfy the test above."""
        keywords = {k.arg: k.value for k in self._seed_input_call().keywords}
        value = keywords["repository_id"]
        assert isinstance(value, ast.Attribute)
        assert value.attr == "repository_id"

    def test_the_activity_declares_the_field_it_is_handed(self) -> None:
        assert "repo_name" in SeedInput.__dataclass_fields__
        assert SeedInput.__dataclass_fields__["repo_name"].default == ""
