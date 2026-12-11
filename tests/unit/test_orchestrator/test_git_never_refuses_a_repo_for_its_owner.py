"""Every git call the clone path makes carries `safe.directory`, at the builder.

## What it used to do instead

Carry it at five sites of eight. A repository on the host belongs to uid 1000 while this
container runs as root, and git then refuses with `fatal: detected dubious ownership` — an
error about OWNERSHIP phrased like an error about the repository.

## Why this one is worse than an ordinary missing flag

It stands IN FRONT of every later failure. Measured on the local-provider road: the clone
directory is a symlink into a read-only mount, so a fetch there cannot write `FETCH_HEAD`
either — but while the ownership refusal is in place, the log shows only IT. A fix verified
right after removing it goes green once, for the wrong reason, and the second barrier is
found later by somebody else.

That is why the flags belong to the ARGV BUILDER rather than to each caller: a call added
next month inherits them without its author knowing they exist.
"""

from __future__ import annotations

import ast
from pathlib import Path

_SOURCE = (
    Path(__file__).resolve().parents[3]
    / "services/orchestrator/src/orchestrator_service/activities/clone_repo.py"
)


def _git_argv_lists() -> list[tuple[int, list[str]]]:
    """Every literal list in the module whose first element is ``"git"``.

    Derived from the AST rather than grepped: a list broken across lines, or one whose flags
    are spliced in with `*`, reads differently to a regex and identically to python.
    """
    tree = ast.parse(_SOURCE.read_text())
    out: list[tuple[int, list[str]]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.List) or not node.elts:
            continue
        first = node.elts[0]
        if isinstance(first, ast.Constant) and first.value == "git":
            out.append((node.lineno, [ast.dump(e) for e in node.elts]))
    return out


class TestEveryGitCallInTheClonePath:
    def test_the_population_is_not_empty(self) -> None:
        """A walk that finds nothing reports a clean module for ever."""
        found = _git_argv_lists()

        assert len(found) >= 3, f"only {len(found)} git argv lists found — the walk is broken"

    def test_each_one_splices_in_the_safe_directory_flags(self) -> None:
        offenders = [
            line for line, elts in _git_argv_lists()
            if not any("SAFE_DIRECTORY_FLAGS" in e for e in elts)
        ]

        assert not offenders, (
            "git argv built without SAFE_DIRECTORY_FLAGS at "
            f"clone_repo.py:{offenders} — a repository owned by another uid is refused with "
            "`fatal: detected dubious ownership`, and that refusal hides whatever else is "
            "wrong with the path"
        )

    def test_the_credentialed_builder_carries_them_first(self) -> None:
        """`_git_argv` is the one place every REMOTE operation passes through, so the flags
        belong there rather than at each of its callers."""
        source = _SOURCE.read_text()
        builder = source.split("def _git_argv(", 1)[1].split("\ndef ", 1)[0]

        assert 'argv: list[str] = ["git", *SAFE_DIRECTORY_FLAGS]' in builder
