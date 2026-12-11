"""Temporal activity: assemble canonical v1.0 export bundle (P0.3.e).

Serialisation step of the APOC on-mutation export chain. Fetches the
minimum project metadata needed for the bundle's ``source`` envelope,
injects the pre-resolved authors map, and hands byte-deterministic
canonical JSON back to the workflow.

Separating this from ``upload_export_bundle`` keeps the upload step
purely I/O against object storage — any envelope-construction bug
surfaces here, not in the bucket.
"""

from __future__ import annotations

import logging
from datetime import datetime

from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    StateServiceStub,
)
from ai_council_shared.export import (
    ExportSource,
    RawConvention,
    RawKnowledgeEntry,
    build_export_envelope,
    source_of_project,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: The exporter mode of every bundle the on-mutation backup writes, whichever activity assembles it.
# Fixed for this activity. User-facing export (P12.1) will use its own
# activity with ``mode="user_export"``.
EXPORTER_MODE = "apoc_on_mutation"


async def project_source(project_id: str) -> ExportSource:
    """The bundle's ``source`` envelope for ``project_id``, read from state-service."""
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        resp = await stub.get_project(GetProjectRequest(id=project_id))
        # Canonical URL is a P2 concept; until the forge-backed identity
        # lands, fall back to a ``local://`` URL so spec §3 (non-empty
        # canonical_url) is satisfied without misrepresenting the project.
        canonical_url = f"local://{resp.project.path}" if resp.project.path else "local://"
        return source_of_project(project_id, resp.project, canonical_url=canonical_url)
    finally:
        await close_channel_safely(channel)


@activity.defn
async def build_export_bundle(
    project_id: str,
    exported_at: datetime,
    conventions: list[RawConvention],
    knowledge_entries: list[RawKnowledgeEntry],
    authors_map: dict[str, str],
    exporter_version: str,
) -> bytes:
    """Assemble a canonical v1.0 bundle for the given subgraph snapshot.

    ``authors_map`` is pre-computed by the caller (the debouncer workflow
    calls ``resolve_authors_to_emails`` first). Empty map ⇒ emails render
    as ``""`` — matches the degradation semantics of T0.3.c.
    """
    bundle = build_export_envelope(
        source=await project_source(project_id),
        exporter_mode=EXPORTER_MODE,
        exporter_version=exporter_version,
        exported_at=exported_at,
        conventions=conventions,
        knowledge_entries=knowledge_entries,
        author_resolver=lambda _ids: authors_map,
    )
    logger.info(
        "Export bundle built: project=%s conventions=%d knowledge=%d size=%d",
        project_id,
        len(conventions),
        len(knowledge_entries),
        len(bundle),
    )
    return bundle
