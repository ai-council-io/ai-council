"""Where a project's analysed tree lives, and why it is ONE rule (AM-10.2.b).

``<clones_dir>/<project_id>/<repo_name>`` for every provider. A local repository's live tree
stays in ``projects_dir`` and is reached through a symlink planted in that root by
``_ensure_local_symlink`` (ADR-046), so following the layout is sufficient — there is no
provider branch to write, and ``<projects_dir>/<name>`` is never the answer. On a real stand
that path was a DIFFERENT tree that merely shared a name (its own remote, its own HEAD), and
freshness computed there would have answered confidently about code nobody analysed.

The reason string is the point of the return type: "no directory", "not a git repository" and
"the name is not usable" send the reader to three different places, and the RPC above this must
be able to say which.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from ai_council_shared.git_branches.clones import repo_tree

PROJECT = "a9000000-0000-4000-8000-000000000009"


def _git_init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(  # noqa: S603
        ["git", "init", "-q", str(path)],  # noqa: S607
        check=True, capture_output=True,
    )
    return path


class TestTheLayout:
    def test_a_named_repository_resolves_to_its_slot(self, tmp_path: Path) -> None:
        _git_init(tmp_path / PROJECT / "git_test")
        path, reason = repo_tree(tmp_path, PROJECT, "git_test")
        assert reason == ""
        assert path == tmp_path / PROJECT / "git_test"

    def test_an_empty_name_means_the_legacy_single_repo_root(self, tmp_path: Path) -> None:
        """Pre-ADR-046 clones sit AT the project root; ``sync_branches`` reads them the same
        way. The layout self-migrates on the next analysis run, so both shapes are live."""
        _git_init(tmp_path / PROJECT)
        path, reason = repo_tree(tmp_path, PROJECT, "")
        assert reason == ""
        assert path == tmp_path / PROJECT

    def test_a_local_repositorys_symlink_is_followed(self, tmp_path: Path) -> None:
        """The slot of a ``provider='local'`` repo is a symlink into ``projects_dir``."""
        live = _git_init(tmp_path / "elsewhere" / "live_tree")
        (tmp_path / PROJECT).mkdir(parents=True)
        (tmp_path / PROJECT / "live_tree").symlink_to(live, target_is_directory=True)
        _, reason = repo_tree(tmp_path, PROJECT, "live_tree")
        assert reason == ""


class TestTheReasonNamesWhatIsWrong:
    def test_a_missing_directory_says_so_and_still_reports_the_path(
        self, tmp_path: Path,
    ) -> None:
        path, reason = repo_tree(tmp_path, PROJECT, "never_cloned")
        assert "no directory" in reason
        assert str(path) in reason

    def test_a_directory_without_git_is_not_a_repository(self, tmp_path: Path) -> None:
        (tmp_path / PROJECT / "plain").mkdir(parents=True)
        _, reason = repo_tree(tmp_path, PROJECT, "plain")
        assert "not a git repository" in reason

    def test_a_missing_project_root_is_reported_as_the_missing_root(
        self, tmp_path: Path,
    ) -> None:
        path, reason = repo_tree(tmp_path, PROJECT, "")
        assert "no directory" in reason
        assert str(path) == str(tmp_path / PROJECT)


class TestNothingEscapesTheClonesRoot:
    """Names come from our own DB, so this is defence-in-depth — the same guard
    ``clone_repo._REPO_NAME_RE`` applies on the write side."""

    @pytest.mark.parametrize("name", ["..", ".", "a/b", "/abs", "../other", ".hidden"])
    def test_an_unusable_repository_name_is_refused(self, tmp_path: Path, name: str) -> None:
        _, reason = repo_tree(tmp_path, PROJECT, name)
        assert "repository name" in reason

    @pytest.mark.parametrize("pid", ["..", "../other", "a/b", ""])
    def test_an_unusable_project_id_is_refused(self, tmp_path: Path, pid: str) -> None:
        _, reason = repo_tree(tmp_path, pid, "git_test")
        assert "project id" in reason
