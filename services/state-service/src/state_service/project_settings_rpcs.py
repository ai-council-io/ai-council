"""Project settings, ownership, company, forge identity, MR watch and the per-project watermarks."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    ListProjectsForMrWatchRequest,
    ListProjectsForMrWatchResponse,
    MoveProjectToCompanyRequest,
    MoveProjectToCompanyResponse,
    ReassignProjectOwnerRequest,
    ReassignProjectOwnerResponse,
    SetProjectLanguagesRequest,
    SetProjectLanguagesResponse,
    SetProjectLastBatchShaRequest,
    SetProjectLastBatchShaResponse,
    SetProjectLastPolledShaRequest,
    SetProjectLastPolledShaResponse,
    SetProjectLocalClonePathRequest,
    SetProjectLocalClonePathResponse,
    SetProjectMrWatchRequest,
    SetProjectMrWatchResponse,
    UpdateProjectForgeIdentityRequest,
    UpdateProjectForgeIdentityResponse,
    UpdateProjectSettingsRequest,
    UpdateProjectSettingsResponse,
    WatchedProject,
)

from state_service.project_wire import _PROJECT_PROVIDERS, _project_to_proto, _repository_to_proto

if TYPE_CHECKING:
    from state_service.repository import StateRepository


class ProjectSettingsRpcs:
    """The project-level setters: settings, owner, company, forge identity, MR watch, watermarks."""

    _repo: StateRepository

    async def update_project_forge_identity(
        self,
        update_project_forge_identity_request: UpdateProjectForgeIdentityRequest,
    ) -> UpdateProjectForgeIdentityResponse:
        """Atomically migrate a project onto a new forge identity (T2.4).

        Validates inputs server-side so the CLI can trust a successful
        response. The UNIQUE constraint on ``canonical_url`` surfaces as
        ``ALREADY_EXISTS`` so callers distinguish "another project already
        holds that URL" from genuine transport errors.
        """
        req = update_project_forge_identity_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        if req.provider not in _PROJECT_PROVIDERS:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"invalid provider: {req.provider!r}",
            )
        if not req.canonical_url:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "canonical_url is required",
            )
        if req.provider != "local" and not req.provider_project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "provider_project_id is required for forge providers",
            )

        # ADR-046 (M8.1.b): the forge identity lives on the REPOSITORY —
        # the legacy project columns are gone. Optional owner transfer
        # stays a project-level update.
        if req.owner_id:
            updated = await self._repo.update_project_forge_identity(
                req.project_id, {"owner_id": req.owner_id},
            )
            if updated is None:
                raise grpclib.GRPCError(
                    grpclib.const.Status.NOT_FOUND,
                    f"Project not found: {req.project_id}",
                )

        if req.provider != "local":
            try:
                await self._repo.upsert_first_repo_forge_identity(
                    req.project_id,
                    provider=req.provider,
                    canonical_url=req.canonical_url,
                    provider_repo_id=req.provider_project_id or "",
                    default_branch=req.default_branch or "",
                )
            except Exception as exc:
                msg = str(exc)
                if "uq_repositories_canonical_url" in msg or "unique" in msg.lower():
                    raise grpclib.GRPCError(
                        grpclib.const.Status.ALREADY_EXISTS,
                        f"canonical_url already in use: {req.canonical_url}",
                    ) from exc
                raise

        refreshed = await self._repo.get_project(req.project_id)
        if refreshed is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {req.project_id}",
            )
        return UpdateProjectForgeIdentityResponse(
            project=_project_to_proto(refreshed),
        )

    async def reassign_project_owner(
        self,
        reassign_project_owner_request: ReassignProjectOwnerRequest,
    ) -> ReassignProjectOwnerResponse:
        """Transfer a project onto a new owner (M6).

        A project's ``owner_id`` drives background sweeps (analysis and
        commit-poll clone run under the owner's per-user forge credentials).
        When an owner is deactivated or deleted their projects go ownerless
        and silently stop updating; this lets an admin reassign ownership.

        Validates server-side so the caller can trust a successful response:
        both ids must be present, the new owner must exist and be active, and
        the project must exist. Returns the refreshed project row.
        """
        req = reassign_project_owner_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        if not req.new_owner_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "new_owner_id is required",
            )

        # NOTE: this RPC is reachable only via the platform-super-admin route.
        # Cross-company reassignment (assigning an owner who is not a member of
        # the project's company) is the admin's responsibility; per-company
        # membership validation here is a deferred follow-up (ADR-041 tenancy).
        new_owner = await self._repo.get_user(req.new_owner_id)
        if new_owner is None or not new_owner.is_active:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"new owner {req.new_owner_id} not found or inactive",
            )

        project = await self._repo.get_project(req.project_id)
        if project is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {req.project_id}",
            )

        await self._repo.update_project(
            req.project_id, owner_id=req.new_owner_id,
        )
        refreshed = await self._repo.get_project(req.project_id)
        if refreshed is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {req.project_id}",
            )
        return ReassignProjectOwnerResponse(project=_project_to_proto(refreshed))

    async def move_project_to_company(
        self,
        move_project_to_company_request: MoveProjectToCompanyRequest,
    ) -> MoveProjectToCompanyResponse:
        """Move a project to another company/tenant (ADR-041).

        Relabels ``company_id`` (and optionally the owner) in a single atomic
        row update so listing and the visibility gate follow the project to the
        target company. ``new_owner_id`` empty keeps the current owner; a
        non-empty value must reference an existing, active user — the owner is
        mandatory and must stay valid (decision "owner_id is mandatory").

        Cross-service concerns — the target company existing, the owner being a
        member of it, and dropping the source company's project-scoped roles —
        are the api-gateway's to orchestrate (authz owns companies, memberships
        and roles), never state-service's, per database-per-service.
        """
        req = move_project_to_company_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        if not req.new_company_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "new_company_id is required",
            )

        # An explicit new owner must be a real, active user. Empty leaves the
        # existing owner untouched (already mandatory + valid on the row).
        if req.new_owner_id:
            new_owner = await self._repo.get_user(req.new_owner_id)
            if new_owner is None or not new_owner.is_active:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    f"new owner {req.new_owner_id} not found or inactive",
                )

        project = await self._repo.get_project(req.project_id)
        if project is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {req.project_id}",
            )

        updates: dict[str, str] = {"company_id": req.new_company_id}
        if req.new_owner_id:
            updates["owner_id"] = req.new_owner_id
        await self._repo.update_project(req.project_id, **updates)
        refreshed = await self._repo.get_project(req.project_id)
        if refreshed is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {req.project_id}",
            )
        return MoveProjectToCompanyResponse(project=_project_to_proto(refreshed))

    async def update_project_settings(
        self,
        update_project_settings_request: UpdateProjectSettingsRequest,
    ) -> UpdateProjectSettingsResponse:
        """Merge a JSON patch into a project's ``settings`` (ADR-035, T8.2.d.2.a).

        ``settings_json`` must decode to a JSON object; it is merged at the top
        level of keys into the existing settings (sibling sections preserved).
        An empty patch is a no-op that still echoes the current row.
        """
        req = update_project_settings_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        try:
            patch = json.loads(req.settings_json) if req.settings_json else {}
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"settings_json is not valid JSON: {exc}",
            ) from exc
        if not isinstance(patch, dict):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "settings_json must be a JSON object",
            )

        updated = await self._repo.update_project_settings(req.project_id, patch)
        if updated is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {req.project_id}",
            )
        return UpdateProjectSettingsResponse(project=_project_to_proto(updated))

    async def set_project_mr_watch(
        self, set_project_mr_watch_request: SetProjectMrWatchRequest
    ) -> SetProjectMrWatchResponse:
        """Start or stop watching a project's merge requests (review Step 6).

        The moment is the REPOSITORY's to stamp, not this handler's and not the
        caller's — see `set_project_mr_watch` there for why a caller-supplied
        timestamp would undo the watermark's whole purpose.
        """
        req = set_project_mr_watch_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        updated, stamp = await self._repo.set_project_mr_watch(
            req.project_id, enabled=req.enabled,
        )
        return SetProjectMrWatchResponse(
            updated=updated,
            enabled_at=int(stamp.timestamp()) if stamp else 0,
        )

    async def list_projects_for_mr_watch(
        self, list_projects_for_mr_watch_request: ListProjectsForMrWatchRequest
    ) -> ListProjectsForMrWatchResponse:
        """Every watched project, cross-user, for the sweep.

        No `TenantScope`, and that is a decision rather than an omission: this
        is a system sweep with no tenant of its own, the same shape
        `ListTasksForPoll` and the nightly reconciliation already have. Every
        row it returns is one somebody explicitly asked to be watched, so the
        listing cannot enumerate anything nobody opted into.
        """
        del list_projects_for_mr_watch_request
        projects = await self._repo.list_projects_for_mr_watch()
        return ListProjectsForMrWatchResponse(
            projects=[
                WatchedProject(
                    project_id=p.id,
                    name=p.name,
                    owner_id=p.owner_id or "",
                    mr_watch_enabled_at=(
                        int(p.mr_watch_enabled_at.timestamp())
                        if p.mr_watch_enabled_at
                        else 0
                    ),
                    repositories=[
                        _repository_to_proto(r) for r in p.repositories
                    ],
                )
                for p in projects
            ],
        )

    async def set_project_last_polled_sha(
        self, set_project_last_polled_sha_request: SetProjectLastPolledShaRequest
    ) -> SetProjectLastPolledShaResponse:
        req = set_project_last_polled_sha_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        if not req.sha or len(req.sha) > 64:
            # The column is 64-char capped (SHA-256 hex headroom, see
            # migration 009). Empty ``sha`` is also rejected: only migration
            # 009 sets NULL, the RPC exists to advance a real watermark.
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "sha must be non-empty and ≤64 chars",
            )
        updated = await self._repo.set_project_last_polled_sha(
            req.project_id, req.sha,
        )
        return SetProjectLastPolledShaResponse(updated=updated)

    async def set_project_last_batch_sha(
        self, set_project_last_batch_sha_request: SetProjectLastBatchShaRequest
    ) -> SetProjectLastBatchShaResponse:
        req = set_project_last_batch_sha_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        if len(req.sha) > 64:
            # 64-char cap (SHA-256 hex headroom, migration 022). An EMPTY ``sha``
            # is allowed: git-less LOCAL projects have no head, but a complete
            # batch/full run must still stamp ``last_batch_at`` (the "Metrics as
            # of X" freshness banner). An empty ``last_batch_sha`` reads as "never
            # batched" to the nightly dedup, which is correct — local projects are
            # excluded from the nightly sweep, so they are never SHA-deduped.
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "sha must be ≤64 chars",
            )
        updated = await self._repo.set_project_last_batch_sha(
            req.project_id, req.sha,
        )
        return SetProjectLastBatchShaResponse(updated=updated)

    async def set_project_languages(
        self, set_project_languages_request: SetProjectLanguagesRequest
    ) -> SetProjectLanguagesResponse:
        req = set_project_languages_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        # Empty ``languages`` is rejected: the only caller (the analysis
        # workflow's detection step) calls this exclusively when detection found
        # at least one language, so an empty list signals a caller bug rather
        # than a legitimate "clear the column" — and silently wiping a populated
        # ``languages`` column would break scan-flavor routing on the next run.
        if not req.languages:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "languages must be non-empty",
            )
        updated = await self._repo.set_project_languages(
            req.project_id, list(req.languages),
        )
        return SetProjectLanguagesResponse(updated=updated)

    async def set_project_local_clone_path(
        self,
        set_project_local_clone_path_request: SetProjectLocalClonePathRequest,
    ) -> SetProjectLocalClonePathResponse:
        req = set_project_local_clone_path_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id is required",
            )
        # Column is 1024-char capped (see migration 014). Empty is rejected:
        # clearing the path is a destructive op no current caller needs and
        # would silently disable subsequent analysis.
        if not req.local_clone_path or len(req.local_clone_path) > 1024:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "local_clone_path must be non-empty and ≤1024 chars",
            )
        updated = await self._repo.set_project_local_clone_path(
            req.project_id, req.local_clone_path,
        )
        return SetProjectLocalClonePathResponse(updated=updated)
