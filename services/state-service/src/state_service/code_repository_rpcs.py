"""The repository RPCs: add, update, remove, list, and the per-repository watermarks."""

from __future__ import annotations

from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AddRepositoryRequest,
    AddRepositoryResponse,
    ListRepositoriesRequest,
    ListRepositoriesResponse,
    RecordRepositoryPollOutcomeRequest,
    RecordRepositoryPollOutcomeResponse,
    RemoveRepositoryRequest,
    RemoveRepositoryResponse,
    SetRepositoryLastBatchShaRequest,
    SetRepositoryLastBatchShaResponse,
    SetRepositoryLastPolledShaRequest,
    SetRepositoryLastPolledShaResponse,
    UpdateRepositoryRequest,
    UpdateRepositoryResponse,
)

from state_service.project_rpcs import ProjectRpcs
from state_service.project_wire import _PROJECT_PROVIDERS, _repository_to_proto

if TYPE_CHECKING:
    from state_service.repository import StateRepository


class CodeRepositoryRpcs(ProjectRpcs):
    """The repository RPCs. ``AddRepository`` names a conflict through ``ProjectRpcs._repository_conflict``."""

    _repo: StateRepository

    async def add_repository(
        self, add_repository_request: AddRepositoryRequest,
    ) -> AddRepositoryResponse:
        req = add_repository_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        spec = req.spec
        provider = (spec.provider if spec else "") or "local"
        if provider not in _PROJECT_PROVIDERS:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"unknown provider: {provider}",
            )
        # Forge repos are identified by their remote URL; local repos may
        # omit it (a synthetic ``local://<repo_id>`` is synthesised) but must
        # point at a working tree via ``local_path``.
        if provider != "local" and not (spec and spec.canonical_url):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "canonical_url is required for forge repositories",
            )
        if provider == "local" and not (spec and (spec.local_path or spec.canonical_url)):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "local_path is required for local repositories",
            )
        try:
            repo = await self._repo.add_repository(
                req.project_id,
                name=spec.name if spec else "",
                description=spec.description if spec else "",
                provider=provider,
                canonical_url=spec.canonical_url if spec else "",
                provider_repo_id=spec.provider_repo_id if spec else "",
                default_branch=spec.default_branch if spec else "",
                local_path=spec.local_path if spec else "",
            )
        except Exception as exc:
            msg = str(exc)
            if "uq_repositories_canonical_url" in msg:
                # The target project's own company is the viewer here: the
                # caller is already inside that project, so naming a holder
                # from the same tenant leaks nothing new.
                target = await self._repo.get_project(req.project_id)
                raise await self._repository_conflict(
                    exc,
                    viewer_company_id=str(
                        getattr(target, "company_id", "") or "",
                    ),
                    fallback_url=spec.canonical_url if spec else "",
                ) from exc
            raise
        if repo is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Project not found: {req.project_id}",
            )
        return AddRepositoryResponse(repository=_repository_to_proto(repo))

    async def update_repository(
        self, update_repository_request: UpdateRepositoryRequest,
    ) -> UpdateRepositoryResponse:
        req = update_repository_request
        if not req.repository_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "repository_id is required",
            )
        repo = await self._repo.update_repository(
            req.repository_id,
            description=req.description,
            default_branch=req.default_branch,
        )
        if repo is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"Repository not found: {req.repository_id}",
            )
        return UpdateRepositoryResponse(repository=_repository_to_proto(repo))

    async def remove_repository(
        self, remove_repository_request: RemoveRepositoryRequest,
    ) -> RemoveRepositoryResponse:
        req = remove_repository_request
        if not req.repository_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "repository_id is required",
            )
        removed = await self._repo.remove_repository(req.repository_id)
        return RemoveRepositoryResponse(removed=removed)

    async def list_repositories(
        self, list_repositories_request: ListRepositoriesRequest,
    ) -> ListRepositoriesResponse:
        req = list_repositories_request
        if not req.project_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "project_id is required",
            )
        repos = await self._repo.list_repositories(req.project_id)
        return ListRepositoriesResponse(
            repositories=[_repository_to_proto(r) for r in repos],
        )

    async def set_repository_last_polled_sha(
        self,
        set_repository_last_polled_sha_request: SetRepositoryLastPolledShaRequest,
    ) -> SetRepositoryLastPolledShaResponse:
        req = set_repository_last_polled_sha_request
        if not req.repository_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "repository_id is required",
            )
        if not req.sha or len(req.sha) > 64:
            # Mirrors SetProjectLastPolledSha: the RPC advances a real
            # watermark; only the migration writes NULL.
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "sha must be non-empty and ≤64 chars",
            )
        updated = await self._repo.set_repository_last_polled_sha(
            req.repository_id, req.sha,
        )
        return SetRepositoryLastPolledShaResponse(updated=updated)

    async def set_repository_last_batch_sha(
        self,
        set_repository_last_batch_sha_request: SetRepositoryLastBatchShaRequest,
    ) -> SetRepositoryLastBatchShaResponse:
        req = set_repository_last_batch_sha_request
        if not req.repository_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "repository_id is required",
            )
        if not req.sha or len(req.sha) > 64:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "sha must be non-empty and ≤64 chars",
            )
        updated = await self._repo.set_repository_last_batch_sha(
            req.repository_id, req.sha,
        )
        return SetRepositoryLastBatchShaResponse(updated=updated)

    async def record_repository_poll_outcome(
        self,
        record_repository_poll_outcome_request: RecordRepositoryPollOutcomeRequest,
    ) -> RecordRepositoryPollOutcomeResponse:
        """Advance or clear a repository's commit-poll backoff.

        The delay is NOT taken from the caller: it is derived here from the
        repository's own failure count, because the same value is read back by
        the query that selects pollable rows. A caller-supplied delay would be a
        second policy, and the two would be free to disagree.
        """
        req = record_repository_poll_outcome_request
        if not req.repository_id:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT, "repository_id is required",
            )
        updated, failures, next_at = await self._repo.record_repository_poll_outcome(
            req.repository_id, reached=req.reached, reason=req.reason,
        )
        return RecordRepositoryPollOutcomeResponse(
            updated=updated,
            consecutive_failures=failures,
            next_poll_at=Timestamp(seconds=int(next_at.timestamp()) if next_at else 0),
        )
