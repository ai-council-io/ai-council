"""Tests for incremental-path repo-prefix normalization (M2.6, ADR-046)."""

from __future__ import annotations

from pathlib import Path

from analysis_worker.repo_paths import (
    normalize_incremental_path,
    repo_dir_names,
)


def _repo(root: Path, name: str, *files: str) -> Path:
    repo = root / name
    (repo / ".git").mkdir(parents=True)
    for f in files:
        p = repo / f
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x = 1")
    return repo


class TestRepoDirNames:
    def test_lists_git_dirs_sorted(self, tmp_path: Path) -> None:
        _repo(tmp_path, "web")
        _repo(tmp_path, "api")
        (tmp_path / "notes").mkdir()  # no .git — not a repo
        assert repo_dir_names(tmp_path) == ["api", "web"]

    def test_symlinked_repo_included(self, tmp_path: Path) -> None:
        live = _repo(tmp_path / "elsewhere", "app")
        root = tmp_path / "root"
        root.mkdir()
        (root / "app").symlink_to(live, target_is_directory=True)
        assert repo_dir_names(root) == ["app"]

    def test_missing_root_is_empty(self, tmp_path: Path) -> None:
        assert repo_dir_names(tmp_path / "ghost") == []

    def test_a_symlinked_tree_with_no_git_is_still_a_repo(self, tmp_path: Path) -> None:
        """A `local` project's tree need not be a git repository — a supported shape, and the
        smoke fixture is one. Every fixture above hands the symlinked tree a `.git`, so the
        shape that ships was the one nothing covered: on the live stack the worker read every
        edit to such a project as a deletion (measured 2026-09-14)."""
        live = tmp_path / "elsewhere" / "plain"
        (live / "inventory").mkdir(parents=True)
        root = tmp_path / "root"
        root.mkdir()
        (root / "app").symlink_to(live, target_is_directory=True)

        assert repo_dir_names(root) == ["app"]


class TestNormalizeIncrementalPath:
    def test_legacy_root_path_unchanged(self, tmp_path: Path) -> None:
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "main.py").write_text("x = 1")
        assert normalize_incremental_path(tmp_path, "src/main.py") == "src/main.py"

    def test_repo_blind_path_gets_prefix(self, tmp_path: Path) -> None:
        _repo(tmp_path, "api", "src/main.py")
        assert (
            normalize_incremental_path(tmp_path, "src/main.py")
            == "api/src/main.py"
        )

    def test_already_prefixed_path_unchanged(self, tmp_path: Path) -> None:
        _repo(tmp_path, "api", "src/main.py")
        assert (
            normalize_incremental_path(tmp_path, "api/src/main.py")
            == "api/src/main.py"
        )

    def test_ambiguous_path_deterministic_first(self, tmp_path: Path) -> None:
        _repo(tmp_path, "web", "src/main.py")
        _repo(tmp_path, "api", "src/main.py")
        # Sorted order → "api" wins deterministically.
        assert (
            normalize_incremental_path(tmp_path, "src/main.py")
            == "api/src/main.py"
        )

    def test_missing_everywhere_unchanged(self, tmp_path: Path) -> None:
        _repo(tmp_path, "api", "src/main.py")
        assert normalize_incremental_path(tmp_path, "gone.py") == "gone.py"

    def test_symlinked_repo_resolves(self, tmp_path: Path) -> None:
        live = _repo(tmp_path / "elsewhere", "app", "app.py")
        root = tmp_path / "root"
        root.mkdir()
        (root / "app").symlink_to(live, target_is_directory=True)
        assert normalize_incremental_path(root, "app.py") == "app/app.py"

    def test_empty_path_unchanged(self, tmp_path: Path) -> None:
        assert normalize_incremental_path(tmp_path, "") == ""

    def test_a_no_git_symlinked_tree_gets_the_prefix(self, tmp_path: Path) -> None:
        """The shape the smoke fixture has, and the one production read as a deletion: the hook
        reports `inventory/models.py`, the root holds only a symlink to a non-git tree."""
        live = tmp_path / "elsewhere" / "plain"
        (live / "inventory").mkdir(parents=True)
        (live / "inventory" / "models.py").write_text("x = 1")
        root = tmp_path / "root"
        root.mkdir()
        (root / "app").symlink_to(live, target_is_directory=True)

        assert (
            normalize_incremental_path(root, "inventory/models.py")
            == "app/inventory/models.py"
        )
