"""Every file under tests/ that git ignores is Python's bytecode cache — never something a test reads.

A file git ignores exists only on the machine that wrote it. A test reading it is green there and
red in every clone, and in every copy of the tree built from what git would commit. A recorded
smoke leg's ``install.log`` was such a file twice: first under ``*_leg_evidence/``, then one
directory deeper, past the exception written for the first case.

What this does NOT see: a test input outside tests/, a file a test creates while it runs, and a
file that is ignored and also absent on this machine.
"""

from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath

from tests.unit.repo_files import REPO_ROOT

_CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache"})


def _is_cache(name: str) -> bool:
    return name.endswith(".pyc") or any(part in _CACHE_DIRS for part in PurePosixPath(name).parts)


def ignored_test_inputs(root: Path, subtree: str = "tests") -> list[str]:
    """Files under ``subtree`` that exist here, that git ignores, and that are not a bytecode cache."""
    listing = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["git", "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", subtree],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=True,
    )
    names = listing.stdout.decode("utf-8", "surrogateescape").split("\0")
    return sorted(name for name in names if name and not _is_cache(name))


def test_no_file_under_tests_is_hidden_from_git() -> None:
    hidden = ignored_test_inputs(REPO_ROOT)
    assert hidden == [], (
        "git ignores these files under tests/, so no clone has them and a test reading them is red "
        "everywhere but here; un-ignore them in .gitignore:\n  " + "\n  ".join(hidden)
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 — fixed argv
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_it_finds_a_log_one_directory_past_the_exception_and_passes_the_cache(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text(
        "*.log\n__pycache__/\n*.pyc\n!tests/leg_evidence/*.log\n",
        encoding="utf-8",
    )
    for relative in (
        "tests/leg_evidence/install.log",  # un-ignored by the exception
        "tests/leg_evidence/pi/install.log",  # one directory deeper: ignored
        "tests/leg/__pycache__/test_leg.cpython-312.pyc",
        "tests/leg/test_leg.py",
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x\n", encoding="utf-8")

    assert ignored_test_inputs(tmp_path) == ["tests/leg_evidence/pi/install.log"]
