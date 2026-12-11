"""Shared doubles for the task-workspace servicer cases.

`cache_mock` and `repo_mock` began inside `test_enrich_task_diff.py` and were imported
from there by a second module (AF-75), which made the importing module shadow the
fixture names in every signature. A conftest is the mechanism pytest already has for
this: one definition, discovered rather than imported.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.task_workspace.v1 import EnrichTaskDiffResponse
from task_workspace_service.cache import DiffCache


@pytest.fixture
def cache_mock() -> MagicMock:
    """In-memory ``DiffCache`` substitute backed by two dicts (diff +
    enrichment)."""
    diff_store: dict[str, object] = {}
    enrich_store: dict[str, EnrichTaskDiffResponse] = {}

    async def get_diff(key: str):
        return diff_store.get(key)

    async def set_diff(key: str, response, ttl_seconds=None):
        diff_store[key] = response

    async def get_enrichment(key: str):
        return enrich_store.get(key)

    async def set_enrichment(key: str, response, ttl_seconds=None):
        enrich_store[key] = response

    async def evict_for_task(task_id: str) -> int:
        prefix = f"task_workspace:{task_id}:"
        for store in (diff_store, enrich_store):
            for k in [k for k in store if k.startswith(prefix)]:
                del store[k]
        return 0

    cache = MagicMock(spec=DiffCache)
    cache.get_diff = AsyncMock(side_effect=get_diff)
    cache.set_diff = AsyncMock(side_effect=set_diff)
    cache.get_enrichment = AsyncMock(side_effect=get_enrichment)
    cache.set_enrichment = AsyncMock(side_effect=set_enrichment)
    cache.evict_for_task = AsyncMock(side_effect=evict_for_task)
    cache._enrich_store = enrich_store  # noqa: SLF001
    return cache


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.record_snapshot = AsyncMock(return_value="snap-uuid")
    return repo
