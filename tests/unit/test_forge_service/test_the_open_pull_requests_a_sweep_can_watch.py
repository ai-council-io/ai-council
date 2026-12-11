"""Enumerating OPEN pull requests on GitHub, and carrying the head that makes a sweep cheap.

The sweep that auto-watches a project's merge requests asks "which are open, and has any of
them moved since I last looked?". The head of an open pull request travels in the listing, so
no detail call per pull request is needed — provided our parsed object keeps it.

GitHub's pulls endpoint has ``state=open`` and needs no client-side pass — unlike the merged
case, where ``state=closed`` also returns pull requests closed without merging and ``merged_at``
has to be checked. That asymmetry is why ``list_open_mrs`` is not ``list_merged_mrs`` with a
different string.

What is NOT measured here: the GitHub half is derived rather than read off a live GitHub —
``_parse_pr`` reads ``head.ref`` out of the same list payload in ``list_merged_mrs``, and
``head`` is one object, so ``head.sha`` travels with a field already trusted from it.
"""
from __future__ import annotations

from typing import Any

import httpx
import pytest
from forge_service.adapter import MergeRequestState
from forge_service.github import GitHubAdapter


def _gh_open_pr(number: int = 4, sha: str = "aa11bb22cc33") -> dict[str, Any]:
    return {
        "number": number,
        "state": "open",
        "merged": False,
        "title": "add billing retries",
        "body": "",
        "head": {"ref": f"feat/x{number}", "sha": sha},
        "base": {"ref": "main", "sha": "base00"},
        "html_url": f"https://github.com/o/r/pull/{number}",
        "created_at": "2026-09-01T10:00:00Z",
        "updated_at": "2026-09-01T11:00:00Z",
        "merged_at": None,
        "merge_commit_sha": None,
    }


def _github(handler: object) -> GitHubAdapter:
    client = httpx.AsyncClient(
        base_url="https://api.github.com",
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )
    return GitHubAdapter(client)


@pytest.mark.asyncio
async def test_github_asks_for_open_and_needs_no_client_side_pass() -> None:
    """The asymmetry with the merged case, stated as an assertion.

    `list_merged_mrs` must filter client-side because `state=closed` also
    returns PRs closed WITHOUT merging. Open has no such contamination, so a
    client-side re-check here would be dead code that looks like diligence.
    """
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.params.get("state", ""))
        return httpx.Response(200, json=[_gh_open_pr()])

    mrs = await _github(handler).list_open_mrs("o/r")

    assert seen == ["open"]
    assert len(mrs) == 1
    assert mrs[0].state is MergeRequestState.OPEN
    assert mrs[0].head_sha == "aa11bb22cc33"


@pytest.mark.asyncio
async def test_a_repository_with_no_open_pull_requests_returns_empty() -> None:
    """Zero open pull requests is the ordinary condition, and must not be an error."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    assert await _github(handler).list_open_mrs("o/r") == []


@pytest.mark.asyncio
async def test_the_rpc_reaches_the_adapter_and_carries_the_head() -> None:
    """The seam the adapter tests cannot see.

    A correct adapter reached by an RPC that forwards the wrong argument, or a
    translator that drops `head_sha`, leaves the sweep comparing every merge
    request against an empty string — which reads as "moved" every single time
    and re-reviews the whole repository on every tick.
    """
    from ai_council_proto.ai_council.forge.v1 import (  # noqa: PLC0415
        ListOpenMRsRequest,
    )
    from forge_service.servicer import ForgeServicer  # noqa: PLC0415

    seen: list[tuple[str, int]] = []

    class _Adapter:
        provider = "github"

        async def list_open_mrs(
            self, provider_repo_id: str, limit: int = 100,
        ) -> list[Any]:
            seen.append((provider_repo_id, limit))
            def handler(_r: httpx.Request) -> httpx.Response:
                return httpx.Response(200, json=[_gh_open_pr(sha="deadbeef1234")])
            return await _github(handler).list_open_mrs(provider_repo_id)

    class _Resolver:
        async def resolve(self, **_: object) -> _Adapter:
            return _Adapter()

        async def close(self) -> None: ...

    servicer = ForgeServicer(
        adapter_resolver=_Resolver(),  # type: ignore[arg-type]
        flow_provider=None,  # type: ignore[arg-type]
    )
    resp = await servicer.list_open_m_rs(
        ListOpenMRsRequest(user_id="u", provider="github", provider_repo_id="o/r"),
    )

    assert seen == [("o/r", 100)], (
        "a zero limit on the wire must not reach the adapter as 'fetch nothing'"
    )
    assert len(resp.mrs) == 1
    assert resp.mrs[0].head_sha == "deadbeef1234", (
        "the head died between the adapter and the wire — the sweep would then "
        "compare every MR against an empty string and re-review the repository "
        "on every tick"
    )
