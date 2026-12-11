"""The smoke's analysed project for an agent leg that needs one, and a git copy of its tree to run in.

``analysed(prefix, subject)`` reads the project the smoke hands the leg — ``<prefix>_PROJECT_ID`` and
``<prefix>_TREE``, the host side of the fixture ``run-tests.sh`` places — and answers ``("", "")``
when either is missing or the tree lacks ``subject``: such a leg then reports its tree-bound markers
as not verified. ``git_copy(tree, into, subject, leg)`` copies that tree into a git repository of
one commit and leaves a file of its own beside ``subject``, untracked, as a run that creates a file
does — so the end of a turn in it leaves work ``completion-check`` must count: an untracked file is
what ``git diff HEAD`` never names, and a leg whose end of turn must be held therefore holds on that
rule itself (HK-7.46). ``prepared`` is the two in a row, with the project's name, for a leg that
runs its agent in the copy.

What it does not do: touch the analysed fixture. It stays a bare directory on purpose
(``run-tests.sh``); the copy is the leg's own and goes with the leg's work directory.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

#: The file a leg's run leaves in the copy, untracked — what `completion-check` must count as work.
CREATED = "smoke-leg-{leg}-created.md"


def analysed(prefix: str, subject: str) -> tuple[str, str]:
    """The project's id and its tree on this host, or two "" when the smoke gave none."""
    project_id, tree = os.environ.get(f"{prefix}_PROJECT_ID", ""), os.environ.get(f"{prefix}_TREE", "")
    if not project_id or not tree or not (Path(tree) / subject).is_file():
        return "", ""
    return project_id, tree


def prepared(prefix: str, subject: str, leg: str, into: Path, name_of: Callable[[str], str]) -> tuple[str, str]:
    """A git copy of the smoke's analysed project with a file the run created left in it, and the
    project's name as ``name_of`` reads it off the origin; two "" when the smoke gave none."""
    project_id, tree = analysed(prefix, subject)
    if not project_id:
        return "", ""
    return git_copy(tree, into, subject, leg), name_of(project_id)


def git_copy(tree: str, into: Path, subject: str, leg: str) -> str:
    """``tree`` copied into ``into`` as one commit, with a file of the run left untracked beside
    ``subject``: the copy's path."""
    shutil.copytree(tree, into)
    git = ["git", "-c", "user.name=smoke", "-c", "user.email=smoke@localhost", "-C", str(into)]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "the analysed fixture"]):
        subprocess.run([*git, *args], check=True, capture_output=True, timeout=60)  # noqa: S603
    beside = (into / subject).parent
    beside.mkdir(parents=True, exist_ok=True)
    (beside / CREATED.format(leg=leg)).write_text(
        f"# smoke leg {leg}\n\nThe run created this file and never added it; the completion "
        "checkpoint must count it as work all the same.\n",
        encoding="utf-8",
    )
    return str(into)
