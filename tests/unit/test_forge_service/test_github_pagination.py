"""github_paginate helper tests (T1.4.a, ADR-024)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from forge_service.adapter import PushToken
from forge_service.github.auth import InstallationToken
from forge_service.github.client import (
    _parse_next_link,
    build_github_client,
    github_paginate,
)


class _NoopInstallationTokenProvider:
    async def get_installation_token(self) -> InstallationToken:
        return InstallationToken("iat", datetime.now(UTC) + timedelta(hours=1))

    async def refresh_installation_token(self) -> InstallationToken:  # pragma: no cover
        return InstallationToken("iat-2", datetime.now(UTC) + timedelta(hours=1))

    async def mint_push_token(  # pragma: no cover - unused here
        self, repo: str | None = None,
    ) -> PushToken:
        raise NotImplementedError


def _client(handler):
    transport = httpx.MockTransport(handler)
    return build_github_client(
        "https://api.github.com", _NoopInstallationTokenProvider(), transport=transport,
    )


def test_parse_next_link_handles_rfc5988_header() -> None:
    header = (
        '<https://api.github.com/repos/acme/alpha/branches?page=2>; rel="next", '
        '<https://api.github.com/repos/acme/alpha/branches?page=5>; rel="last"'
    )
    assert (
        _parse_next_link(header)
        == "https://api.github.com/repos/acme/alpha/branches?page=2"
    )


def test_parse_next_link_returns_none_when_absent() -> None:
    assert _parse_next_link("") is None
    assert _parse_next_link('<...>; rel="prev"') is None


@pytest.mark.asyncio
async def test_github_paginate_stamps_per_page_100_by_default() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(200, json=[])

    async with _client(handler) as c:
        items = [item async for item in github_paginate(c, "/repos/acme/alpha/branches")]

    assert items == []
    assert observed[0].url.params["per_page"] == "100"


@pytest.mark.asyncio
async def test_github_paginate_array_response_follows_link() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=[{"id": 1}, {"id": 2}],
                headers={
                    "Link": (
                        '<https://api.github.com/repos/acme/alpha/branches?page=2>; '
                        'rel="next"'
                    ),
                },
            )
        return httpx.Response(200, json=[{"id": 3}])

    async with _client(handler) as c:
        items = [item async for item in github_paginate(c, "/repos/acme/alpha/branches")]

    assert [i["id"] for i in items] == [1, 2, 3]
    assert calls == 2


@pytest.mark.asyncio
async def test_github_paginate_wrapped_response_extracts_items_key() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "total_count": 3,
                    "repository_selection": "selected",
                    "repositories": [{"id": 1}, {"id": 2}],
                },
                headers={
                    "Link": (
                        '<https://api.github.com/installation/repositories?page=2>; '
                        'rel="next"'
                    ),
                },
            )
        return httpx.Response(
            200,
            json={
                "total_count": 3,
                "repository_selection": "selected",
                "repositories": [{"id": 3}],
            },
        )

    async with _client(handler) as c:
        items = [
            item async for item in github_paginate(
                c, "/installation/repositories", items_key="repositories",
            )
        ]

    assert [i["id"] for i in items] == [1, 2, 3]
    assert calls == 2


@pytest.mark.asyncio
async def test_github_paginate_respects_custom_per_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["per_page"] == "30"
        return httpx.Response(200, json=[])

    async with _client(handler) as c:
        items = [item async for item in github_paginate(
            c, "/repos/acme/alpha/branches", per_page=30,
        )]
    assert items == []


@pytest.mark.asyncio
async def test_github_paginate_raises_on_5xx() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, json={"message": "bad gateway"})

    async with _client(handler) as c:
        with pytest.raises(httpx.HTTPStatusError):
            async for _ in github_paginate(c, "/repos/x/y/branches"):
                break


@pytest.mark.asyncio
async def test_github_paginate_merges_caller_params_with_per_page() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(200, json=[])

    async with _client(handler) as c:
        items = [item async for item in github_paginate(
            c, "/repos/acme/alpha/commits", params={"sha": "main"},
        )]

    assert items == []
    qs = dict(observed[0].url.params)
    assert qs["sha"] == "main"
    assert qs["per_page"] == "100"
