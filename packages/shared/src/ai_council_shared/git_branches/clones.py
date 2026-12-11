"""Where a project's clone lives under the clones directory, and whether it can be read."""

from __future__ import annotations

import re
from pathlib import Path

#: Where the clone root is mounted in every service that reads it (T2.5.b, ADR-024). Lives here
#: rather than being re-typed per service config so that the layout and its root have one
#: definition; a deployment still overrides the value through ``AI_COUNCIL_CLONES_DIR``.
DEFAULT_CLONES_DIR = Path("/clones")


#: Defence-in-depth on values that come from our own database. Mirrors the write side —
#: ``clone_repo._PROJECT_ID_RE`` and ``clone_repo._REPO_NAME_RE`` — so a hand-edited row cannot
#: walk out of ``clones_dir``.
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def repo_tree(
    clones_dir: Path, project_id: str, repo_name: str,
) -> tuple[Path, str]:
    """Where one repository's analysed tree lives, and why it cannot be read if it cannot.

    ``<clones_dir>/<project_id>/<repo_name>`` — ONE rule for every provider, because a
    ``provider='local'`` repository's live tree stays in ``projects_dir`` and is reached from
    that root through a symlink (ADR-046, ``prepare_project_root._ensure_local_symlink``). So
    following the layout is sufficient, and ``<projects_dir>/<name>`` is never the answer: it is
    not what the clone activity writes, not what analysis reads, and on a real stand it was a
    different tree that merely shared the project's name.

    An empty ``repo_name`` is the pre-ADR-046 single-repo layout, where the clone sits AT the
    project root. Both shapes are live — the root self-migrates on the next analysis run — and
    ``sync_branches`` reads them exactly this way.

    Returns ``(path, reason)`` with ``reason == ""`` on success. The path is returned even when
    the reason is set, so the caller can name it. The reason exists because "nothing was ever
    cloned here", "this is not a repository" and "the name is unusable" send whoever reads the
    failure to three different places, and a single "unavailable" would hide which.
    """
    if not _PROJECT_ID_RE.match(project_id):
        return clones_dir, f"unusable project id: {project_id!r}"
    root = clones_dir / project_id
    if repo_name:
        if repo_name in {".", ".."} or not _REPO_NAME_RE.match(repo_name):
            return root, f"unusable repository name: {repo_name!r}"
        tree = root / repo_name
    else:
        tree = root
    return tree, tree_unreadable_reason(tree)


def tree_unreadable_reason(tree: Path) -> str:
    """Why git cannot be run in ``tree``, or ``""`` when it can.

    Answered from the filesystem rather than from git's exit code, because git's codes cannot
    carry this: ``cat-file -e`` exits 128 both for "this is not a repository" and for "that
    commit is not in this repository's history" — the second being a legitimate verdict. Asking
    the filesystem first is what keeps those two apart.

    ``.git`` may be a directory or a FILE (a worktree's ``gitdir:`` pointer), so existence is
    the test, not directory-ness. A bare repository is deliberately not recognised: Council
    clones are never bare, and the write side (``clone_or_pull``) plus ``sync_branches`` make
    the same assumption.
    """
    if not tree.is_dir():
        return f"no directory at {tree}"
    if not (tree / ".git").exists():
        return f"not a git repository: {tree}"
    return ""
