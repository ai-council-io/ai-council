"""Prepare a multi-repo project root (ADR-046, M2.1).

The project root ``<clones_dir>/<project_id>/`` is a container directory —
NOT a git repository. Each repository of the project materialises as a
subdirectory:

* forge repos (gitlab/github) → ``git clone``/fetch via
  :func:`orchestrator_service.activities.clone_repo._clone_or_pull` with the
  repository name as ``subdir``;
* local repos → a **symlink** ``<root>/<name> -> <projects_dir>/<local_path>``
  pointing at the live host tree (keeps hook-driven incremental reanalysis
  working; a clone would go stale between runs).

Idempotent: existing clones are fetch+checkout'ed, correct symlinks are kept,
re-pointed symlinks are replaced.

Root ownership invariant
------------------------

The root is COUNCIL-MANAGED — operator content never lives under
``clones_dir`` (a local repository's live tree stays in ``projects_dir`` and
is reached through the symlink). Its legitimate contents are therefore
exactly:

* one entry per current repository — a clone directory or a local symlink;
* the generated intro files (``INTRO_FILENAMES``, M4.2);
* a root-level ``.smellignore`` — the only other root file the system reads
  (``file_discovery.load_smellignore_set``, ADR-046).

Everything else is our own debris and is removed on every run
(:func:`_cleanup_stale_entries`). This is not housekeeping: the analysis walk
collects files sitting directly in the walk root, so a leftover would be
indexed as a file belonging to no repository. It is also what migrates the
pre-ADR-046 single-repo layout (a clone AT the root) to the container layout
with no operator step — see the module's tests.

Error model — errors-as-data, mirroring ``CloneOrPullResult``: the activity
never raises for domain failures. **Any repository failing fails the whole
result**: a partial root is forbidden because downstream purge/stale-prune
passes interpret the full root as the complete project (ADR-046 purge
invariant) and would cross-delete the missing repos' data.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_shared.file_discovery import SMELLIGNORE_FILE
from ai_council_shared.project_intro import (
    INTRO_FILENAMES,
    RepoIntro,
    generate_project_intro,
    write_intro_files,
)
from temporalio import activity

from orchestrator_service.activities.clone_repo import (
    _PROJECT_ID_RE,
    _REPO_NAME_RE,
    _clone_or_pull,
    _git_head_commit,
    _reclaim_path,
)
from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

_HEARTBEAT_INTERVAL_SECONDS = 5.0


@dataclass
class RepoToPrepare:
    """One repository of the project, as passed by the workflow (M2.2).

    ``git_username``/``git_token`` are per-repo forge credentials (minted by
    the workflow via ``GetPushCredential``); empty for public/local repos.
    """

    name: str
    provider: str
    canonical_url: str = ""
    branch: str = ""
    local_path: str = ""
    git_username: str = ""
    git_token: str = ""
    # Forge-internal repo id. Unused by this activity — carried so the
    # workflow (which receives ``repos`` on its input) can mint per-repo
    # credentials without a parallel identity list.
    provider_repo_id: str = ""
    # state-service ``repositories.id``. Unused by this activity — carried so
    # the workflow can persist per-repo self-heals (stale default_branch)
    # without a parallel identity list.
    repository_id: str = ""
    # Human-written "what is this repo" — rendered into the generated
    # project intro files (M4.2).
    description: str = ""


@dataclass
class PreparedRepo:
    """Outcome for one repository.

    ``head_sha`` is the CLONE head — what the batch watermark is stamped from (ADR-046 M3.2);
    a local repository has none. ``commit_*`` is the commit the analysis starts from, read for
    the record (ADR-203) off a clone and off a local working tree alike; empty when the
    directory is not a git work tree.
    """

    name: str
    path: str = ""
    head_sha: str = ""
    resolved_branch: str = ""
    error: str = ""
    commit_sha: str = ""
    commit_subject: str = ""
    commit_committed_at: str = ""


@dataclass
class PrepareProjectRootResult:
    """Outcome of one project-root preparation.

    ``error`` aggregates per-repo failures; non-empty means the root MUST NOT
    be analysed (partial root — see module docstring).
    """

    project_root: str
    repos: list[PreparedRepo] = field(default_factory=list)
    error: str = ""


@activity.defn
async def prepare_project_root(
    project_id: str, repos: list[RepoToPrepare], project_name: str = "",
) -> PrepareProjectRootResult:
    """Temporal activity wrapper — reads ``settings.clones_dir``/``projects_dir``."""
    return await _prepare_project_root(
        project_id=project_id,
        repos=repos,
        clones_dir=settings.clones_dir,
        projects_dir=settings.projects_dir,
        depth=settings.clone_depth,
        project_name=project_name,
    )


async def materialise_missing(project_id: str, repo: RepoToPrepare) -> PreparedRepo:
    """Put ONE repository into its empty slot under the project root, as step 0 of an analysis does.

    For a reader that needs the tree before any analysis ran — the branch pass (defect 973083ff:
    "Re-read branches" on a new project answered "no directory at /clones/…"). It is the same
    `_materialise_one` the analysis uses, so a local repository gets its link and a forge one its
    clone exactly as they would there. What it does not do: prune the root's other entries or write
    the intro files — that is preparing the whole root, and stays the analysis's step 0.
    """
    if not project_id or not _PROJECT_ID_RE.match(project_id):
        return PreparedRepo(name=repo.name, error=f"invalid project_id: {project_id!r}")
    root = settings.clones_dir / project_id
    root.mkdir(parents=True, exist_ok=True)
    return await _materialise_one(
        project_id=project_id, repo=repo, root=root, clones_dir=settings.clones_dir,
        projects_dir=settings.projects_dir, depth=settings.clone_depth,
    )


async def _prepare_project_root(
    *,
    project_id: str,
    repos: list[RepoToPrepare],
    clones_dir: Path,
    projects_dir: Path,
    depth: int = 50,
    project_name: str = "",
) -> PrepareProjectRootResult:
    """Pure helper — tests drive this directly with tmp dirs."""
    if not project_id or not _PROJECT_ID_RE.match(project_id):
        return PrepareProjectRootResult(
            project_root="", error=f"invalid project_id: {project_id!r}",
        )
    root = (clones_dir / project_id).resolve()
    try:
        root.relative_to(clones_dir.resolve())
    except ValueError:
        return PrepareProjectRootResult(
            project_root="",
            error=f"project_id resolves outside clones_dir: {root}",
        )
    root.mkdir(parents=True, exist_ok=True)

    heartbeat = _spawn_heartbeat(project_id)
    prepared: list[PreparedRepo] = []
    try:
        for repo in repos:
            prepared.append(await _prepare_one(
                project_id=project_id,
                repo=repo,
                root=root,
                clones_dir=clones_dir,
                projects_dir=projects_dir,
                depth=depth,
            ))
    finally:
        heartbeat.cancel()

    _cleanup_stale_entries(root, keep={r.name for r in repos})

    # M4.2: generated intro files at the root — outside every repository, so
    # never committed; vendor CLIs auto-read them from the cwd. Regenerated
    # every run (repo set / descriptions may have changed).
    write_intro_files(root, generate_project_intro(project_name, [
        RepoIntro(
            name=r.name,
            provider=r.provider or "local",
            description=r.description,
            default_branch=r.branch,
        )
        for r in repos
    ]))

    errors = [f"{r.name}: {r.error}" for r in prepared if r.error]
    return PrepareProjectRootResult(
        project_root=str(root),
        repos=prepared,
        error="; ".join(errors),
    )


async def _prepare_one(
    *,
    project_id: str,
    repo: RepoToPrepare,
    root: Path,
    clones_dir: Path,
    projects_dir: Path,
    depth: int,
) -> PreparedRepo:
    """Materialise one repository under the project root, and read the commit it stands on."""
    prepared = await _materialise_one(
        project_id=project_id, repo=repo, root=root, clones_dir=clones_dir,
        projects_dir=projects_dir, depth=depth,
    )
    if prepared.error:
        return prepared
    commit = await _git_head_commit(root / repo.name)
    prepared.commit_sha = commit.sha
    prepared.commit_subject = commit.subject
    prepared.commit_committed_at = commit.committed_at
    return prepared


async def _materialise_one(
    *,
    project_id: str,
    repo: RepoToPrepare,
    root: Path,
    clones_dir: Path,
    projects_dir: Path,
    depth: int,
) -> PreparedRepo:
    """Clone or link one repository into its slot under the project root."""
    if not repo.name or repo.name in (".", "..") or not _REPO_NAME_RE.match(repo.name):
        return PreparedRepo(
            name=repo.name, error=f"invalid repository name: {repo.name!r}",
        )
    if repo.provider == "local":
        return _ensure_local_symlink(
            root=root, name=repo.name, local_path=repo.local_path,
            projects_dir=projects_dir,
        )
    # Forge repo — clone/fetch into the subdirectory. If the slot is currently
    # a symlink (repo switched local → forge under the same name), replace it.
    slot = root / repo.name
    if slot.is_symlink():
        slot.unlink(missing_ok=True)
    outcome = await _clone_or_pull(
        project_id=project_id,
        canonical_url=repo.canonical_url,
        branch=repo.branch or "main",
        git_username=repo.git_username,
        git_token=repo.git_token,
        clones_dir=clones_dir,
        depth=depth,
        subdir=repo.name,
    )
    return PreparedRepo(
        name=repo.name,
        path=outcome.local_clone_path,
        head_sha=outcome.head_sha,
        resolved_branch=outcome.resolved_branch,
        error=outcome.error,
    )


def _ensure_local_symlink(
    *, root: Path, name: str, local_path: str, projects_dir: Path,
) -> PreparedRepo:
    """Create/repair ``<root>/<name> -> <local_path>`` (live host tree).

    The target must be an absolute path without ``..`` segments (defence
    against a hand-edited row escaping the mounts) and must exist — both are
    checked BEFORE the slot is touched, so a bad row never costs us the clone
    already sitting there. An existing symlink with a different target is
    re-pointed; a real directory or file occupying the slot is RECLAIMED —
    under the root ownership invariant it can only be the forge clone left
    behind when the repository switched provider to ``local``, never operator
    content (that lives in ``projects_dir``, which this function only ever
    points AT).

    Host↔container note (ADR-046 §3.2): the link target is the CONTAINER
    path (``/projects/...``); host-side consumers (claude-bridge) translate
    the prefix via their existing ``/projects → $AI_COUNCIL_PROJECTS_DIR``
    map when resolving.
    """
    if not local_path:
        return PreparedRepo(name=name, error="local repository has empty local_path")
    target = Path(local_path)
    if not target.is_absolute() or ".." in target.parts:
        return PreparedRepo(
            name=name,
            error=f"local_path must be an absolute path without '..': {local_path!r}",
        )
    # Validate the target BEFORE touching the slot: reclaiming first would let
    # a mistyped or temporarily-unmounted ``local_path`` cost us the clone
    # sitting there (destroyed for a run that fails anyway). The target may
    # also be absent from THIS container's mounts (the orchestrator sees
    # /projects but the row points elsewhere) — a dangling symlink would
    # poison the analysis walk, so liveness is a precondition, not an
    # afterthought.
    if not target.exists():
        return PreparedRepo(
            name=name,
            error=f"local repository target does not exist: {target}",
        )
    if projects_dir and projects_dir != Path("") and \
            not str(target).startswith(str(projects_dir)):
        logger.warning(
            "prepare_project_root: local repo %s target %s is outside the "
            "projects mount %s — parser sandbox may reject reads",
            name, target, projects_dir,
        )

    link = root / name
    if link.is_symlink():
        try:
            current = Path(link.readlink())
        except OSError:
            current = None
        if current == target:
            return PreparedRepo(name=name, path=str(link))
        link.unlink(missing_ok=True)
    elif link.exists():
        logger.warning(
            "prepare_project_root: %s is a real path, not a symlink — "
            "reclaiming the slot for local repo %s (stale forge clone)",
            link, name,
        )
        _reclaim_path(link)

    # ``_reclaim_path`` is best-effort, so the slot may still be occupied (a
    # busy mount point, an immutable file, a stale NFS handle). Errors-as-data:
    # this activity never raises for a domain failure — a bare ``symlink_to``
    # would throw FileExistsError straight out of the Temporal activity and
    # replace a readable error envelope with a traceback.
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        return PreparedRepo(
            name=name,
            error=f"cannot create local-repo symlink {link} -> {target}: {exc}",
        )
    return PreparedRepo(name=name, path=str(link))


#: Files that may legitimately sit at the project root (see module docstring):
#: the generated intro files, plus the root-level ``.smellignore`` that L8
#: reads. Everything else at the root is debris.
_ROOT_ALLOWED_FILES: frozenset[str] = frozenset({*INTRO_FILENAMES, SMELLIGNORE_FILE})


def _cleanup_stale_entries(root: Path, *, keep: set[str]) -> None:
    """Reduce the root to its invariant: current repositories + allowed files.

    Anything else — a dropped repo's clone or symlink, a loose file, the
    ``.git`` of a pre-ADR-046 root-level clone — is Council debris and goes.
    A stale clone left behind would be re-indexed by the analysis walk and
    purge would keep its data alive; a loose root file would be indexed as a
    file belonging to no repository.

    Best-effort: a failure to remove is logged, not fatal (the walk may still
    pick the leftover up — the next run retries).
    """
    try:
        entries = list(root.iterdir())
    except OSError:
        logger.exception("prepare_project_root: cannot list %s for cleanup", root)
        return
    allowed = keep | _ROOT_ALLOWED_FILES
    for entry in entries:
        if entry.name in allowed:
            continue
        logger.warning(
            "prepare_project_root: removing stale root entry %s "
            "(not a current repository, not an allowed root file)", entry,
        )
        _reclaim_path(entry)


def _spawn_heartbeat(project_id: str) -> asyncio.Task[None]:
    """Background Temporal heartbeats while clones run (see clone_repo)."""

    async def _loop() -> None:
        while True:
            with contextlib.suppress(Exception):
                activity.heartbeat(project_id)
            await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)

    return asyncio.create_task(_loop())
