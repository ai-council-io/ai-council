"""A bench copy's own working tree, and the commit Council's graph of the copy describes (owner decision 2026-10-29).

Between the tasks of a series the accepted result of a task reaches Council (plan
`knowledge/decision/b25eac15b5624adaaa0afabaaffae2d9`). A copy made without a tree of its own analyses its
source's tree — `local_path` travels with the repository — and that tree is frozen with the source. The copy
gets a tree of its own only when it is made: `CreateProject` writes `local_path`, and no RPC changes it after
(`UpdateRepository` carries a description and a default branch).

The tree is a clone of the source's tree at the source's head and on its branch, with no remote; the objects
are hard links, so the cost is the checkout. A source holding anything its commit does not — a changed,
untracked or ignored file — gives no tree: the copy's graph is the source's, and a tree that differs from the
commit would be a tree the graph was not made from.

Two files inside `.git`, where neither git nor the analysis looks:

* `kc-bench-copy` — a token, the same as in the project's `bench_copy.tree`. A tree is moved or removed only
  when the two agree; a directory under the name whose token is another's is refused, never touched.
* `kc-bench-analysed` — the commit the copy's graph describes: the source's head when the tree is made, and an
  accepted commit once its analysis COMPLETED (`accepted.advance`). The tree's own head can be ahead of it
  when an analysis failed; the gap is what the next analysis is asked for.

Every container that reads local repositories mounts one host directory at `/projects`
(`AI_COUNCIL_PROJECTS_DIR`, read-only); `ProjectsDir` is that directory seen from the host, where the tree is
written.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from ai_council_shared.subprocess_reap import reaped

CONTAINER_ROOT = PurePosixPath("/projects")
MARK_FILE = "kc-bench-copy"
ANALYSED_FILE = "kc-bench-analysed"
#: The longest git here is the first checkout of keycloak (~10 k files) on a loaded host; a bundle of one task
#: fetches in seconds. A bound against a hung git, not a measure of either.
GIT_TIMEOUT_S = 1_800.0
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class TreeRefusedError(Exception):
    """The tree is not in the state the step needs; the step that refused changed nothing."""


@dataclass(frozen=True)
class ProjectsDir:
    """The host directory the containers mount at `/projects`."""

    host: Path

    def tree_of(self, local_path: str) -> Path:
        """Where a repository's `local_path` lies on the host."""
        path = PurePosixPath(local_path)
        if not path.is_relative_to(CONTAINER_ROOT) or path == CONTAINER_ROOT or ".." in path.parts:
            msg = f"{local_path} is not a tree under {CONTAINER_ROOT}; only such a tree has a copy beside it"
            raise TreeRefusedError(msg)
        return self.host.joinpath(*path.relative_to(CONTAINER_ROOT).parts)


@dataclass(frozen=True)
class TreeRequest:
    """`copy --tree NAME`: give the copy a tree of its own, `NAME` in the projects directory."""

    projects: ProjectsDir
    name: str


@dataclass(frozen=True)
class OwnTree:
    """A copy's tree as its project's mark names it."""

    name: str
    token: str
    path: Path

    @property
    def local_path(self) -> str:
        return str(CONTAINER_ROOT / self.name)

    def mark(self) -> dict[str, str]:
        return {"name": self.name, "token": self.token}


async def git(tree: Path, *args: str) -> tuple[int, str, str]:
    """`git -C tree ARGS`: its exit status, stdout and stderr."""
    proc = await asyncio.create_subprocess_exec(
        "git", "-C", str(tree), *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    async with reaped(proc):
        out, err = await asyncio.wait_for(proc.communicate(), timeout=GIT_TIMEOUT_S)
    return int(proc.returncode or 0), out.decode(), err.decode().strip()


async def git_out(tree: Path, *args: str) -> str:
    code, out, err = await git(tree, *args)
    if code:
        msg = f"git {' '.join(args)} in {tree} failed ({code}): {err}"
        raise TreeRefusedError(msg)
    return out


async def clean_head(tree: Path) -> tuple[str, str]:
    """The tree's head commit and branch; refused when the tree holds anything its commit does not, or stands
    on no branch."""
    listed = (await git_out(tree, "status", "--porcelain", "--ignored", "--untracked-files=all")).splitlines()
    if listed:
        msg = f"{tree} holds {len(listed)} path(s) its commit does not, first {listed[:5]}"
        raise TreeRefusedError(msg)
    head = (await git_out(tree, "rev-parse", "--verify", "HEAD^{commit}")).strip()
    code, branch, _ = await git(tree, "symbolic-ref", "--quiet", "--short", "HEAD")
    if code:
        msg = f"{tree} stands on no branch (HEAD is {head}); the analysed branch is what an accepted result moves"
        raise TreeRefusedError(msg)
    return head, branch.strip()


async def make_tree(projects: ProjectsDir, source_local_path: str, name: str) -> OwnTree:
    """A clone of the source's tree named `name` in the projects directory, at the source's head, marked."""
    if not _NAME.fullmatch(name):
        msg = f"{name!r} is not a directory name; a copy's tree sits directly in {projects.host}"
        raise TreeRefusedError(msg)
    origin, target = projects.tree_of(source_local_path), projects.host / name
    if target.exists() or target.is_symlink():
        msg = f"{target} already exists; a copy's tree is made new, never over something else"
        raise TreeRefusedError(msg)
    head, branch = await clean_head(origin)
    await git_out(projects.host, "clone", "--quiet", "--no-checkout", "--origin", "source", str(origin), str(target))
    tree = OwnTree(name, uuid.uuid4().hex, target)
    try:
        await git_out(target, "checkout", "--quiet", "-B", branch, head)
        await git_out(target, "remote", "remove", "source")
        (target / ".git" / MARK_FILE).write_text(tree.token + "\n", encoding="utf-8")
        record_analysed(tree, head)
        if await clean_head(target) != (head, branch):
            msg = f"{target} did not come out at {head} on {branch}"
            raise TreeRefusedError(msg)
    except BaseException:
        remove_tree(tree)
        raise
    return tree


def held_tree(projects: ProjectsDir | None, mark: Mapping[str, Any]) -> OwnTree | None:  # noqa: ANN401
    """The tree a copy's mark names, None for a copy made without one. When a directory stands under the
    name, its token must be the mark's: one that is not is another's, and is refused."""
    section = mark.get("tree")
    if not section:
        return None
    if projects is None:
        msg = "the copy has a tree of its own; name the projects directory (--projects-dir) to reach it"
        raise TreeRefusedError(msg)
    name, token = str(section.get("name", "")), str(section.get("token", ""))
    if not _NAME.fullmatch(name) or not token:
        msg = f"the copy's tree mark {dict(section)!r} names no tree"
        raise TreeRefusedError(msg)
    tree = OwnTree(name, token, projects.host / name)
    if tree.path.exists() or tree.path.is_symlink():
        marked = tree.path / ".git" / MARK_FILE
        found = marked.read_text(encoding="utf-8").strip() if marked.is_file() else ""
        if found != token:
            msg = (f"{tree.path} is not this copy's tree: its own mark is {found or 'missing'}, "
                   f"the copy's names {token}; nothing was changed")
            raise TreeRefusedError(msg)
    return tree


def remove_tree(tree: OwnTree) -> None:
    shutil.rmtree(tree.path, ignore_errors=True)


def analysed(tree: OwnTree) -> str:
    """The commit the copy's graph describes."""
    try:
        return (tree.path / ".git" / ANALYSED_FILE).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        msg = f"{tree.path} does not say which commit Council analysed ({ANALYSED_FILE} is missing)"
        raise TreeRefusedError(msg) from None


def record_analysed(tree: OwnTree, commit: str) -> None:
    (tree.path / ".git" / ANALYSED_FILE).write_text(commit + "\n", encoding="utf-8")


async def take_bundle(tree: Path, bundle: Path, commit: str) -> str:
    """Fetch every ref a bundle lists into the tree at `tree`, under `refs/kc-bench/bundle/`, and name `commit` in
    full.

    The refs are read off the bundle, not matched by a pattern: a bundle made from `BASE..HEAD` lists `HEAD`,
    which `refs/*` does not reach."""
    await git_out(tree, "bundle", "verify", "--quiet", str(bundle))
    listed = (await git_out(tree, "bundle", "list-heads", str(bundle))).split()[1::2]
    if not listed:
        msg = f"{bundle} lists no ref to fetch"
        raise TreeRefusedError(msg)
    specs = [f"+{ref}:refs/kc-bench/bundle/{ref.removeprefix('refs/')}" for ref in listed]
    await git_out(tree, "fetch", "--quiet", "--no-tags", str(bundle), *specs)
    code, sha, _ = await git(tree, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    if code:
        msg = f"{commit} is a commit neither in {bundle} nor in {tree}"
        raise TreeRefusedError(msg)
    return sha.strip()


async def descends(tree: OwnTree, older: str, newer: str) -> bool:
    code, _, err = await git(tree.path, "merge-base", "--is-ancestor", older, newer)
    if code not in (0, 1):
        msg = f"git merge-base --is-ancestor {older} {newer} in {tree.path} failed ({code}): {err}"
        raise TreeRefusedError(msg)
    return code == 0


async def move_to(tree: OwnTree, commit: str) -> None:
    """Fast-forward the tree's branch to `commit`. Refused for a commit that does not descend from the tree's
    head, and for a tree holding anything its head does not."""
    head, branch = await clean_head(tree.path)
    if head == commit:
        return
    if not await descends(tree, head, commit):
        msg = f"{commit} does not descend from {head}, the head of {tree.path} ({branch}); nothing was moved"
        raise TreeRefusedError(msg)
    await git_out(tree.path, "merge", "--ff-only", "--quiet", commit)
    if (await clean_head(tree.path))[0] != commit:
        msg = f"{tree.path} did not come out at {commit}"
        raise TreeRefusedError(msg)


async def changed_paths(tree: OwnTree, older: str, newer: str) -> list[str]:
    """Every path that differs between the two commits, a deleted or renamed-away one too."""
    out = await git_out(tree.path, "diff", "--name-only", "--no-renames", "-z", older, newer)
    return sorted(p for p in out.split("\0") if p)
