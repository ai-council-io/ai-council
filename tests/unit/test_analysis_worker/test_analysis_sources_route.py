"""The /analysis-source-connections routes over a build's table of external sources (ADR-040, ADR-230).

GET: the encrypted token must NEVER appear in the response — only url / edition / scan_self are
surfaced so the admin form can re-hydrate across reloads.

POST {source_id}/test and {source_id}/remedies/{remedy_id}: a source the table does not run, a
repair its row does not offer, and nothing configured are each a 404; a store that could not be
read is a 503 naming why, never "nothing configured".

The source is a stand-in written by the tests: the open build runs none. SonarQube's row through
the same routes — its real probe and its database migration — is
tested with the paid build.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from ai_council_plugins.providers.connection import SourceConfig
from ai_council_plugins.providers.connection_store import (
    ConnectionStoreUnavailableError,
    ReadOutcome,
    StoredConnection,
)
from analysis_worker.external_source_table import ExternalSource, table_with
from analysis_worker.routes.analysis_sources import install_sources, router
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from tests.unit.test_analysis_worker.external_source_stand_in import STAND_IN, STAND_IN_URL, StandInSource

_CONNECTION = SourceConfig(
    source_id=STAND_IN,
    url="https://scan.example.com",
    token="SUPER-SECRET-TOKEN",
    edition="community",
    enabled=True,
    scan_self=True,
)


def _app(*rows: ExternalSource) -> FastAPI:
    app = FastAPI()
    install_sources(app, table_with((), rows or (StandInSource().source(),)))
    app.include_router(router)
    return app


def _patch_sources(sources: list[SourceConfig]) -> AbstractContextManager[object]:
    return patch(
        "analysis_worker.routes.analysis_sources.resolve_analysis_sources",
        new=AsyncMock(return_value=sources),
    )


def _patch_unreadable_store() -> AbstractContextManager[object]:
    error = ConnectionStoreUnavailableError([StoredConnection(
        STAND_IN, ReadOutcome.UNREADABLE,
        detail=f"FAILED_PRECONDITION: system_config[analysis_source.{STAND_IN}] decryption failed",
    )])
    return patch(
        "analysis_worker.routes.analysis_sources.resolve_analysis_sources",
        new=AsyncMock(side_effect=error),
    )


async def _get(app: FastAPI) -> httpx.Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        return await c.get("/analysis-source-connections")


async def _post(path: str) -> httpx.Response:
    async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
        return await c.post(f"/analysis-source-connections/{path}")


@pytest.mark.asyncio
async def test_the_listing_returns_non_secret_fields_without_the_token() -> None:
    with _patch_sources([_CONNECTION]):
        resp = await _get(_app())

    assert resp.status_code == 200
    assert "SUPER-SECRET-TOKEN" not in resp.text
    assert resp.json()["connections"] == [{
        "source_id": STAND_IN,
        "url": "https://scan.example.com",
        "edition": "community",
        "scan_self": True,
    }]


@pytest.mark.asyncio
async def test_the_listing_names_what_the_stack_ships_and_nothing_else() -> None:
    shipped = StandInSource().source()
    not_shipped = ExternalSource(
        source_id="other", provider=shipped.provider, pull=shipped.pull, probe=shipped.probe)

    with _patch_sources([]):
        body = (await _get(_app(shipped, not_shipped))).json()

    assert body == {"connections": [], "bundled": [{"source_id": STAND_IN, "url": STAND_IN_URL}]}


@pytest.mark.asyncio
async def test_an_empty_table_lists_nothing() -> None:
    app = FastAPI()
    install_sources(app, table_with((), ()))
    app.include_router(router)

    with _patch_sources([]):
        resp = await _get(app)

    assert resp.status_code == 200
    assert resp.json() == {"connections": [], "bundled": []}


@pytest.mark.asyncio
async def test_testing_a_source_that_is_not_configured_is_404() -> None:
    with _patch_sources([]):
        resp = await _post(f"{STAND_IN}/test")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_testing_a_configured_source_the_build_does_not_run_is_404() -> None:
    unknown = SourceConfig(source_id="semgrep", url="https://semgrep.example", token="t", enabled=True)
    with _patch_sources([unknown]):
        resp = await _post("semgrep/test")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_a_repair_the_row_does_not_offer_is_404_and_runs_nothing() -> None:
    stand_in = StandInSource()
    app = _app(stand_in.source())

    with _patch_sources([_CONNECTION]):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            resp = await c.post(f"/analysis-source-connections/{STAND_IN}/remedies/drop_database")

    assert resp.status_code == 404
    assert stand_in.repaired == []


@pytest.mark.asyncio
async def test_a_repair_of_a_source_the_build_does_not_run_is_404() -> None:
    unknown = SourceConfig(source_id="semgrep", url="https://semgrep.example", token="t", enabled=True)
    with _patch_sources([unknown]):
        resp = await _post("semgrep/remedies/unpark")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_a_repair_with_nothing_configured_is_404() -> None:
    with _patch_sources([]):
        resp = await _post(f"{STAND_IN}/remedies/unpark")
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_listing_an_unreadable_store_is_503_with_the_reason() -> None:
    with _patch_unreadable_store():
        resp = await _get(_app())

    assert resp.status_code == 503
    assert "decryption failed" in resp.json()["detail"]


@pytest.mark.asyncio
async def test_testing_against_an_unreadable_store_is_503_not_404() -> None:
    # 404 means "nothing is configured" — exactly the claim an unread store cannot support.
    with _patch_unreadable_store():
        resp = await _post(f"{STAND_IN}/test")

    assert resp.status_code == 503
    assert STAND_IN in resp.json()["detail"]
