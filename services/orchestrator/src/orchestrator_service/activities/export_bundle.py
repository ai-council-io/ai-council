"""Temporal activity: the on-mutation backup of a project's conventions and knowledge, in one step (ADR-023).

Reads the subgraph, resolves its authors, assembles the canonical bundle and writes it to object storage
(or the filesystem sink), and hands the workflow back only a receipt. The bundle never crosses an
activity boundary.

It did, in four steps (`export_convention_knowledge_subgraph` → `resolve_authors_to_emails` →
`build_export_bundle` → `upload_export_bundle`): the subgraph went back to the workflow as a result, into
the next activity as an input, and the bundle's bytes the same way twice. Temporal refuses a payload past
2 MiB, and the knowledge of ai_council alone is ~55 M characters (2026-12-03) — the backup could not run on
any project worth backing up (`knowledge/note/e059226cb21e4289ad48662d14b0ac97`). The four activities stay
registered only so a history recorded before the change can finish (`apoc_export_debouncer`).

What it does not do: stream. The subgraph and the bundle are held in the orchestrator's memory for the
length of the activity — for ai_council a few hundred megabytes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime

from ai_council_shared.export import build_export_envelope, collect_author_ids
from temporalio import activity

from orchestrator_service.activities.build_export_bundle import EXPORTER_MODE, project_source
from orchestrator_service.activities.export_subgraph import read_export_subgraph
from orchestrator_service.activities.resolve_authors import emails_of
from orchestrator_service.activities.upload_export import UploadResult, put_bundle

logger = logging.getLogger(__name__)

#: The whole backup's allowance: the subgraph read is the long part (a read of every entry, minutes on the
#: largest project), then the bundle and the upload. One constant for the activity's `start_to_close` and the
#: graph stub's deadline (`deadline_for_budget`), so the two cannot drift.
EXPORT_BUNDLE_BUDGET_S = 600


@dataclass(frozen=True)
class ExportedBundle:
    """What one backup wrote: how much, and where. ``upload`` is ``None`` when the project had nothing."""

    conventions: int
    knowledge_entries: int
    upload: UploadResult | None = None


@activity.defn
async def export_project_bundle(project_id: str, exported_at: datetime, exporter_version: str) -> ExportedBundle:
    """Back up ``project_id``'s conventions and knowledge as one canonical bundle, written where configured.

    Failures propagate so Temporal retries the whole backup: a partial snapshot is not a backup. Author
    emails are the one best-effort part — an unreachable state-service leaves them empty (§4.authors).
    """
    subgraph = await read_export_subgraph(project_id, budget_s=EXPORT_BUNDLE_BUDGET_S)
    conventions, entries = subgraph.conventions, subgraph.knowledge_entries
    if not conventions and not entries:
        return ExportedBundle(conventions=0, knowledge_entries=0)
    authors = await emails_of(collect_author_ids(conventions, entries))
    bundle = build_export_envelope(
        source=await project_source(project_id),
        exporter_mode=EXPORTER_MODE,
        exporter_version=exporter_version,
        exported_at=exported_at,
        conventions=conventions,
        knowledge_entries=entries,
        author_resolver=lambda _ids: authors,
    )
    upload = await put_bundle(project_id, bundle, exported_at.strftime("%Y-%m-%dT%H:%M:%SZ"))
    return ExportedBundle(conventions=len(conventions), knowledge_entries=len(entries), upload=upload)
