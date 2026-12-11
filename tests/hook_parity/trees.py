"""The hook trees a comparison runs: the bash hooks as a commit holds them, as the working tree holds
them now, and the hook program placed where an install puts it.

A tree here is what ``scripts/hooks`` is in the repository — ``<root>/ai-council-conventions``,
``<root>/ai-council-telemetry`` — with the table of registrations that says which events each hook
takes: ``<root>/../../council-hooks/hook-registrations.json``, or, in a commit from before that file,
``HOOK_DEFS`` in the installer beside the hooks (``<root>/../install-hooks.sh``).

Why a commit: HK-2 step 4 and HK-3 move a hook into the program and delete its bash version in the
same change (HK invariant 1), so the bash version the program is compared with is the one a commit
holds. ``git archive`` reads the commit, never the working tree, so a run on the same commit is the
same run whatever the tree holds.
"""
from __future__ import annotations

import io
import shutil
import subprocess
import tarfile
from pathlib import Path

from tests.hook_table import Registration
from tests.hook_table import registrations as _registrations

REPO = Path(__file__).resolve().parents[2]
_PARTS = ("scripts/hooks", "scripts/install-hooks.sh")
#: The table of registrations, in a commit that has it (``tests/hook_table.py``).
_TABLE = "council-hooks/hook-registrations.json"


def tree_at(commit: str, dest: Path, repo: Path = REPO) -> Path:
    """The hooks and their installer as ``commit`` holds them, under ``dest``; returns the hooks root.

    A commit the history does not hold is refused by name: a tree whose history starts after the
    port — a published repository, a copy — has no bash version to compare with at all."""
    if not _holds(repo, commit):
        raise LookupError(
            f"commit {commit} is not in this repository's history: the bash version it holds exists "
            "only in the history the hook was ported in, so this comparison cannot run here"
        )
    archived = _archive(repo, commit, (*_PARTS, _TABLE))
    if archived.returncode != 0:
        archived = _archive(repo, commit, _PARTS)
    if archived.returncode != 0:
        raise LookupError(f"git archive {commit}: {archived.stderr.decode(errors='replace').strip()}")
    with tarfile.open(fileobj=io.BytesIO(archived.stdout)) as tar:
        tar.extractall(dest, filter="data")
    return dest / "scripts" / "hooks"


def _holds(repo: Path, commit: str) -> bool:
    return subprocess.run(  # noqa: S603 — git reading this repository
        ["git", "-C", str(repo), "cat-file", "-e", f"{commit}^{{commit}}"],  # noqa: S607
        capture_output=True, check=False,
    ).returncode == 0


def _archive(repo: Path, commit: str, parts: tuple[str, ...]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(  # noqa: S603 — git reading this repository
        ["git", "-C", str(repo), "archive", "--format=tar", commit, *parts],  # noqa: S607
        capture_output=True, check=False,
    )


def tree_copy(dest: Path, repo: Path = REPO) -> Path:
    """The working tree's hooks and installer as they are NOW, copied: a comparison then does not run
    files another session may be rewriting under it."""
    shutil.copytree(repo / "scripts" / "hooks", dest / "scripts" / "hooks",
                    ignore=shutil.ignore_patterns("__pycache__"), symlinks=True)
    shutil.copy2(repo / "scripts" / "install-hooks.sh", dest / "scripts" / "install-hooks.sh")
    (dest / "council-hooks").mkdir(exist_ok=True)
    shutil.copy2(repo / _TABLE, dest / _TABLE)
    return dest / "scripts" / "hooks"


def with_program(hooks_root: Path, binary: Path) -> Path:
    """``hooks_root`` with ``binary`` placed as an install places it, ``ai-council-bin/council-hooks``,
    beside the ``config.json`` of ``ai-council-conventions`` that the program reads."""
    placed = hooks_root / "ai-council-bin" / "council-hooks"
    placed.parent.mkdir(exist_ok=True)
    shutil.copy2(binary, placed)
    return hooks_root


def registrations(hooks_root: Path) -> tuple[Registration, ...]:
    """The tree's own table — a commit's table for a commit's hooks."""
    return _registrations(hooks_root)
