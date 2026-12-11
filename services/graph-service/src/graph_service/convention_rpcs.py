"""The convention RPCs: read, create, import, edit, delete, approve and rebind a project's rules,
and seed the defaults. Each refusal of the domain is raised as a status before any audit row
(ADR-148).
"""

from __future__ import annotations

import json
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    CreateConventionRequest,
    DeleteConventionRequest,
    DomainJsonResponse,
    ImportConventionRequest,
    ImportConventionResponse,
    ProjectEntityRequest,
    ProjectRequest,
    SeedDefaultConventionsRequest,
    UpdateConventionRequest,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.audit import (
    emit_retirements,
    emit_seed_updates,
)
from graph_service.config import settings
from graph_service.domain import (
    conventions,
    visibility,
)
from graph_service.domain import repo_roots as repository_roots
from graph_service.import_audit_rpcs import ImportAuditRpcs, _import_receipt
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp, _refuse, _refuse_absent, _refuse_without_project


class ConventionRpcs(ImportAuditRpcs):
    """A project's rules over the servicer's repository, audit and export trigger."""

    _repo: Neo4jRepository

    async def get_conventions(self, request: ProjectRequest) -> DomainJsonResponse:
        return _json_resp(await conventions.list_conventions(
            self._repo, request.project_id,
            caller_user_id=request.caller_user_id,
        ))

    async def get_entity_conventions(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        """Conventions reaching one entity, seen from the reader's branch.

        The sibling of ``get_conventions_for_path``, and the layers are resolved
        the same way and in the same place, for the reason written there: two
        independent notions of "which layers can this reader see" would drift,
        and silently, because both return plausible answers.

        Measured 2026-09-02: this handler resolved nothing, so ``brief_me_on``
        answered its knowledge section on the reader's branch and its conventions
        section on the base. The domain function already took ``scopes``; only
        this hop and its caller never carried the branch.
        """
        scopes: list[str] | None = None
        if settings.branch_scoped_reads and request.branch:
            layers = await visibility.read_layers(
                self._repo,
                project_id=request.project_id,
                repo_id=request.repo_id,
                branch=request.branch,
            )
            scopes = [layer.scope for layer in layers]
        return _json_resp(await conventions.get_conventions_for_entity(
            self._repo, request.project_id, request.fqn,
            caller_user_id=request.caller_user_id,
            scopes=scopes,
            # The path rules of the entity's place are read from the repository root (ADR-148).
            repo_roots=await repository_roots.repo_roots(
                settings.state_service_host, request.project_id,
            ),
        ))

    async def get_convention(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        rule = await conventions.get_convention(
            self._repo, request.project_id, request.fqn,
            caller_user_id=request.caller_user_id,
        )
        _refuse_absent(rule, "Convention not found")
        return _json_resp(rule)

    async def get_project_conventions(
        self, request: ProjectRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await conventions.get_project_conventions(
            self._repo, request.project_id,
            caller_user_id=request.caller_user_id,
        ))

    async def create_convention(
        self, create_convention_request: CreateConventionRequest,
    ) -> DomainJsonResponse:
        req = create_convention_request
        _refuse_without_project(req.project_id, "CreateConvention")
        bc = None
        if req.binding_conditions:
            bc = json.loads(req.binding_conditions)
        author_ids = json.loads(req.author_ids) if req.author_ids else None
        # `normalise_audience` REFUSES an unknown value rather than coercing it,
        # and a refusal about a field the caller sent is the caller's to fix.
        # Left bare, a ValueError reaches the wire as UNKNOWN, which the gateway
        # reads as "upstream is broken" — a status that invites a retry nothing
        # will change the outcome of.
        try:
            result = await conventions.create_convention(
                self._repo, req.project_id,
                name=req.name,
                description=req.description,
                severity=req.severity or "should",
                category=req.category or "architecture",
                binding_conditions=bc,
                scope=req.scope or "entity",
                author_ids=author_ids,
                is_draft=req.is_draft == "true",
                draft_owner_id=req.draft_owner_id,
                # Empty = the caller predates the axis; the domain stores
                # "authoring".
                audience=req.audience or None,
                # JSON, like `binding_conditions` beside it. Empty means the
                # caller sent none — which for a `scope="path"` rule makes it
                # INERT rather than universal, and the domain says so through
                # `binds_nothing` so the author sees a rule that reaches nobody.
                path_globs=json.loads(req.path_globs) if req.path_globs else None,
                # A path rule answers with what its globs name today, read from the
                # repository root as delivery reads them (ADR-148).
                repo_roots=(
                    await repository_roots.repo_roots(settings.state_service_host, req.project_id)
                    if req.scope == "path" else ()
                ),
            )
        except conventions.ConventionAlreadyExists as exc:
            # The name is a rule the caller can see (ADR-141). Not INVALID_ARGUMENT: the input
            # is well-formed, it is the NAME that is taken — the gateway answers 409 with this
            # sentence, which names the rule to edit instead.
            raise GRPCError(GRPCStatus.ALREADY_EXISTS, str(exc)) from exc
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        if isinstance(result, dict) and "error" not in result:
            await self._audit.emit(
                entity_type="convention",
                entity_id=result.get("fqn", ""),
                action="create",
                actor_id=(author_ids[0] if author_ids else ""),
                project_id=req.project_id,
                payload_after=result,
            )
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def seed_default_conventions(
        self, request: SeedDefaultConventionsRequest,
    ) -> DomainJsonResponse:
        """Idempotently seed the universal default conventions (ADR-048).

        Creating a default has no audit/APOC-export side effects: seeding is a
        system bootstrap action, not a user mutation, and is safe to re-run on
        every startup.  The two things that DO mutate a node an operator already
        relies on are audited, and only when the state actually moves: retiring a
        superseded convention, and refreshing the text of an un-edited default
        whose YAML wording changed.
        """
        _refuse_without_project(request.project_id, "SeedDefaultConventions")
        result = await conventions.seed_default_conventions(
            self._repo, request.project_id,
        )
        await emit_seed_updates(self._audit, request.project_id, result["updated"])
        await emit_retirements(self._audit, request.project_id, result["retired"])
        return _json_resp(result)

    async def import_convention(
        self,
        import_convention_request: ImportConventionRequest,
    ) -> ImportConventionResponse:
        """Rename-on-conflict import for canonical bundle (T12.2.c.0).

        Audit action is ``"import"`` (not ``"create"``) so post-hoc
        review can distinguish operator-created vs imported entries.
        Payload carries source identity for traceability per spec §7
        step 8.  APOC export trigger fires same as a regular create —
        the imported entry should land in the near-realtime backup.
        """
        req = import_convention_request
        _refuse_without_project(req.project_id, "ImportConvention")
        bc = json.loads(req.binding_conditions) if req.binding_conditions else None
        author_ids = json.loads(req.author_ids) if req.author_ids else []
        # An undeclared `carried_state` key is something the CALLER can fix, so
        # it must not reach the generic 500 branch. The domain refuses it rather
        # than dropping it silently (that would be the same field-loss defect one
        # level down), and the caller is told which key it was.
        try:
            result = await conventions.import_convention(
                self._repo,
                project_id=req.project_id,
                target_fqn=req.target_fqn,
                source_fqn=req.source_fqn,
                name=req.name,
                description=req.description,
                severity=req.severity or "should",
                category=req.category or "architecture",
                binding_conditions=bc,
                scope=req.scope or "entity",
                author_ids=author_ids,
                path_globs=json.loads(req.path_globs) if req.path_globs else None,
                # How the rule STOOD in the source: enabled flag, draft ownership,
                # and which of the three reasons it is inactive for. Validated
                # against the field registry inside the domain, so an unrecognised
                # key is refused rather than written.
                carried_state=dict(req.carried_state),
                # Empty string defaults to "rename" (whole-bundle file import);
                # the selective-copy path sends "overwrite" for approved conflicts.
                on_conflict=req.on_conflict or "rename",
            )

        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        await self._emit_import_audit(
            entity_type="convention",
            req_project_id=req.project_id,
            source_fqn=req.source_fqn,
            exported_at=req.exported_at,
            actor_id=(author_ids[0] if author_ids else ""),
            result=result,
        )
        return _import_receipt(ImportConventionResponse, result)

    async def update_convention(
        self, update_convention_request: UpdateConventionRequest,
    ) -> DomainJsonResponse:
        req = update_convention_request
        kwargs: dict[str, Any] = {}
        if req.name:
            kwargs["name"] = req.name
        if req.description:
            kwargs["description"] = req.description
        if req.severity:
            kwargs["severity"] = req.severity
        if req.category:
            kwargs["category"] = req.category
        if req.binding_conditions:
            kwargs["binding_conditions"] = json.loads(req.binding_conditions)
        if req.scope:
            kwargs["scope"] = req.scope
        # `"[]"` is a real instruction — "this rule now governs nothing" — and it
        # must stay distinguishable from an unsent field, which is why the wire
        # carries JSON rather than a proto list: an empty repeated field and an
        # absent one are the same bytes.
        if req.path_globs:
            kwargs["path_globs"] = json.loads(req.path_globs)
        # Empty means "leave it": this is a partial update, so an unsent field
        # must not read as "set it back to the default". An unknown value is the
        # caller's to fix, so it travels as INVALID_ARGUMENT rather than as the
        # UNKNOWN a bare ValueError would become.
        if req.audience:
            try:
                kwargs["audience"] = conventions.normalise_audience(req.audience)
            except ValueError as exc:
                raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        # `optional` on the wire: absent means "leave the switch alone". The plain bool this
        # replaced could not say that, so every text edit restored a deleted rule.
        if req.enabled is not None:
            kwargs["enabled"] = req.enabled
        if req.author_ids:
            kwargs["author_ids"] = json.loads(req.author_ids)
        # Extract caller_user_id from author_ids for draft visibility
        author_list = kwargs.get("author_ids", [])
        caller_uid = author_list[0] if author_list else ""

        before = await conventions.get_convention(
            self._repo, req.project_id, req.fqn, caller_user_id=caller_uid,
        )
        try:
            result = await conventions.update_convention(
                self._repo, req.project_id, req.fqn, **kwargs,
                caller_user_id=caller_uid,
                expected_content_hash=req.expected_content_hash,
                # Needed only when the edit can leave a path rule behind — its answer then says
                # what the globs name today (ADR-148).
                repo_roots=(
                    await repository_roots.repo_roots(settings.state_service_host, req.project_id)
                    if req.path_globs or req.scope == "path" else ()
                ),
            )
        except conventions.ConventionContractRefused as exc:
            # The merged state would bind nobody, or bind by what its scope ignores (ADR-148).
            # The input is the caller's to fix; the gateway answers 400 with this sentence.
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except conventions.ConventionChangedSinceRead as exc:
            # A stale compare-and-set: re-read and compose again. 409 at the gateway, as for
            # `update_knowledge` (AF-82) — never 400, the input was well-formed.
            raise GRPCError(GRPCStatus.FAILED_PRECONDITION, str(exc)) from exc
        if isinstance(result, dict) and result.get("not_found"):
            # Answered with status OK until ADR-148, and the gateway's write helper hands a
            # payload back as a 200 — a caller reading the status learned the edit had landed.
            raise GRPCError(GRPCStatus.NOT_FOUND, f"Convention not found: {req.fqn}")
        if isinstance(result, dict) and "error" not in result:
            await self._audit.emit(
                entity_type="convention",
                # The spelling the domain RESOLVED, not the one the caller typed: every surface
                # prints the short `convention/<slug>` form, and an audit trail keyed by two
                # spellings of one rule is a trail with a hole in it.
                entity_id=str(result.get("fqn") or req.fqn),
                action="update",
                actor_id=caller_uid,
                project_id=req.project_id,
                payload_before=before if "error" not in before else None,
                payload_after=result,
            )
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def delete_convention(
        self, delete_convention_request: DeleteConventionRequest,
    ) -> DomainJsonResponse:
        req = delete_convention_request
        before = await conventions.get_convention(
            self._repo, req.project_id, req.fqn,
            caller_user_id=req.caller_user_id,
        )
        result = await conventions.delete_convention(
            self._repo, req.project_id, req.fqn,
            caller_user_id=req.caller_user_id,
        )
        if isinstance(result, dict) and result.get("not_found"):
            # As `update_convention` does, and for the same reason: the gateway's write helper
            # hands a payload back as a 200, so a refusal shaped like a receipt told every
            # caller the rule was gone — the MCP tool guessed it from a falsy flag, and the UI
            # toasted "Convention deleted" on an HTTP success.
            raise GRPCError(GRPCStatus.NOT_FOUND, f"Convention not found: {req.fqn}")
        if isinstance(result, dict) and result.get("forbidden"):
            # Not the caller's draft. 403 at the gateway: the remedy belongs to its owner, not
            # to an administrator granting a permission this caller already has.
            raise GRPCError(
                GRPCStatus.PERMISSION_DENIED,
                str(result.get("error") or "Cannot delete another user's draft"),
            )
        if isinstance(result, dict) and result.get("deleted"):
            await self._audit.emit(
                entity_type="convention",
                # The resolved spelling — see the note in `update_convention`.
                entity_id=str(result.get("fqn") or req.fqn),
                action="delete",
                actor_id=req.caller_user_id,
                project_id=req.project_id,
                payload_before=before if "error" not in before else None,
            )
            await self._apoc_export.trigger(project_id=req.project_id)
        return _json_resp(result)

    async def rebind_conventions(
        self, request: ProjectRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await conventions.rebind_all_conventions(
            self._repo, request.project_id,
        ))

    async def approve_convention(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        result = await conventions.approve_convention(
            self._repo, request.project_id, request.fqn,
            caller_user_id=request.caller_user_id,
        )
        _refuse(result)
        if isinstance(result, dict) and result.get("approved"):
            await self._audit.emit(
                entity_type="convention",
                # The resolved spelling — see the note in `update_convention`.
                entity_id=str(result.get("fqn") or request.fqn),
                action="approve",
                actor_id=request.caller_user_id,
                project_id=request.project_id,
                payload_after={"name": result.get("name", "")},
            )
            await self._apoc_export.trigger(project_id=request.project_id)
        return _json_resp(result)
