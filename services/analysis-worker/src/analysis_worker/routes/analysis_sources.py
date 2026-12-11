"""External analysis-source connections: non-secret view + live connection test
(ADR-040 phase 4).

The connection's encrypted token is a write-only secret (mirrors the admin
``system_config`` surface), but the rest of the connection — ``url``,
``edition``, ``scan_self`` — are plain settings the admin UI must re-display
after a reload. The admin form has no way to read those back from the
write-only ``system_config`` list (it only gets key metadata), so the
``scan_self`` toggle always rendered reset. This endpoint exposes ONLY those
non-secret fields; the token is never serialized.

``POST /analysis-source-connections/{source_id}/test`` answers the one question
the form could not: is the configured instance actually usable RIGHT NOW? A
SonarQube stuck in ``DB_MIGRATION_NEEDED`` after an upgrade looks healthy
(process up, URL reachable) yet 404s every scanner and pull call — the admin now
sees that before a scan burns 20 minutes proving it.

``POST .../remedies/{remedy_id}`` closes the last gap in that chain. Some of
those verdicts name a repair AI Council can perform itself (the DB migration);
printing the recipe and sending the admin to another server's setup page to type
it was the product knowing both the diagnosis and the cure and applying neither.
Which repairs exist is decided by the source, not here — its row in the
build's source table names them (``ExternalSource.remedies``).

Source-first (ADR-040): generic over providers via
:func:`resolve_analysis_sources` and the build's source table, which ``main``
installs on the app (:func:`install_sources`); an app built without it fails on
the first request rather than answering for no sources. Lives in analysis-worker
because that is the service that owns the source-first domain (and already reads
these connections); the api-gateway is a thin proxy in front of it.
"""
from __future__ import annotations

import logging
from typing import Annotated

import httpx
from ai_council_plugins.providers import Remedy, ServerStatus
from ai_council_plugins.providers.connection import SourceConfig
from ai_council_plugins.providers.connection_store import (
    ConnectionStoreUnavailableError,
)
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi import status as http_status
from pydantic import BaseModel

from analysis_worker.activities.external_analysis import resolve_analysis_sources
from analysis_worker.external_source_table import ExternalSource, SourceTable

logger = logging.getLogger(__name__)

router = APIRouter()


def install_sources(app: FastAPI, sources: SourceTable) -> None:
    """Give the app the build's source table, which every route here reads."""
    app.state.external_sources = sources


def _installed_sources(request: Request) -> SourceTable:
    return request.app.state.external_sources


Sources = Annotated[SourceTable, Depends(_installed_sources)]


class SourceConnection(BaseModel):
    """Non-secret fields of one configured external-source connection."""

    source_id: str
    url: str
    edition: str
    scan_self: bool


class BundledSource(BaseModel):
    """An analyzer this stack ships, and the address the services reach it on."""

    source_id: str
    url: str


class SourceConnectionsResponse(BaseModel):
    """All configured external-source connections (token-free).

    ``bundled`` names the analyzers the deployed stack ships (today: SonarQube
    from its compose overlay). It lets a reader tell "nothing is
    configured, and nothing was meant to be" from "the bundled SonarQube has no
    connection" — the second is a broken install, not an opt-out (ADR-094).
    """

    connections: list[SourceConnection]
    bundled: list[BundledSource] = []


class SourceConnectionTest(BaseModel):
    """Live health of one configured external-source instance (token-free).

    ``operational`` is the only field a caller must branch on; ``message`` is the
    ready-to-render explanation (empty when operational). ``remedy``, when
    present, is the repair the caller may offer as a button — its ``label`` is
    also the wording ``message`` uses, so the two always agree.
    """

    source_id: str
    status: str
    operational: bool
    version: str
    message: str
    remedy: Remedy | None = None


class SourceRemedyResult(SourceConnectionTest):
    """What a repair did, plus the server's state after it.

    Extends the test verdict rather than inventing a second shape: the caller
    that renders "what do we know about this server now" wants one code path,
    and after a repair the answer comes from a FRESH probe — never from the
    repair's own optimism. ``applied`` is about the request (did the server take
    the work on), never about the outcome.
    """

    remedy_id: str
    applied: bool
    detail: str


@router.get(
    "/analysis-source-connections",
    response_model=SourceConnectionsResponse,
)
async def list_source_connections(sources: Sources) -> SourceConnectionsResponse:
    """Return the non-secret fields of every configured external-source connection.

    The encrypted ``token`` is NEVER included — it stays write-only, exactly as
    the admin ``system_config`` surface intends. Only ``url`` / ``edition`` /
    ``scan_self`` are surfaced so the admin form can re-hydrate across reloads.
    """
    configs = await _resolve_or_503(sources)
    return SourceConnectionsResponse(
        bundled=[BundledSource(source_id=s, url=url) for s, url in sources.bundled().items()],
        connections=[
            SourceConnection(
                source_id=cfg.source_id,
                url=cfg.url or "",
                edition=cfg.edition or "",
                scan_self=cfg.scan_self,
            )
            for cfg in configs
        ],
    )


async def _resolve_or_503(sources: SourceTable) -> list[SourceConfig]:
    """Resolved connections, or 503 when the store could not be READ.

    Never an empty list on a failed read: the admin page would then offer to
    connect a source that may well be connected, and the provisioner would write
    over it.
    """
    try:
        return await resolve_analysis_sources(sources)
    except ConnectionStoreUnavailableError as exc:
        logger.warning("analysis-source connections unreadable: %s", exc)
        raise HTTPException(
            status_code=http_status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc),
        ) from exc


async def _source_token(source_id: str, sources: SourceTable) -> str | None:
    """The configured token for ``source_id``, or None when it has none."""
    configs = await _resolve_or_503(sources)
    cfg = next((s for s in configs if s.source_id == source_id), None)
    return cfg.token if cfg else None


async def _probe_configured_source(source_id: str, sources: SourceTable) -> tuple[str, ServerStatus]:
    """Ask the configured instance of ``source_id`` how it is. 404 if there is none.

    Returns its URL alongside the verdict so a caller acting on that verdict uses
    the very instance that was judged — re-resolving would leave a window in
    which a repair lands on a connection nobody probed.

    The 404 is structural — nothing is configured, or this build does not run the
    source — never a verdict about a server we did reach. 503 when the stored
    connection could not be read at all.
    """
    configs = await _resolve_or_503(sources)
    cfg = next((s for s in configs if s.source_id == source_id), None)
    row = sources.get(source_id)
    if cfg is None or not cfg.url or row is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"No testable connection configured for source '{source_id}'",
        )

    # The probe applies its own deadline per request, so the client needs no
    # timeout tuning here — one source of truth.
    # The token goes to the PROBE and no further: it is what makes the verdict
    # mean "a scan would work" instead of "something answers on that port", and
    # it is stripped from every response this service returns.
    async with httpx.AsyncClient() as http:
        return cfg.url, await row.probe(cfg.url, http=http, token=cfg.token)


@router.post(
    "/analysis-source-connections/{source_id}/test",
    response_model=SourceConnectionTest,
)
async def test_source_connection(source_id: str, sources: Sources) -> SourceConnectionTest:
    """Probe the configured instance of ``source_id`` and report whether it is usable.

    404 when nothing is configured for ``source_id`` (or the provider has no
    probe). Otherwise ALWAYS 200 — a dead server is a fact about the server, not
    an error of this endpoint, and the caller renders ``message`` verbatim. The
    connection's token never leaves the service.
    """
    _url, result = await _probe_configured_source(source_id, sources)
    logger.info(
        "connection test for %s: status=%s operational=%s",
        source_id, result.status, result.operational)
    return SourceConnectionTest(
        source_id=source_id,
        status=result.status,
        operational=result.operational,
        version=result.version,
        message=result.message,
        remedy=result.remedy,
    )


@router.post(
    "/analysis-source-connections/{source_id}/remedies/{remedy_id}",
    response_model=SourceRemedyResult,
)
async def apply_source_remedy(source_id: str, remedy_id: str, sources: Sources) -> SourceRemedyResult:
    """Run the repair ``remedy_id`` against the configured instance of ``source_id``.

    The server is probed FIRST and the repair runs only while that fresh verdict
    still offers this exact remedy: the button must fix what we diagnose now, not
    what a page rendered ten minutes ago. If it no longer applies (someone else
    already migrated, the server moved on), that is 200 with ``applied: false``
    and the current verdict — a fact about the server, not an error of this
    endpoint, exactly as for the test above.

    404 stays structural: no connection, no repairs for this provider, or an id
    the provider does not have.
    """
    row: ExternalSource | None = sources.get(source_id)
    runner = row.remedies.get(remedy_id) if row is not None else None
    if row is None or runner is None:
        raise HTTPException(
            status_code=http_status.HTTP_404_NOT_FOUND,
            detail=f"Source '{source_id}' has no remedy '{remedy_id}'",
        )

    url, before = await _probe_configured_source(source_id, sources)
    if before.remedy is None or before.remedy.id != remedy_id:
        logger.info(
            "remedy %s for %s skipped: status=%s no longer offers it",
            remedy_id, source_id, before.status)
        return SourceRemedyResult(
            source_id=source_id, status=before.status,
            operational=before.operational, version=before.version,
            message=before.message, remedy=before.remedy,
            remedy_id=remedy_id, applied=False,
            detail=(
                f"Nothing to do: the server now reports {before.status}, which "
                f"the '{remedy_id}' repair does not apply to."
            ),
        )

    async with httpx.AsyncClient() as http:
        outcome = await runner(url, http=http)
        # The repair reports only that the work was accepted. What the SERVER is
        # now comes from asking it again — a repair that reported its own success
        # would be the swallowed-failure habit wearing a new hat.
        after = await row.probe(url, http=http, token=await _source_token(source_id, sources))
    logger.info(
        "remedy %s for %s: applied=%s status=%s -> %s",
        remedy_id, source_id, outcome.applied, before.status, after.status)
    return SourceRemedyResult(
        source_id=source_id, status=after.status, operational=after.operational,
        version=after.version, message=after.message, remedy=after.remedy,
        remedy_id=remedy_id, applied=outcome.applied, detail=outcome.detail,
    )
