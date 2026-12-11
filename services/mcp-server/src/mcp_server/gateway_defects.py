"""The gateway calls of the defect register that are not knowledge reads (`AsyncHTTPClient` mixes them in).

Kept apart from `gateway_client` so that module stops growing: it is past the file size limit.
"""

from __future__ import annotations

from typing import Any

from ai_council_shared.defect_fix_commits import fix_commits_wait_seconds
from ai_council_shared.grpc_client import deadline_for_budget

from mcp_server.writer_line import ReaderLine

#: How long this client waits for the fix-commit search: one rung above the gateway's own transport deadline for it
#: (`routes/defects.py`, ``deadline_for_budget(fix_commits_wait_seconds())``), which sits above the orchestrator's
#: wait. Derived, never written: a literal here is a second cap that drifts.
FIX_COMMITS_READ_TIMEOUT_SECONDS = deadline_for_budget(deadline_for_budget(fix_commits_wait_seconds()))


class DefectsMixin:
    """The register's counts and rows (DF-7.7), the component vocabulary (DF-7.3) and the commits that say they fix
    a defect (DF-7.5)."""

    _request: Any

    async def defect_register(self, project_id: str, *, line: ReaderLine, rows: bool) -> dict[str, Any]:
        """The register on ``line``: ``counts`` from every entry tagged defect, and ``rows`` (fqn, title, tags,
        created_at, updated_at) when ``rows`` is asked — graph-service's narrow read, not the enriched listing
        (DF-7.7)."""
        params = line.params()
        if rows:
            params["rows"] = "true"
        response = await self._request("GET", f"/api/v1/projects/{project_id}/defects", params=params)
        response.raise_for_status()
        return response.json()

    async def get_component_vocabulary(self, project_id: str) -> dict[str, Any]:
        """The names a defect's component tag may use: architecture groups and top directories (ADR-234, DF-7.3)."""
        response = await self._request("GET", f"/api/v1/projects/{project_id}/components")
        response.raise_for_status()
        return response.json()

    async def find_defect_fix_commits(
        self, project_id: str, defect_ids: list[str], *, branch: str = "", base: str = "",
    ) -> dict[str, Any]:
        """Which commits on the reader's line say they fix one of ``defect_ids`` — computed from git (DF-7.5)."""
        params = {"ids": ",".join(defect_ids)}
        if branch:
            params["branch"] = branch
        if base:
            params["base"] = base
        response = await self._request(
            "GET", f"/api/v1/projects/{project_id}/defects/fix-commits",
            params=params, timeout=FIX_COMMITS_READ_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()
