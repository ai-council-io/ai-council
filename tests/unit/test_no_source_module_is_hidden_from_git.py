"""No Python module under a source root (``**/src/**``) is a file git ignores.

A module git ignores exists only on the machine that wrote it: every clone, every copy of the tree
built from what git would commit, and every release image built from such a copy lacks it, while
the tests here stay green because the file is on disk. A rule written for one kind of file catches
another that happens to share its name — ``backups/``, meant for the knowledge-base exports at the
repository's root, hid a service's ``backups`` package.

What this does NOT see: a source file outside a ``src`` directory, a non-Python source, and a file
that is ignored and also absent on this machine. Directories whose name starts with a dot
(``.venv``, ``.benchmarks``) and ``node_modules`` are outside it: they hold installed or generated
code, never this repository's sources.
"""

from __future__ import annotations

import subprocess
from pathlib import Path, PurePosixPath

from tests.unit.repo_files import REPO_ROOT


def _outside_the_sources(name: str) -> bool:
    parts = PurePosixPath(name).parts
    return (
        any(part.startswith(".") or part == "node_modules" for part in parts)
        or "__pycache__" in parts
        or name.endswith(".pyc")
    )


def ignored_source_modules(root: Path) -> list[str]:
    """Python modules under a ``src`` directory that exist here and that git ignores."""
    listing = subprocess.run(  # noqa: S603 — fixed argv, no shell
        [  # noqa: S607
            "git", "ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--",
            ":(glob)**/src/**/*.py",
        ],
        cwd=root,
        capture_output=True,
        check=True,
    )
    names = listing.stdout.decode("utf-8", "surrogateescape").split("\0")
    return sorted(name for name in names if name and not _outside_the_sources(name))


def test_no_source_module_is_hidden_from_git() -> None:
    hidden = ignored_source_modules(REPO_ROOT)
    assert hidden == [], (
        "git ignores these source modules, so no clone and no image built from one has them; "
        "narrow the .gitignore rule that matches them (git check-ignore -v <path> names it):\n  "
        + "\n  ".join(hidden)
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 — fixed argv
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],  # noqa: S607
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_it_finds_a_package_a_data_rule_hides_and_passes_what_is_not_source(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q")
    (tmp_path / ".gitignore").write_text("backups/\n__pycache__/\n.venv/\n", encoding="utf-8")
    for relative in (
        "svc/src/pkg/backups/extension.py",  # a source package the data rule hides
        "svc/src/pkg/kept.py",  # not ignored
        "svc/src/pkg/__pycache__/kept.cpython-312.pyc",
        ".venv/lib/site/src/vendored.py",  # installed code
        "backups/knowledge/export.py",  # ignored, but not under a src directory
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n", encoding="utf-8")

    assert ignored_source_modules(tmp_path) == ["svc/src/pkg/backups/extension.py"]
