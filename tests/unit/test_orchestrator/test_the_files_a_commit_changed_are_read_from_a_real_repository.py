"""Which files changed between the commit a verdict was checked on and the one its line stands on (KR-14).

A verdict the line outran names its code unknown; the sweep completes it from every file that did not
change between the two commits, so the orchestrator — it holds the clones — asks git once per pair of
commits: ``git diff --name-only --no-renames``. These tests run a real git in a temporary repository,
so an answer read from the working tree, a rename reported as one path, or a commit the clone does
not hold taken for «nothing changed» answers differently.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from orchestrator_service.activities.claim_carry import changed_paths

pytestmark = [pytest.mark.asyncio, pytest.mark.requirement("R-KR-13")]


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(tree), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path: Path) -> tuple[Path, str]:
    """A repository with three files at ``first``."""
    tree = tmp_path / "ai-council"
    tree.mkdir()
    _git(tree, "init", "-q", "-b", "main")
    _git(tree, "config", "user.email", "t@example.com")
    _git(tree, "config", "user.name", "t")
    for name in ("m.py", "n.py", "conf/nginx.conf"):
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(f"# {name}\n")
    _git(tree, "add", ".")
    _git(tree, "commit", "-q", "-m", "first")
    return tree, _git(tree, "rev-parse", "HEAD")


async def test_one_file_of_three_changed_is_the_one_named(repository: tuple[Path, str]) -> None:
    tree, first = repository
    (tree / "n.py").write_text("# n.py, changed\n")
    _git(tree, "commit", "-qam", "second")
    (tree / "m.py").write_text("the working tree is not a commit\n")

    paths, why = await changed_paths(tree, first, _git(tree, "rev-parse", "HEAD"))

    assert (paths, why) == (("n.py",), "")


async def test_a_rename_names_both_paths(repository: tuple[Path, str]) -> None:
    """A symbol in a moved file is read where the line holds it now; neither path is unchanged."""
    tree, first = repository
    _git(tree, "mv", "m.py", "k.py")
    _git(tree, "commit", "-qm", "moved")

    paths, _ = await changed_paths(tree, first, _git(tree, "rev-parse", "HEAD"))

    assert paths == ("k.py", "m.py")


async def test_the_same_commit_changed_nothing(repository: tuple[Path, str]) -> None:
    tree, first = repository

    assert await changed_paths(tree, first, first) == ((), "")


async def test_a_commit_the_clone_does_not_hold_is_unreadable_and_says_why(repository: tuple[Path, str]) -> None:
    """Never «nothing changed»: that would measure every symbol on a commit nobody compared."""
    tree, first = repository

    paths, why = await changed_paths(tree, "0" * 40, first)

    assert paths == ()
    assert why.startswith("git diff ") and "0000000" in why
