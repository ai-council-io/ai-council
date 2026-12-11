"""``AddFriendlyProject``, ``RemoveFriendlyProject``, ``ListFriendlyProjects``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    AddFriendlyProjectRequest,
    AddFriendlyProjectResponse,
    ListFriendlyProjectsRequest,
    ListFriendlyProjectsResponse,
    RemoveFriendlyProjectRequest,
    RemoveFriendlyProjectResponse,
)

from state_service.models import (
    Project,
)
from state_service.project_wire import _project_to_proto
from state_service.request_checks import require_uuid as _require_uuid

if TYPE_CHECKING:
    from state_service.repository import StateRepository


class FriendshipRpcs:
    """The friendly-project RPCs."""

    _repo: StateRepository

    async def _validated_friendship_pair(
        self, project_id: str, friend_id: str,
    ) -> tuple[str, str]:
        """Validate a friendship request and return the canonical id pair.

        Both projects must exist and belong to the same company: a friendship
        grants read access to the friend's code and knowledge base, so a
        cross-tenant link would be a tenancy hole. Self-friendship is
        meaningless and rejected.
        """
        a = _require_uuid(project_id, "project_id")
        b = _require_uuid(friend_id, "friend_project_id")
        if a == b:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "a project cannot be friendly with itself",
            )
        loaded: list[Project] = []
        for pid in (a, b):
            project = await self._repo.get_project(pid)
            if project is None:
                raise grpclib.GRPCError(
                    grpclib.const.Status.NOT_FOUND, f"Project not found: {pid}",
                )
            loaded.append(project)
        if (loaded[0].company_id or "") != (loaded[1].company_id or ""):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "friendly projects must belong to the same company",
            )
        return a, b

    async def add_friendly_project(
        self, add_friendly_project_request: AddFriendlyProjectRequest,
    ) -> AddFriendlyProjectResponse:
        req = add_friendly_project_request
        a, b = await self._validated_friendship_pair(
            req.project_id, req.friend_project_id,
        )
        if not await self._repo.add_friendly_project(a, b):
            raise grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS,
                f"Projects are already friends: {a} <-> {b}",
            )
        return AddFriendlyProjectResponse()

    async def remove_friendly_project(
        self, remove_friendly_project_request: RemoveFriendlyProjectRequest,
    ) -> RemoveFriendlyProjectResponse:
        req = remove_friendly_project_request
        a = _require_uuid(req.project_id, "project_id")
        b = _require_uuid(req.friend_project_id, "friend_project_id")
        if a == b:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "a project cannot be friendly with itself",
            )
        # No existence check: a deleted project takes its friendships with it
        # (FK cascade), so an unlink of a missing pair is simply a no-op.
        removed = await self._repo.remove_friendly_project(a, b)
        return RemoveFriendlyProjectResponse(removed=removed)

    async def list_friendly_projects(
        self, list_friendly_projects_request: ListFriendlyProjectsRequest,
    ) -> ListFriendlyProjectsResponse:
        req = list_friendly_projects_request
        project_id = _require_uuid(req.project_id, "project_id")
        friends = await self._repo.list_friendly_projects(project_id)
        return ListFriendlyProjectsResponse(
            projects=[_project_to_proto(p) for p in friends],
        )
