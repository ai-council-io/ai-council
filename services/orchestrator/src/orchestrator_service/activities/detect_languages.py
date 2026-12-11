"""Detect a project's languages from its source tree and persist them (ADR-040).

Forge-origin projects are created with an empty ``projects.languages`` list —
the creator (api-gateway) does not yet know the languages, and nothing later
back-fills the column. That blind spot breaks every language-dependent
decision, most importantly the plan of an external source that scans the code
itself (its row's ``plan_scan`` is told the project's languages): a C#/Java/C++
project with empty ``languages`` is planned as a source-text scan, which EXCLUDES
exactly those build-required languages — so the scan analyses nothing and the
quality view stays empty.

This activity walks the already-cloned tree with the shared
``detect_languages`` (the same detector the parser and analysis pipeline use),
then writes the result back via ``state-service.SetProjectLanguages``. Run
right after the clone/parse step and BEFORE the external-sources step so the
same analysis run routes the scan correctly. Gated by the workflow on an empty
``languages`` input so an explicit operator-set language list is never
overwritten.

Best-effort by contract: a tree that yields no supported language returns ``[]``
and persists nothing (a docs-only repo legitimately has no scan language). The
``SetProjectLanguages`` round-trip raises on a state-service outage so Temporal
retries it; a benign ``updated=False`` (project deleted mid-run) is logged, not
raised.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_proto.ai_council.state.v1 import (
    SetProjectLanguagesRequest,
    StateServiceStub,
)
from ai_council_shared.file_discovery import detect_languages
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)


@dataclass
class DetectLanguagesResult:
    """Outcome of one detect-and-persist round-trip.

    ``languages`` is the detected set (empty when the tree has no supported
    source language). ``persisted`` is True iff the row was updated; False
    covers both "nothing to persist" (empty detection) and the race where the
    project was deleted between detection and the write.
    """

    languages: list[str] = field(default_factory=list)
    persisted: bool = False


@activity.defn
async def detect_and_persist_languages(
    project_id: str,
    project_path: str,
) -> DetectLanguagesResult:
    """Detect languages under ``project_path`` and stamp ``projects.languages``."""
    if not project_id:
        raise ValueError("project_id is required")
    if not project_path:
        raise ValueError("project_path is required")

    languages = detect_languages(Path(project_path))
    if not languages:
        # Docs-only / unsupported tree — leave the column as-is (empty). Not an
        # error: the scan step then finds no language and skips, which is right.
        logger.info(
            "No supported languages detected for project %s under %s — "
            "leaving languages unset",
            project_id, project_path,
        )
        return DetectLanguagesResult(languages=[], persisted=False)

    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.set_project_languages(
            SetProjectLanguagesRequest(
                project_id=project_id,
                languages=languages,
            ),
        )
    finally:
        await close_channel_safely(channel)

    if not resp.updated:
        # Benign — project deleted between detection and persist.
        logger.warning(
            "detect_and_persist_languages: project %s not found in state-service",
            project_id,
        )
    else:
        logger.info(
            "Persisted detected languages for project %s: %s",
            project_id, languages,
        )
    return DetectLanguagesResult(languages=languages, persisted=bool(resp.updated))
