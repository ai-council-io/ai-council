"""Resolve a project's friendly projects to readable checkouts (ADR-051).

Friendship is symmetric and lives in state-service; the gateway exposes it at
``GET /api/v1/projects/{id}/friends``, already filtered to the projects the
CALLER may see. The bridge then turns each friend into a host path with the same
:class:`~claude_bridge.project_resolver.ProjectResolver` used for the current
project — which is what handles multi-repo host views (ADR-046).

A friend whose code is not on disk yet (never analyzed) is skipped rather than
fatal: the chat must open even when one of several friendly projects has no
checkout.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from claude_bridge.chat_policy import FriendlyProject
from claude_bridge.project_resolver import ProjectNotAnalyzedError, ProjectResolver

logger = logging.getLogger(__name__)


class FriendlyProjectsClient:
    """Lists a project's friends and resolves each to a host checkout path."""

    def __init__(self, api_gateway_url: str, resolver: ProjectResolver) -> None:
        self._api_gateway_url = api_gateway_url.rstrip("/")
        self._resolver = resolver
        self._client: httpx.AsyncClient | None = None

    async def resolve(
        self, project_id: str, user_token: str,
    ) -> tuple[FriendlyProject, ...]:
        """The friendly projects this user may read, with their host paths.

        Never raises: a chat that cannot list or resolve friends still opens on
        the current project. Failures are logged, not surfaced.
        """
        friends = await self._list(project_id, user_token)
        resolved: list[FriendlyProject] = []
        for friend in friends:
            friend_id = str(friend.get("id") or "")
            if not friend_id:
                continue
            try:
                project = await self._resolver.resolve(friend_id, user_token=user_token)
            except ProjectNotAnalyzedError:
                logger.info(
                    "Friendly project %s has no checkout yet — skipped", friend_id,
                )
                continue
            except (ValueError, httpx.HTTPError):
                logger.warning(
                    "Friendly project %s could not be resolved — skipped",
                    friend_id,
                    exc_info=True,
                )
                continue
            resolved.append(
                FriendlyProject(
                    project_id=project.project_id,
                    name=project.project_name or str(friend.get("name") or ""),
                    path=project.project_path,
                ),
            )
        return tuple(resolved)

    async def _list(self, project_id: str, user_token: str) -> list[dict[str, Any]]:
        url = f"{self._api_gateway_url}/api/v1/projects/{project_id}/friends"
        try:
            client = await self._get_client()
            response = await client.get(
                url, headers={"Authorization": f"Bearer {user_token}"},
            )
            if response.status_code != httpx.codes.OK:
                logger.warning(
                    "Friendly-projects lookup returned %s for %s",
                    response.status_code, project_id,
                )
                return []
            payload = response.json()
        except Exception:  # noqa: BLE001 — the chat opens without friends
            logger.warning(
                "Friendly-projects lookup failed for %s", project_id, exc_info=True,
            )
            return []
        friends = payload.get("friends") if isinstance(payload, dict) else None
        return [f for f in friends if isinstance(f, dict)] if isinstance(friends, list) else []

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None


__all__ = ["FriendlyProjectsClient"]
