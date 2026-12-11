"""``CreateProject``, ``GetProject``, ``ListProjects``, ``DeleteProject``."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import grpclib
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.state.v1 import (
    CreateProjectRequest,
    CreateProjectResponse,
    DeleteProjectRequest,
    DeleteProjectResponse,
    GetProjectRequest,
    GetProjectResponse,
    ListProjectsRequest,
    ListProjectsResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from ai_council_shared.tenant_scope import company_filter

from state_service.extension import StateExtension
from state_service.project_wire import _project_to_proto

if TYPE_CHECKING:
    from state_service.repository import StateRepository


def _read_local_head_branch_sync(repo_path: str | None) -> str:
    """Read the live HEAD branch from ``<repo_path>/.git/HEAD``.

    Cheap (single small file read, no subprocess) and deterministic.
    Returns the empty string for any «I don't know» case (no path,
    detached HEAD, missing/unreadable file, worktree pointer that
    doesn't resolve) so the gRPC field can stay an unconditional
    string and callers treat empty as null.

    The previous home was the api-gateway, where the read happened
    inline on the request thread and tripped ``no-smart-api-gateway``.
    Living in state-service is the right side of the trust + I/O
    boundary: state-service already mounts ``/projects`` to read
    ``local_clone_path`` for the orchestrator clone path, so the
    gateway can stay a thin proxy.

    Worktrees have a ``.git`` text file ``gitdir: <real-gitdir>``;
    one level of indirection is followed so worktree-based local
    projects still get the right default for the New Task dialog.
    """
    if not repo_path:
        return ""
    git_dir = Path(repo_path) / ".git"
    try:
        if git_dir.is_file():
            line = git_dir.read_text(encoding="utf-8", errors="replace").strip()
            if line.startswith("gitdir:"):
                git_dir = Path(line.removeprefix("gitdir:").strip())
        head = (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return ""
    if head.startswith("ref: refs/heads/"):
        return head.removeprefix("ref: refs/heads/") or ""
    return ""


async def _read_local_head_branch(repo_path: str | None) -> str:
    """Async wrapper around :func:`_read_local_head_branch_sync`.

    Offloads the blocking filesystem call to a worker thread so the
    gRPC server's event loop stays responsive even when listing many
    projects (``asyncio.gather`` over a project page in
    ``list_projects``).
    """
    if not repo_path:
        return ""
    return await asyncio.to_thread(_read_local_head_branch_sync, repo_path)


async def _fill_repo_current_branches(proto: ProtoProject) -> None:
    """Populate ``current_branch`` on local repos of an already-built proto.

    Local repos have a live working tree reachable via ``local_path``
    (projects mount); forge repos have no tree mounted to Council, so their
    ``current_branch`` stays empty (mirrors the project-level semantics).
    """
    local = [
        r for r in proto.repositories if r.provider == "local" and r.local_path
    ]
    if not local:
        return
    branches = await asyncio.gather(*[
        _read_local_head_branch(r.local_path) for r in local
    ])
    for repo, branch in zip(local, branches, strict=True):
        repo.current_branch = branch


# Postgres spells a unique violation as
# ``DETAIL:  Key (canonical_url)=(https://…) already exists.`` and SQLAlchemy
# carries the DETAIL line into ``str(exc)``. Recovering the URL lets the error
# name the repository that actually collided instead of the whole request —
# the difference between an actionable message and a shrug when a multi-repo
# create is rejected.
_DUPLICATE_CANONICAL_URL_RE = re.compile(
    r"Key \(canonical_url\)=\((?P<url>.*?)\) already exists",
)


def _duplicate_canonical_url(exc: Exception) -> str:
    """Extract the colliding ``canonical_url`` from a unique-violation error."""
    match = _DUPLICATE_CANONICAL_URL_RE.search(str(exc))
    return match.group("url") if match else ""


class ProjectRpcs:
    """``CreateProject``, ``GetProject``, ``ListProjects``, ``DeleteProject``."""

    _repo: StateRepository
    _extension: StateExtension

    async def create_project(
        self, create_project_request: CreateProjectRequest
    ) -> CreateProjectResponse:
        req = create_project_request
        # ADR-041: every project MUST have an owner (the creating user). The
        # owner drives the project-owner authorization bypass; an ownerless
        # project is unreachable via that bypass. This is the single project
        # insertion chokepoint, so requiring it here makes a NULL owner_id
        # impossible going forward (the api-gateway also fails closed when the
        # caller has no authenticated user_id).
        if not req.owner_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "owner_id is required",
            )
        # Forge-origin callers populate canonical_url/provider explicitly;
        # legacy local-flow callers omit them and the repository layer
        # synthesises ``local://<id>`` + ``provider='local'``.
        kwargs: dict[str, Any] = {
            "name": req.name,
            "repository_url": req.path,
            "languages": list(req.languages) if req.languages else [],
        }
        if req.canonical_url:
            kwargs["canonical_url"] = req.canonical_url
        if req.provider:
            kwargs["provider"] = req.provider
        if req.provider_project_id:
            kwargs["provider_project_id"] = req.provider_project_id
        if req.default_branch:
            kwargs["default_branch"] = req.default_branch
        if req.owner_id:
            kwargs["owner_id"] = req.owner_id
        # ADR-041: stamp the owning company (tenant) so the project is isolated.
        # Empty leaves the column NULL (admin-only visibility) — a non-empty
        # value is supplied by api-gateway from the caller's active company.
        if req.company_id:
            kwargs["company_id"] = req.company_id
        if req.description:
            kwargs["description"] = req.description
        # ADR-046: explicit repository specs win over the legacy scalar
        # fields (which the repository layer otherwise derives one repo
        # from). Neither present → a code-less project (0 repositories).
        if req.repos:
            kwargs["repos"] = [
                {
                    "name": spec.name,
                    "description": spec.description,
                    "provider": spec.provider,
                    "canonical_url": spec.canonical_url,
                    "provider_repo_id": spec.provider_repo_id,
                    "default_branch": spec.default_branch,
                    "local_path": spec.local_path,
                }
                for spec in req.repos
            ]
        await self._extension.admit_project(req.company_id, projects=lambda: self._repo.count_projects(req.company_id))
        try:
            project = await self._repo.create_project(**kwargs)
        except Exception as exc:
            msg = str(exc)
            if "uq_repositories_canonical_url" in msg:
                # The repository layer rolls the project back with it, so the
                # caller is free to retry with a different repository — there
                # is no half-created project left to clean up first.
                raise await self._repository_conflict(
                    exc,
                    viewer_company_id=req.company_id,
                    fallback_url=req.canonical_url,
                ) from exc
            raise
        return CreateProjectResponse(project=_project_to_proto(project))

    async def _repository_conflict(
        self,
        exc: Exception,
        *,
        viewer_company_id: str,
        fallback_url: str = "",
    ) -> grpclib.GRPCError:
        """Build the ALREADY_EXISTS a duplicate ``canonical_url`` deserves.

        ``repositories.canonical_url`` is unique across the WHOLE install
        (ADR-046: a repository belongs to exactly one project), which means
        the project blocking the caller is often one they cannot see — a
        different company's. "already exists" alone sends them hunting; this
        names the URL, and names the holding project whenever the caller is
        entitled to see it. Cross-company, the project stays anonymous and
        only the fact is reported — enough to act on, no tenant leak.
        """
        url = _duplicate_canonical_url(exc) or fallback_url
        holder = await self._repo.get_repository_by_canonical_url(url)
        holder_project = getattr(holder, "project", None) if holder else None
        if holder_project is None:
            return grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS,
                f"Repository {url} already belongs to another project. "
                f"A repository can belong to exactly one project.",
            )
        same_company = bool(
            viewer_company_id
            and holder_project.company_id
            and str(holder_project.company_id) == str(viewer_company_id)
        )
        if same_company:
            where = f"project '{holder_project.name}' ({holder_project.id})"
        else:
            where = "a project in another company"
        return grpclib.GRPCError(
            grpclib.const.Status.ALREADY_EXISTS,
            f"Repository {url} is already connected to {where}. "
            f"A repository can belong to exactly one project — open that "
            f"project instead of connecting the repository twice.",
        )

    async def get_project(
        self, get_project_request: GetProjectRequest
    ) -> GetProjectResponse:
        project = await self._repo.get_project(get_project_request.id)
        if project is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {get_project_request.id}",
            )
        proto = _project_to_proto(project)
        # ``current_branch`` is local-provider only.  Forge-backed projects
        # have no working tree mounted to Council; pinging the forge for
        # live HEAD is not worth the cost on every read.  The dialog
        # falls back to ``default_branch`` when this is empty.
        if proto.provider == "local":
            proto.current_branch = await _read_local_head_branch(proto.path)
        await _fill_repo_current_branches(proto)
        return GetProjectResponse(project=proto)

    async def list_projects(
        self, list_projects_request: ListProjectsRequest
    ) -> ListProjectsResponse:
        page = list_projects_request.pagination.page if list_projects_request.pagination else 1
        page_size = list_projects_request.pagination.page_size if list_projects_request.pagination else 50
        if page_size <= 0:
            page_size = 50
        offset = (max(page, 1) - 1) * page_size

        # ADR-041 / ADR-065: the caller states its tenant lens. A company id
        # restricts to that company; ``all_companies`` is a deliberate
        # cross-tenant pass; saying neither is a caller bug and is refused here
        # rather than answered with every tenant's projects.
        company_id = company_filter(list_projects_request.scope)
        include_deleting = list_projects_request.include_deleting
        projects = await self._repo.list_projects(
            company_id=company_id, offset=offset, limit=page_size,
            include_deleting=include_deleting,
        )
        # The number of projects the listing pages through, not the length of this page:
        # a reader paging by `total` stopped after the first page when they were the same.
        total = await self._repo.count_listed_projects(
            company_id=company_id, include_deleting=include_deleting,
        )
        protos = [_project_to_proto(p) for p in projects]
        # Enrich local-provider rows with the live HEAD in parallel — one
        # FS read per project, off-loop via ``asyncio.to_thread`` so the
        # gRPC server stays responsive on large pages.
        local_indexes = [
            i for i, proto in enumerate(protos) if proto.provider == "local"
        ]
        if local_indexes:
            branches = await asyncio.gather(*[
                _read_local_head_branch(protos[i].path) for i in local_indexes
            ])
            for i, branch in zip(local_indexes, branches, strict=True):
                protos[i].current_branch = branch
        await asyncio.gather(*[_fill_repo_current_branches(p) for p in protos])
        return ListProjectsResponse(
            projects=protos,
            pagination=PaginatedResponse(
                total=total,
                page=page,
                page_size=page_size,
            ),
        )

    async def delete_project(
        self, delete_project_request: DeleteProjectRequest
    ) -> DeleteProjectResponse:
        deleted = await self._repo.delete_project(delete_project_request.id)
        if not deleted:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {delete_project_request.id}",
            )
        return DeleteProjectResponse()
