"""Httpx client factory + Link-header pagination for GitHub (T1.4, ADR-024).

GitHub REST v3 paginates via the RFC 5988 ``Link`` header (same format
as GitLab) and the ``?page=N&per_page=K`` query string.  It does NOT
support keyset pagination publicly, so we don't stamp any keyset hints
— just follow ``rel="next"`` URLs verbatim.

Two endpoint shapes are supported:

1. **Array responses** (most endpoints — branches, commits, pulls,
   comments).  ``github_paginate(client, path, params)`` yields items
   directly from each page's JSON array.
2. **Wrapped responses** (``/installation/repositories`` returns
   ``{total_count, repository_selection, repositories: [...]}``).
   Caller passes ``items_key="repositories"`` and the helper extracts
   the nested array per page.

One helper covers both to keep the adapter's loop bodies uniform.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

from forge_service.github.auth import GitHubAppAuth, InstallationTokenProvider

_NEXT_LINK_PATTERN = re.compile(r'<([^>]+)>\s*;\s*rel="next"', flags=re.IGNORECASE)

# GitHub REST v3 per-page cap is 100; request the max to minimise
# round-trips on polling workflows (ADR-024 §5).
_GITHUB_DEFAULT_PER_PAGE = 100

_DEFAULT_TIMEOUT_SECONDS = 30.0


def build_github_client(
    base_url: str,
    token_provider: InstallationTokenProvider,
    *,
    timeout: float = _DEFAULT_TIMEOUT_SECONDS,
    transport: httpx.AsyncBaseTransport | None = None,
) -> httpx.AsyncClient:
    """Construct an ``httpx.AsyncClient`` configured for a GitHub instance.

    ``base_url`` is the API origin — ``https://api.github.com`` for
    github.com or ``https://github.company.com/api/v3`` for GHES.
    Adapter methods append the ``/repos/...`` paths themselves.
    """
    return httpx.AsyncClient(
        base_url=base_url.rstrip("/"),
        auth=GitHubAppAuth(token_provider),
        timeout=timeout,
        transport=transport,
    )


def _parse_next_link(link_header: str) -> str | None:
    """Extract the URL marked ``rel="next"`` from an RFC 5988 ``Link`` header."""
    if not link_header:
        return None
    match = _NEXT_LINK_PATTERN.search(link_header)
    return match.group(1) if match else None


async def github_paginate(
    client: httpx.AsyncClient,
    path: str,
    params: dict[str, Any] | None = None,
    *,
    items_key: str | None = None,
    per_page: int = _GITHUB_DEFAULT_PER_PAGE,
) -> AsyncIterator[dict[str, Any]]:
    """Yield rows from a GitHub collection endpoint, following ``Link`` pages.

    ``items_key`` — set to the field name when the response is wrapped
    in a dict (``/installation/repositories`` → ``"repositories"``).
    When ``None``, each page's body is expected to be a JSON array.

    Caller keeps control of sort parameters; this helper only handles
    ``per_page`` + pagination traversal.
    """
    first_params: dict[str, Any] = {"per_page": per_page}
    if params:
        first_params.update(params)

    response = await client.get(path, params=first_params)
    response.raise_for_status()

    while True:
        body = response.json()
        items = body[items_key] if items_key else body
        for item in items:
            yield item

        next_url = _parse_next_link(response.headers.get("link", ""))
        if not next_url:
            return
        response = await client.get(next_url)
        response.raise_for_status()
