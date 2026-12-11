"""A reference commit the repository's history does not hold is refused by name (OC-6.12).

The bash version a spec's ``reference`` points at exists only in a commit: the port into the
program deleted it. A tree whose history starts later — a published repository, a copy — has no
such commit, and the comparison cannot run there at all. The refusal says so in words instead of
passing git's ``not a valid object name`` along as if the commit were mistyped.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.hook_parity import specs, trees


def _repository_of_one_commit(root: Path) -> Path:
    root.mkdir()
    (root / "README").write_text("one commit\n", encoding="utf-8")
    identity = ("-c", "user.name=test", "-c", "user.email=test@example.com")
    for argv in (("init", "-q"), ("add", "-A"), (*identity, "commit", "-q", "--no-verify", "-m", "one")):
        subprocess.run(["git", *argv], cwd=root, check=True, capture_output=True)  # noqa: S603,S607
    return root


def test_a_spec_s_reference_outside_the_history_is_refused_with_the_reason(tmp_path: Path) -> None:
    repo = _repository_of_one_commit(tmp_path / "repo")
    reference = specs.SPECS["update-notice"].reference

    with pytest.raises(LookupError) as refused:
        trees.tree_at(reference, tmp_path / "reference", repo=repo)

    said = str(refused.value)
    assert reference in said
    assert "not in this repository's history" in said, said
    assert "bash version" in said, "the refusal must say what is missing, not only that git failed"


def test_a_commit_the_history_holds_is_read(tmp_path: Path) -> None:
    """The control: the same call on a commit the repository has goes past the history check."""
    repo = _repository_of_one_commit(tmp_path / "repo")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True,  # noqa: S603,S607
                          text=True).stdout.strip()

    with pytest.raises(LookupError) as refused:
        trees.tree_at(head, tmp_path / "reference", repo=repo)

    assert "not in this repository's history" not in str(refused.value), (
        "the commit is there; what is missing is the hooks in it, and the refusal must say that instead"
    )
