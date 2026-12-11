"""Unit tests for author_ids → authors enrichment helper."""

from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import GetUserRequest
from api_gateway.author_enrichment import (
    enrich_list_with_authors,
    enrich_with_authors,
    resolve_authors,
)


@dataclass
class _MockUserInfo:
    id: str = ""
    email: str = ""
    name: str = ""


@dataclass
class _MockGetUserResponse:
    user: _MockUserInfo = field(default_factory=_MockUserInfo)


def _make_pool(get_user_side_effect: object = None) -> MagicMock:
    pool = MagicMock()
    pool.state = AsyncMock()
    if get_user_side_effect is not None:
        pool.state.get_user.side_effect = get_user_side_effect
    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    return pool


class TestResolveAuthors:
    """resolve_authors — parallel GetUser calls with best-effort fallback."""

    @pytest.mark.asyncio
    async def test_resolve_valid_ids(self) -> None:
        pool = _make_pool()
        pool.state.get_user.return_value = _MockGetUserResponse(
            user=_MockUserInfo(id="u1", email="a@b.com", name="Alice"),
        )
        result = await resolve_authors(pool, ["u1"])
        assert len(result) == 1
        assert result[0] == {"id": "u1", "email": "a@b.com", "name": "Alice"}

    @pytest.mark.asyncio
    async def test_resolve_empty_list(self) -> None:
        pool = _make_pool()
        result = await resolve_authors(pool, [])
        assert result == []
        pool.state.get_user.assert_not_called()

    @pytest.mark.asyncio
    async def test_resolve_user_not_found(self) -> None:
        pool = _make_pool(get_user_side_effect=Exception("NOT_FOUND"))
        result = await resolve_authors(pool, ["u-missing"])
        assert len(result) == 1
        assert result[0]["id"] == "u-missing"
        assert result[0]["name"] == ""

    @pytest.mark.asyncio
    async def test_resolve_deduplication(self) -> None:
        pool = _make_pool()
        pool.state.get_user.return_value = _MockGetUserResponse(
            user=_MockUserInfo(id="u1", email="a@b.com", name="Alice"),
        )
        result = await resolve_authors(pool, ["u1", "u1", "u1"])
        # Should call GetUser only once for the unique ID
        assert pool.state.get_user.call_count == 1
        # But return 3 entries matching the input length
        assert len(result) == 3


class TestEnrichWithAuthors:
    """enrich_with_authors — in-place enrichment of a single dict."""

    @pytest.mark.asyncio
    async def test_enriches_json_string(self) -> None:
        pool = _make_pool()
        pool.state.get_user.return_value = _MockGetUserResponse(
            user=_MockUserInfo(id="u1", email="a@b.com", name="Alice"),
        )
        data: dict = {"fqn": "f1", "author_ids": ["u1"]}
        await enrich_with_authors(pool, data)
        assert "authors" in data
        assert len(data["authors"]) == 1
        assert data["authors"][0]["name"] == "Alice"

    @pytest.mark.asyncio
    async def test_missing_author_ids_field(self) -> None:
        pool = _make_pool()
        data: dict = {"fqn": "f1"}
        await enrich_with_authors(pool, data)
        assert data["authors"] == []


class TestEnrichListWithAuthors:
    """enrich_list_with_authors — batch enrichment for list of items."""

    @pytest.mark.asyncio
    async def test_batch_resolve(self) -> None:
        async def _get_user(req: GetUserRequest) -> _MockGetUserResponse:
            uid = req.id
            return _MockGetUserResponse(
                user=_MockUserInfo(id=uid, email=f"{uid}@b.com", name=uid.upper()),
            )

        pool = _make_pool()
        pool.state.get_user.side_effect = _get_user

        items = [
            {"fqn": "f1", "author_ids": ["u1"]},
            {"fqn": "f2", "author_ids": ["u2"]},
            {"fqn": "f3", "author_ids": ["u1", "u2"]},
        ]
        await enrich_list_with_authors(pool, items)

        assert items[0]["authors"][0]["name"] == "U1"
        assert items[1]["authors"][0]["name"] == "U2"
        assert len(items[2]["authors"]) == 2
        # Only 2 unique IDs → 2 GetUser calls
        assert pool.state.get_user.call_count == 2
