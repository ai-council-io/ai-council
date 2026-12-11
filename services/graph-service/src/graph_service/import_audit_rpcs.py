"""The audit row and export trigger of a knowledge or convention import, shared by both import
RPCs (RF-D1: a method two areas call lives in a mixin both inherit).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from ai_council_proto.ai_council.graph.v1 import (
    ImportConventionResponse,
    ImportKnowledgeResponse,
)

from graph_service.apoc_export import ApocExportTrigger
from graph_service.audit import (
    AuditEmitter,
)
from graph_service.domain.knowledge.prior_state import WRITTEN_OVER
from graph_service.repository import Neo4jRepository

_Receipt = TypeVar("_Receipt", ImportKnowledgeResponse, ImportConventionResponse)


def _import_receipt(response_type: type[_Receipt], result: Mapping[str, Any]) -> _Receipt:
    """What an import call did with one entry — where it landed, what happened, what it bound.

    One builder for both kinds, so a field the domain reports cannot reach the wire for one kind
    and be dropped for the other.
    """
    receipt = response_type(
        final_fqn=result["final_fqn"],
        was_renamed=result["was_renamed"],
        suffix_hash=result["suffix_hash"],
        was_overwritten=result.get("was_overwritten", False),
        was_adopted=result.get("was_adopted", False),
        was_unchanged=result.get("was_unchanged", False),
        relinked=bool(result.get("relinked", False)),
        link_count=int(result.get("link_count", 0)),
        link_error=str(result.get("link_error", "")),
    )
    # Only knowledge cites files; a rule has no citation to report.
    if isinstance(receipt, ImportKnowledgeResponse):
        receipt.cited_link_count = int(result.get("cited_link_count", 0))
        receipt.revisions_written = int(result.get("revisions_written", 0))
        receipt.revisions_not_replayed = int(result.get("revisions_not_replayed", 0))
        receipt.revisions_unplaced = int(result.get("revisions_unplaced", 0))
    return receipt


class ImportAuditRpcs:
    """Records an import in the audit log and triggers the export, once per import."""

    _repo: Neo4jRepository
    _audit: AuditEmitter
    _apoc_export: ApocExportTrigger

    async def _emit_import_audit(
        self,
        *,
        entity_type: str,
        req_project_id: str,
        source_fqn: str,
        exported_at: str,
        actor_id: str,
        result: dict[str, Any],
    ) -> None:
        """Audit + backup-trigger for one landed import entry.

        A ``was_unchanged`` import wrote nothing: the entry was already there,
        from this same source, with every imported property equal.  Emitting an
        audit record and firing the APOC backup for it would fill the log with
        no-ops on every replay import (and re-dump the whole project graph),
        so both are skipped — audit is a log of mutations, and there was none.
        This mirrors the retirement pass, which only audits when a state
        actually flips.
        """
        if result.get("was_unchanged"):
            return
        await self._audit.emit(
            entity_type=entity_type,
            entity_id=result["final_fqn"],
            action="import",
            actor_id=actor_id,
            project_id=req_project_id,
            payload_before=result.get(WRITTEN_OVER),
            payload_after={
                "source_fqn": source_fqn,
                "source_exported_at": exported_at,
                "final_fqn": result["final_fqn"],
                "was_renamed": result["was_renamed"],
                "was_overwritten": result.get("was_overwritten", False),
                "was_adopted": result.get("was_adopted", False),
                "suffix_hash": result["suffix_hash"],
            },
        )
        await self._apoc_export.trigger(project_id=req_project_id)
