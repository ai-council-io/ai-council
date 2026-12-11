"""Knowledge lifecycle RPCs: delete and restore an entry, move it to another branch (ADR-116), archive and
unarchive it. Each refusal of the domain leaves as a status before the audit row (ADR-148).
"""

from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ArchiveKnowledgeRequest,
    DeleteConventionRequest,
    DomainJsonResponse,
    MoveKnowledgeRequest,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.apoc_export import ApocExportTrigger
from graph_service.audit import (
    AuditEmitter,
)
from graph_service.domain import (
    anchors,
)
from graph_service.domain.knowledge import archive as knowledge_archive
from graph_service.domain.knowledge import lifecycle as knowledge_lifecycle
from graph_service.domain.knowledge.prior_state import prior_state
from graph_service.knowledge_audit import Written, mark, record
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp, _refuse
from graph_service.writer_line import refuse_unseen_write, revision_line

logger = logging.getLogger(__name__)


#: Who fixes each refusal of MoveKnowledge (ADR-116). Held complete by
#: `test_the_move_rpc_names_who_can_fix_a_refusal.py`, which derives the reasons from the
#: domain module rather than restating them here.
_MOVE_REFUSAL_STATUS: dict[str, GRPCStatus] = {
    knowledge_lifecycle.MOVE_REFUSED_NOT_FOUND: GRPCStatus.NOT_FOUND,
    knowledge_lifecycle.MOVE_REFUSED_DELETED: GRPCStatus.FAILED_PRECONDITION,
    knowledge_lifecycle.MOVE_REFUSED_NOT_AUTHOR: GRPCStatus.PERMISSION_DENIED,
    knowledge_lifecycle.MOVE_REFUSED_NO_TARGET: GRPCStatus.INVALID_ARGUMENT,
    knowledge_lifecycle.MOVE_REFUSED_NOT_HELD: GRPCStatus.FAILED_PRECONDITION,
    knowledge_lifecycle.MOVE_REFUSED_LINE_NOT_OFFERED: GRPCStatus.INVALID_ARGUMENT,
}



def _move_change(result: dict[str, Any], chosen_line: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """``(before, after)`` of a move's audit row — ``None`` when neither the placement nor the hold changed."""
    before = result.get("anchored_before") or []
    after = result.get("anchored_branches") or []
    if result.get("hold_released") is True:
        return {"branches": before, "held": True}, {"branches": after, "held": False, "chosen_line": chosen_line}
    if before == after:
        return None
    return {"branches": before}, {"branches": after}


class KnowledgeLifecycleRpcs:
    """A knowledge entry's life after it is written, over the servicer's repository."""

    _repo: Neo4jRepository
    _audit: AuditEmitter
    _apoc_export: ApocExportTrigger

    async def delete_knowledge(
        self, delete_convention_request: DeleteConventionRequest,
    ) -> DomainJsonResponse:
        req = delete_convention_request
        await refuse_unseen_write(self._repo, req, [req.fqn])
        before = await prior_state(
            self._repo, req.project_id, req.fqn, req.caller_user_id, line=revision_line(req),
        )
        result = await knowledge_lifecycle.delete_knowledge(
            self._repo, req.project_id, req.fqn,
            caller_user_id=req.caller_user_id,
            superseded_by=req.superseded_by,
            writer=revision_line(req),
        )
        _refuse(result)
        if isinstance(result, dict) and result.get("deleted"):
            await record(self._audit, "delete", Written(req.fqn, req.project_id, req.caller_user_id), before)
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def restore_knowledge(
        self, delete_convention_request: DeleteConventionRequest,
    ) -> DomainJsonResponse:
        req = delete_convention_request
        await refuse_unseen_write(self._repo, req, [req.fqn])
        result = await knowledge_lifecycle.restore_knowledge(
            self._repo, req.project_id, req.fqn,
            caller_user_id=req.caller_user_id,
            writer=revision_line(req),
        )
        _refuse(result)
        if isinstance(result, dict) and result.get("restored"):
            before, after = mark("deleted", False, title=result.get("title", ""))
            await record(self._audit, "restore", Written(req.fqn, req.project_id, req.caller_user_id), before, after)
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def move_knowledge(
        self, move_knowledge_request: MoveKnowledgeRequest,
    ) -> DomainJsonResponse:
        """Put an entry on the branches its caller's tree measured (ADR-116).

        Every refusal names a thing somebody can fix, and the status says WHO — a wrong fqn,
        a missing right, a deleted entry, no target. Falling through as UNKNOWN would hand the
        author "internal server error", the one reading that invites a retry that cannot
        succeed. Audited only when the placement actually changed: a row per call would make
        the journal claim moves that never happened.
        """
        req = move_knowledge_request
        ask = knowledge_lifecycle.MoveAsk(
            anchors=[anchors.BranchAnchor(repo_id=a.repo_id, branch=a.branch, commit_sha=a.commit_sha)
                     for a in req.anchors],
            caller_user_id=req.caller_user_id, caller_may_move_any=req.caller_may_move_any,
            chosen_line=req.chosen_line,
        )
        try:
            result = await knowledge_lifecycle.move_knowledge(self._repo, req.project_id, req.fqn, ask)
        except knowledge_lifecycle.KnowledgeMoveRefused as exc:
            raise GRPCError(_MOVE_REFUSAL_STATUS[exc.reason], str(exc)) from exc
        change = _move_change(result, req.chosen_line)
        if change is not None:
            at = Written(result.get("fqn") or req.fqn, req.project_id, req.caller_user_id)
            await record(self._audit, "move", at, *change)
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def archive_knowledge(
        self, archive_knowledge_request: ArchiveKnowledgeRequest,
    ) -> DomainJsonResponse:
        """Soft-archive an entry: reversible, body untouched, audited.

        Audited like every other state change on a knowledge entry, and separate
        from `delete` in the audit trail too — the two causes must stay
        distinguishable wherever they are recorded, not only on the node.
        """
        req = archive_knowledge_request
        await refuse_unseen_write(self._repo, req, [req.fqn])
        result = await knowledge_archive.archive_knowledge(
            self._repo, req.project_id, req.fqn,
            caller_user_id=req.caller_user_id,
            reason=req.reason,
            writer=revision_line(req),
        )
        _refuse(result)
        if isinstance(result, dict) and result.get("archived") and not result.get("already_archived"):
            before, after = mark("archived", True, archived_at=result.get("archived_at", ""), reason=req.reason)
            await record(self._audit, "archive", Written(req.fqn, req.project_id, req.caller_user_id), before, after)
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def unarchive_knowledge(
        self, delete_convention_request: DeleteConventionRequest,
    ) -> DomainJsonResponse:
        """Remove the archive stamp, restoring delivery. Never clears a deletion."""
        req = delete_convention_request
        await refuse_unseen_write(self._repo, req, [req.fqn])
        result = await knowledge_archive.unarchive_knowledge(
            self._repo, req.project_id, req.fqn,
            caller_user_id=req.caller_user_id,
            writer=revision_line(req),
        )
        _refuse(result)
        if isinstance(result, dict) and result.get("unarchived"):
            before, after = mark("archived", False)
            await record(self._audit, "unarchive", Written(req.fqn, req.project_id, req.caller_user_id), before, after)
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)
