"""Knowledge write RPCs: create, import, update and merge an entry, approve a draft, record where an entry came
from and what it was written against, declare a supersession, and clear or discard drafts. A refusal of the
domain leaves as a status before any audit row or export trigger (ADR-148).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ClearDraftsRequest,
    CreateKnowledgeRequest,
    DeclareSupersessionRequest,
    DiscardTaskKnowledgeRequest,
    DomainJsonResponse,
    ImportKnowledgeRequest,
    ImportKnowledgeResponse,
    MergeKnowledgeRequest,
    ProjectEntityRequest,
    ProjectRequest,
    RecordKnowledgeProvenanceRequest,
    RecordKnowledgeTreeRequest,
    UpdateKnowledgeRequest,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service import knowledge_audit
from graph_service.config import settings
from graph_service.diagram_validation import (
    DiagramValidator,
    InvalidDiagramError,
)
from graph_service.domain import (
    anchors,
    conventions,
    decision_options,
    supersessions,
    uncommitted,
)
from graph_service.domain import repo_roots as repository_roots
from graph_service.domain.anchors import IncomingAnchor
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge import draft_entries as knowledge_draft_entries
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import imports as knowledge_imports
from graph_service.domain.knowledge import merge as knowledge_merge
from graph_service.domain.knowledge import provenance_links as knowledge_provenance_links
from graph_service.domain.knowledge import revalidation as knowledge_revalidation
from graph_service.domain.knowledge.prior_state import prior_state
from graph_service.domain.knowledge.rows import TitleRoad
from graph_service.domain.provenance import BASIS_CITED, BASIS_SESSION_WINDOW
from graph_service.import_audit_rpcs import ImportAuditRpcs, _import_receipt
from graph_service.knowledge_audit import Written
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp, _refuse, _refuse_without_project
from graph_service.writer_line import refuse_unseen_write, revision_line, title_search

logger = logging.getLogger(__name__)


async def _citation(
    project_id: str, cited_files: list[Any] | None, *, basis: str = BASIS_CITED,
) -> knowledge_entries.Citation:
    """A request's cited files, with the repository roots their paths are read against.

    ``None`` stays ``None`` — "nobody said" is not "cites nothing" (`knowledge.entries.Citation`). The
    roots are asked only when a file is cited, so an entry written without a citation costs no
    state-service call; a failed lookup answers ``()``, and the resolver's suffix fallback still
    finds a repository-relative path.
    """
    if not cited_files:
        return knowledge_entries.Citation(cited_files, basis=basis)
    paths = [str(path) for path in cited_files]
    roots = await repository_roots.repo_roots(settings.state_service_host, project_id)
    return knowledge_entries.Citation(paths, roots, basis=basis)


def _incoming_anchors(branches: Sequence[Any]) -> list[IncomingAnchor]:
    """Where an imported entry lived (ADR-061), as the domain places an anchor.

    ``is_default`` / ``status`` describe the SOURCE project's branch graph and are the export
    policy's business, not the anchor's — the domain places an anchor, it does not re-derive the
    source's topology.
    """
    return [
        IncomingAnchor(
            name=b.name, repo_id=b.repo_id, incarnation=b.incarnation or "1",
            commit_sha=b.commit_sha, anchor_state=b.anchor_state, task_id=b.task_id,
        )
        for b in branches
        if b.name
    ]


async def _after_import(
    repo: Neo4jRepository, req: ImportKnowledgeRequest, result: dict[str, Any], patterns: list[str],
) -> None:
    """What an imported entry gets once its node is written, both read against THIS project's repositories: the
    edges to the files its source said it rests on, and the revisions the bundle carried with it (BR-4.3d-2)."""
    citation = await _citation(req.project_id, knowledge_imports.carried_citation(req.carried_state))
    result.update(await knowledge_imports.link_imported_citation(
        repo, req.project_id, result, citation, req.carried_state,
    ))
    roots = await _revision_roots(req.project_id, req.revisions)
    result.update(await knowledge_imports.replay_imported_revisions(
        repo, req.project_id, result,
        knowledge_imports.CarriedRevisions(
            entry_type=req.entry_type or "note", affected_patterns=tuple(patterns),
            revisions=tuple(_incoming_revisions(req.revisions, roots)),
            same_project=req.source_fqn.split("::", 1)[0] == req.project_id,
        ),
    ))


async def _revision_roots(project_id: str, revisions: Sequence[Any]) -> tuple[str, ...]:
    """The repository roots the imported revisions' cited files are read against — asked only when one cites a file,
    as `_citation` asks for an entry's."""
    if not any(r.provenance_files for r in revisions):
        return ()
    return tuple(await repository_roots.repo_roots(settings.state_service_host, project_id))


def _incoming_revisions(
    revisions: Sequence[Any], repo_roots: Sequence[str],
) -> list[knowledge_imports.IncomingRevision]:
    """The revisions an imported entry carried (BR-4.3d-2), as the domain writes them; each one's anchors as the
    entry's are read (`_incoming_anchors`)."""
    return [
        knowledge_imports.IncomingRevision(
            branches=tuple(_incoming_anchors(r.branches)), based_on=tuple(r.based_on), title=r.title,
            content=r.content, fmt=r.format or "markdown", tags=tuple(r.tags), author_ids=tuple(r.author_ids),
            tombstone=r.tombstone, provenance_source=r.provenance_source,
            citation=knowledge_entries.Citation(list(r.provenance_files), repo_roots, basis=r.provenance_basis)
            if r.provenance_files else knowledge_entries.Citation(),
        )
        for r in revisions
    ]



class KnowledgeWriteRpcs(ImportAuditRpcs):
    """A project's knowledge entries as writers change them, over the servicer's repository."""

    _repo: Neo4jRepository
    _validator: DiagramValidator

    async def create_knowledge(
        self, create_knowledge_request: CreateKnowledgeRequest,
    ) -> DomainJsonResponse:
        req = create_knowledge_request
        _refuse_without_project(req.project_id, "CreateKnowledge")
        tags = json.loads(req.tags) if req.tags else None
        patterns = json.loads(req.affected_patterns) if req.affected_patterns else None
        author_ids = json.loads(req.author_ids) if req.author_ids else None
        # AM-10.1: a JSON array, tolerated as absent. A malformed value must not fail the
        # write — provenance is metadata about knowledge, and losing the knowledge to
        # protect the metadata is the wrong thing to lose.
        try:
            cited_files = json.loads(req.cited_files) if req.cited_files else None
        except (ValueError, TypeError):
            logger.warning("Ignoring malformed cited_files on create_knowledge")
            cited_files = None
        # AM-9.3: same principle as `cited_files` above, applied deliberately rather than by
        # habit. The domain parser REFUSES a malformed rationale so a programmatic caller
        # learns; here the entry must survive, because the decision prose is in the body and
        # losing the whole entry to protect its structured rationale loses more than it saves.
        # Not silent, though: the reason travels back in the response so the author sees that
        # their rationale did not land.
        rationale = None
        rationale_warning = ""
        try:
            rationale = decision_options.parse_rationale_payload(
                req.decision_options, at=datetime.now(UTC).isoformat(),
            )
        except decision_options.RationaleError as exc:
            rationale_warning = str(exc)
            logger.warning("Rejecting rationale on create_knowledge: %s", exc)
        if not isinstance(cited_files, list):
            cited_files = None
        try:
            result = await knowledge_entries.create_knowledge(
                self._repo, req.project_id,
                entry_type=req.type or "note",
                title=req.title,
                content=req.content,
                fmt=req.format or "markdown",
                tags=tags,
                affected_patterns=patterns,
                author_ids=author_ids,
                is_draft=req.is_draft == "true",
                draft_owner_id=req.draft_owner_id,
                # HK-7.31: the title road is an edit, and carries the same compare-and-set as the edit
                # road — both terms travel together because the size ratchet refuses a new keyword.
                upsert_by_title=TitleRoad(
                    # Not `bool(...)`: `title_search` answers with the writer's line (BR-1.3) while the
                    # rule is on, and collapsing it to a bool makes the search span every branch.
                    search=title_search(req, upsert_by_title=req.upsert_by_title),
                    expected=req.expected_content_hash,
                ),
                validator=self._validator,
                # AM-6.1 / AM-10.1. `provenance_source` empty means the caller did not
                # say, and "session" is true of every writer that predates the field.
                # HK-D25: `held_reason` comes from Council's own writer rule, never from a tool argument.
                layer=_entry_layer(req),
                provenance_source=req.provenance_source or "session",
                citation=await _citation(req.project_id, cited_files),
                work_ref=req.provenance_work_ref,
                applies_when=req.applies_when,
                rationale=rationale,
                # Empty list means "the caller knows nothing about branches" —
                # the domain then falls back to the project's default branches,
                # which is exactly where an entry is visible today. There is no
                # way to say "deliberately no branch" and there should not be:
                # an unanchored entry answers nobody.
                anchors=[
                    anchors.BranchAnchor(
                        repo_id=a.repo_id,
                        branch=a.branch,
                        commit_sha=a.commit_sha,
                    )
                    for a in req.anchors
                ] or None,
            )
        except InvalidDiagramError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, exc.report) from exc
        _refuse(result)
        if isinstance(result, dict):
            await knowledge_audit.record_store(self._audit, req.project_id, (author_ids or [""])[0], result)
            await self._apoc_export.trigger(project_id=req.project_id)
        if rationale_warning and isinstance(result, dict):
            # The entry landed; its rationale did not. Saying so is the whole point of not
            # failing the write — a dropped rationale nobody is told about is discovered
            # months later, when the graph cannot answer a question the author believes
            # they answered.
            result["rationale_warning"] = rationale_warning
        return _json_resp(result)

    async def import_knowledge(
        self,
        import_knowledge_request: ImportKnowledgeRequest,
    ) -> ImportKnowledgeResponse:
        """Rename-on-conflict knowledge import (T12.2.c.0).

        Mirrors ``import_convention``.  ``carried_state`` replays how the entry
        stood in the source (soft delete, draft ownership, provisional deadline,
        archive stamps, provenance) and ``branches`` re-places it where it lived
        (ADR-061) instead of flattening every branch onto the target's defaults.
        """
        req = import_knowledge_request
        _refuse_without_project(req.project_id, "ImportKnowledge")
        tags = json.loads(req.tags) if req.tags else []
        patterns = json.loads(req.affected_patterns) if req.affected_patterns else []
        author_ids = json.loads(req.author_ids) if req.author_ids else []
        before = await prior_state(self._repo, req.project_id, req.target_fqn)
        # An undeclared `carried_state` key is something the CALLER can fix, so
        # it must not reach the generic 500 branch. The domain refuses it rather
        # than dropping it silently (that would be the same field-loss defect one
        # level down), and the caller is told which key it was.
        try:
            result = await knowledge_imports.import_knowledge(
                self._repo,
                project_id=req.project_id,
                target_fqn=req.target_fqn,
                source_fqn=req.source_fqn,
                entry_type=req.entry_type or "note",
                title=req.title,
                content=req.content,
                fmt=req.format or "markdown",
                tags=tags,
                affected_patterns=patterns,
                author_ids=author_ids,
                carried_state=dict(req.carried_state),
                branches=_incoming_anchors(req.branches),
                on_conflict=req.on_conflict or "rename",
            )

        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        await _after_import(self._repo, req, result, patterns)
        knowledge_audit.keep_written_over(result, before)
        await self._emit_import_audit(
            entity_type="knowledge",
            req_project_id=req.project_id,
            source_fqn=req.source_fqn,
            exported_at=req.exported_at,
            actor_id=(author_ids[0] if author_ids else ""),
            result=result,
        )
        return _import_receipt(ImportKnowledgeResponse, result)

    async def discard_task_knowledge(
        self,
        discard_task_knowledge_request: DiscardTaskKnowledgeRequest,
    ) -> DomainJsonResponse:
        """Drop what a deleted task never committed (ADR-061 §4)."""
        req = discard_task_knowledge_request
        if not req.task_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "task_id is required")
        discarded = await anchors.discard_task_knowledge(self._repo, req.task_id)
        if discarded:
            logger.info(
                "discarded %d uncommitted knowledge entries of task %s",
                discarded, req.task_id,
            )
        return _json_resp({"discarded": discarded})

    async def revalidate_knowledge(
        self, project_request: ProjectRequest,
    ) -> DomainJsonResponse:
        """Re-check and repair every diagram-bearing body in the project (ADR-054)."""
        return _json_resp(await knowledge_revalidation.revalidate_knowledge(
            self._repo, project_request.project_id, validator=self._validator,
        ))

    async def update_knowledge(
        self, update_knowledge_request: UpdateKnowledgeRequest,
    ) -> DomainJsonResponse:
        req = update_knowledge_request
        tags = json.loads(req.tags) if req.tags else None
        patterns = json.loads(req.affected_patterns) if req.affected_patterns else None
        author_ids = json.loads(req.author_ids) if req.author_ids else None
        caller_uid = author_ids[0] if author_ids else ""
        await refuse_unseen_write(self._repo, req, [req.fqn])
        before = await prior_state(self._repo, req.project_id, req.fqn, caller_uid, line=revision_line(req))
        try:
            result = await knowledge_entries.update_knowledge(
                self._repo, req.project_id, req.fqn,
                title=req.title or None,
                content=req.content or None,
                fmt=req.format or None,
                tags=tags,
                affected_patterns=patterns,
                author_ids=author_ids,
                validator=self._validator,
                # HK-7.31: the caller's own read (the only proof it read the entry) and the version this
                # call's read composed the body over (the compare-and-set, which never promotes).
                expected_content_hash=knowledge_entries.PriorRead(
                    expected=req.expected_content_hash, composed=req.composed_over_hash,
                ) if req.composed_over_hash else req.expected_content_hash,
                writer=revision_line(req),
            )
        except InvalidDiagramError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, exc.report) from exc
        _refuse(result)
        if isinstance(result, dict):
            await knowledge_audit.record(
                self._audit, "update", Written(req.fqn, req.project_id, caller_uid), before, result,
            )
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def record_knowledge_provenance(
        self, record_knowledge_provenance_request: RecordKnowledgeProvenanceRequest,
    ) -> DomainJsonResponse:
        """Record the files an existing entry rests on (AM-10.1).

        Separate from `update_knowledge` on purpose: provenance is excluded from
        `knowledge_content_hash` (ADR-053), so a metadata write must not travel the path that
        can change an entry's identity.
        """
        req = record_knowledge_provenance_request
        try:
            cited = json.loads(req.cited_files) if req.cited_files else []
        except (TypeError, ValueError):
            logger.warning("Ignoring malformed cited_files on record_knowledge_provenance")
            cited = []
        if not isinstance(cited, list):
            cited = []
        result = await knowledge_provenance_links.record_knowledge_provenance(
            self._repo,
            req.project_id,
            req.fqn,
            # Empty is a window: until the field existed the knowledge-provenance hook was this
            # RPC's only caller, and what it sends is the files its session touched.
            citation=await _citation(req.project_id, cited, basis=req.basis or BASIS_SESSION_WINDOW),
            source=req.provenance_source or "session",
            only_if_absent=req.only_if_absent,
        )
        _refuse(result)
        if result.get("recorded"):
            at = Written(result["fqn"], req.project_id)
            await knowledge_audit.record(self._audit, "provenance", at, after=result)
        return _json_resp(result)

    async def record_knowledge_tree(
        self, record_knowledge_tree_request: RecordKnowledgeTreeRequest,
    ) -> DomainJsonResponse:
        """Keep, on each text one write produced, what its writer's tree held (R-KR-55).

        A text is an entry, or the revision an edit from another line wrote — the hook names the address the
        write answered with (``<entry>@<n>``, BR-4.3b-2), so no writer's line is measured again here. The answer
        names the texts it recorded and the ones it did not find in this project — a hook reading its own write
        back gets no silent success for an address it mistyped.
        """
        req = record_knowledge_tree_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        fqns = list(dict.fromkeys(f for f in req.fqns if f))
        if not fqns or len(fqns) > uncommitted.MAX_ENTRIES_PER_READING:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                f"a reading names 1 to {uncommitted.MAX_ENTRIES_PER_READING} entries, got {len(fqns)}",
            )
        try:
            payload = json.loads(req.tree_json or "{}")
            if not isinstance(payload, dict):
                raise ValueError("tree_json must be a JSON object")
            tree = uncommitted.TreeState.from_payload(payload)
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        roots = await repository_roots.repo_roots(settings.state_service_host, req.project_id)
        recorded: list[str] = []
        missing: list[str] = []
        for fqn in fqns:
            full = fqn if "::" in fqn else f"{req.project_id}::{fqn}"
            found = await uncommitted.record_written_over(
                self._repo, project_id=req.project_id, entry_fqn=full, tree=tree, repo_roots=roots,
            )
            (recorded if found else missing).append(full)
        await uncommitted.record_written_ahead(self._repo, req.project_id, recorded, tree)
        return _json_resp({"state": tree.state, "recorded": recorded, "not_found": missing})

    async def merge_knowledge(
        self, merge_knowledge_request: MergeKnowledgeRequest,
    ) -> DomainJsonResponse:
        req = merge_knowledge_request
        merged_tags = json.loads(req.merged_tags) if req.merged_tags else None
        merged_patterns = json.loads(req.merged_patterns) if req.merged_patterns else None
        author_ids = json.loads(req.author_ids) if req.author_ids else None
        caller_uid = author_ids[0] if author_ids else ""
        await refuse_unseen_write(self._repo, req, [req.target_fqn, *req.source_fqns])
        before = await prior_state(
            self._repo, req.project_id, req.target_fqn, caller_uid, line=revision_line(req),
        )
        try:
            result = await knowledge_merge.merge_knowledge(
                self._repo,
                req.project_id,
                req.target_fqn,
                list(req.source_fqns),
                req.merged_content,
                merged_title=req.merged_title or None,
                merged_tags=merged_tags,
                merged_patterns=merged_patterns,
                author_ids=author_ids,
                validator=self._validator,
                expected_content_hash=req.expected_content_hash,
                writer=revision_line(req),
            )
        except InvalidDiagramError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, exc.report) from exc
        _refuse(result)
        if isinstance(result, dict):
            merged = {"target": req.target_fqn, "sources": list(req.source_fqns), "result": result}
            await knowledge_audit.record(
                self._audit, "merge", Written(req.target_fqn, req.project_id, caller_uid), before, merged,
            )
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def declare_supersession(
        self, declare_supersession_request: DeclareSupersessionRequest,
    ) -> DomainJsonResponse:
        """An author states that one entry replaced another (AF-241).

        The refusals live in the domain, not here and not in the gateway: they are
        statements about what a supersession IS (two live entries, not the same one,
        with a reason), and a caller that reached this method by another route must
        meet them too.
        """
        req = declare_supersession_request
        await refuse_unseen_write(self._repo, req, [req.superseded_fqn, req.superseded_by_fqn])
        try:
            result = await supersessions.declare_supersession(
                self._repo,
                req.project_id,
                req.superseded_fqn,
                req.superseded_by_fqn,
                req.reason,
                req.declared_at,
                writer=revision_line(req),
            )
        except ValueError as exc:
            # Every refusal this domain raises names a thing the CALLER can fix — the
            # wrong fqn, the same entry twice, a missing reason. Letting it fall through
            # as a generic failure would replace that sentence with "Internal server
            # error" and leave the author guessing which half was wrong.
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        _refuse(result)
        if result["declared"]:
            at = Written(result["superseded_fqn"], req.project_id)
            await knowledge_audit.record(self._audit, "supersede", at, after=result)
        return _json_resp(result)

    async def approve_knowledge(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        await refuse_unseen_write(self._repo, request, [request.fqn])
        result = await knowledge_draft_entries.approve_knowledge(
            self._repo, request.project_id, request.fqn,
            caller_user_id=request.caller_user_id,
            writer=revision_line(request),
        )
        _refuse(result)
        if isinstance(result, dict) and result.get("approved"):
            before, after = knowledge_audit.mark("draft", False, title=result.get("title", ""))
            at = Written(request.fqn, request.project_id, request.caller_user_id)
            await knowledge_audit.record(self._audit, "approve", at, before, after)
            await self._apoc_export.trigger(project_id=request.project_id)
        return _json_resp(result)

    async def clear_all_drafts(
        self, clear_drafts_request: ClearDraftsRequest,
    ) -> DomainJsonResponse:
        req = clear_drafts_request
        k_result = await knowledge_draft_entries.clear_all_draft_knowledge(
            self._repo, req.project_id, req.user_id,
        )
        c_result = await conventions.clear_all_draft_conventions(
            self._repo, req.project_id, req.user_id,
        )
        if k_result["deleted_count"] or c_result["deleted_count"]:
            await self._audit.emit(
                entity_type="draft",
                entity_id=f"{req.project_id}::user/{req.user_id}",
                action="clear_drafts",
                actor_id=req.user_id,
                project_id=req.project_id,
                payload_before={
                    "knowledge_fqns": k_result["deleted_fqns"],
                    "conventions_fqns": c_result["deleted_fqns"],
                },
            )
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp({
            "knowledge_deleted": k_result["deleted_count"],
            "knowledge_fqns": k_result["deleted_fqns"],
            "conventions_deleted": c_result["deleted_count"],
            "conventions_fqns": c_result["deleted_fqns"],
        })


def _entry_layer(req: CreateKnowledgeRequest) -> EntryLayer:
    """The layer a create request writes into, and the mark it carries — HK-D25's writer rule, set by Council only."""
    return EntryLayer(
        provisional=req.provisional, held_reason=req.held_reason,
        hold_only_if_bound=req.hold_only_if_bound, line_unmeasured=req.line_unmeasured,
        held_lines=tuple(req.held_lines), held_author_lines=tuple(req.held_author_lines),
    )
