"""Knowledge read RPCs: the listing and its narrow titles read, one entry and a batch of them, the vector
sources, an option a decision weighed, and the gaps a project's knowledge leaves.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.graph.v1 import (
    DefectRegisterRequest,
    DomainJsonResponse,
    ExplainOptionRequest,
    FindKnowledgeGapsRequest,
    GetKnowledgeBatchRequest,
    KnowledgeRevisionBodiesRequest,
    ListKnowledgeRequest,
    ProjectEntityRequest,
    VectorSourcesRequest,
    VectorSourcesResponse,
)
from ai_council_shared.blind_reading import is_blind_reading
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.config import settings
from graph_service.domain import (
    claim_delivery,
    claim_review_fixtures,
    decision_options,
    knowledge_gaps,
    vector_sources,
    visibility,
)
from graph_service.domain.knowledge import defect_register
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp, _refuse_absent

logger = logging.getLogger(__name__)


def _listing_layers(request: ListKnowledgeRequest) -> knowledge_listing.ListingLayers:
    """Which layers of the base a listing's caller asked to read. Per caller, unlike branch scope: branch
    visibility is product policy, while "show me the drafts" or "not the ticket history" (CD-1) is a
    REQUEST for another surface. Nobody is served drafts by default."""
    return knowledge_listing.ListingLayers(
        include_provisional=request.include_provisional, only_my_drafts=request.only_my_drafts,
        exclude_ticket_history=request.exclude_ticket_history, include_held=request.include_held,
        only_line_unmeasured=request.only_line_unmeasured,
    )


def _listing_ask(request: ListKnowledgeRequest) -> knowledge_listing.ListingAsk:
    """What a listing request asks — one reading for `ListKnowledge` and `ListKnowledgeTitles`, so the narrow read
    selects what the listing lists (KR-54).

    An empty `sort_by` is a caller that named no order (every MCP tool): newest first, the listing's contract. A
    NAMED order is applied as asked or refused — never quietly replaced by recency (ADR-203). Branch scope is one
    product-level switch, not a per-caller flag: a visibility rule applied to some readers and not others lies
    selectively."""
    if request.sort_by and request.sort_by not in knowledge_listing.KNOWLEDGE_SORT_KEYS:
        raise GRPCError(
            GRPCStatus.INVALID_ARGUMENT,
            f"sort_by must be one of {', '.join(sorted(knowledge_listing.KNOWLEDGE_SORT_KEYS))}; "
            f"got {request.sort_by!r}",
        )
    return knowledge_listing.ListingAsk(
        project_id=request.project_id, entry_type=request.type or None, include_deleted=request.include_deleted,
        caller_user_id=request.caller_user_id, name_match=request.name_match, tags=tuple(request.tags),
        tags_all=tuple(request.tags_all),
        since=request.since, limit=request.limit, offset=request.offset,
        line=visibility.ReaderLine(
            branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base,
        ),
        apply_branch_scope=settings.branch_scoped_reads,
        layers=_listing_layers(request), sort_by=request.sort_by, sort_desc=request.sort_desc,
        match_tags=request.match_tags,
    )



class KnowledgeReadRpcs:
    """A project's knowledge entries as readers ask for them, over the servicer's repository."""

    _repo: Neo4jRepository

    async def list_knowledge(
        self, request: ListKnowledgeRequest,
    ) -> DomainJsonResponse:
        listed = await knowledge_listing.list_knowledge(self._repo, **_listing_ask(request).arguments())
        # Each listed entry's position for the reader (KC-2.8). A listing names entries, so an
        # archived one stays, labelled.
        if isinstance(listed, dict) and isinstance(listed.get("entries"), list):
            listed["entries"] = await claim_delivery.with_claims(
                self._repo, listed["entries"], project_id=request.project_id, keep_archived=True,
                line=_listing_ask(request).line, apply_branch_scope=settings.branch_scoped_reads,
            )
        return _json_resp(listed)

    async def list_knowledge_titles(
        self, request: ListKnowledgeRequest,
    ) -> DomainJsonResponse:
        """Each entry `ListKnowledge` lists for this request, as fqn, title, type and content hash (KR-54, KR-55). No
        count and no review positions: `with_claims` is the listing's, not this."""
        return _json_resp(await knowledge_listing.list_knowledge_titles(self._repo, _listing_ask(request)))

    async def list_knowledge_revision_titles(
        self, request: ListKnowledgeRequest,
    ) -> DomainJsonResponse:
        """The revisions holding a text of each entry `ListKnowledge` lists for this request, no bodies (BR-4.5)."""
        return _json_resp(await knowledge_listing.list_revision_titles(self._repo, _listing_ask(request)))

    async def get_knowledge_revision_bodies(
        self, request: KnowledgeRevisionBodiesRequest,
    ) -> DomainJsonResponse:
        """The bodies of the named revisions holding a text, by address (BR-4.5)."""
        return _json_resp(await knowledge_listing.revision_bodies(
            self._repo, request.project_id, list(request.revisions),
        ))

    async def get_defect_register(self, request: DefectRegisterRequest) -> DomainJsonResponse:
        """The defect register's counts on the reader's line, and its rows when asked (ADR-234, DF-7.7): the
        listing's selection and visibility, none of its enrichment."""
        line = visibility.ReaderLine(
            branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base,
        )
        ask = defect_register.register_ask(
            request.project_id, request.caller_user_id, line, branch_scoped=settings.branch_scoped_reads,
        )
        return _json_resp(await defect_register.read_defect_register(self._repo, ask, rows=request.rows))

    async def vector_sources(
        self, request: VectorSourcesRequest,
    ) -> VectorSourcesResponse:
        """What each FQN a stored vector names is in the graph, for the index reconcile (ADR-191).

        No `apply_branch_scope`, no `caller_user_id`, no project, and every absence is the point:
        every other read here narrows by who may SEE an entry, and whether a vector's source
        exists does not depend on that — the reader's predicate once hid 434 of 614 retired
        entries from the curator's vector sweep (AF-274). Only the FQNs whose source is gone are
        named: the reconcile removes what is named and keeps everything else, so a verdict lost on
        the way costs a point one more pass, never a live point.
        """
        try:
            verdicts = await vector_sources.vector_sources(self._repo, list(request.fqns))
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"vector_sources: {exc}") from exc
        return VectorSourcesResponse(
            absent=sorted(f for f, v in verdicts.items() if v == vector_sources.ABSENT),
            retired=sorted(f for f, v in verdicts.items() if v == vector_sources.RETIRED),
        )

    async def get_knowledge(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        # The text the reader's line sees (BR-4.4b), under the one lever every branch-aware read consults; the
        # entry itself is read by its address whatever the line sees.
        line = visibility.ReaderLine(
            branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base,
        )
        entry = await knowledge_reads.get_knowledge(
            self._repo, request.project_id, request.fqn,
            caller_user_id=request.caller_user_id, line=line if settings.branch_scoped_reads else None,
        )
        if isinstance(entry, dict) and entry.get("not_found"):
            # A calibration fixture (KC-2.36) is read by its exact address, here only: the reviewer
            # reading the entry it was given gets the same entry, and the run staging its body gets
            # the facts to check it by — never a reader reading blind, whom the known answer must
            # not reach. Nothing lists, searches or delivers one.
            fixture = await claim_review_fixtures.fixture_as_entry(
                self._repo, request.project_id, str(entry.get("fqn") or request.fqn),
                with_facts=not is_blind_reading(),
            )
            if fixture is not None:
                return _json_resp(fixture)
        _refuse_absent(entry, "Knowledge entry not found")
        # The entry's position for the reader's line (KC-2.8), archived or not: the reader asked
        # for this entry by name, and what review found is the first thing it needs to know. The
        # line is the reader's only under the one lever every branch-aware read consults.
        if isinstance(entry, dict) and "error" not in entry and entry.get("fqn"):
            entry = (await claim_delivery.with_claims(
                self._repo, [entry], project_id=request.project_id, line=line,
                apply_branch_scope=settings.branch_scoped_reads, keep_archived=True,
            ))[0]
        return _json_resp(entry)

    async def explain_option(
        self, explain_option_request: ExplainOptionRequest,
    ) -> DomainJsonResponse:
        req = explain_option_request
        result = await decision_options.explain_option(
            self._repo, req.project_id, req.option, req.caller_user_id,
        )
        return _json_resp(result)

    async def find_knowledge_gaps(
        self, request: FindKnowledgeGapsRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await knowledge_gaps.find_knowledge_gaps(
            self._repo, request.project_id,
            min_importance=request.min_importance or knowledge_gaps.MIN_IMPORTANCE,
            limit=request.limit or 50,
            caller_user_id=request.caller_user_id,
            line=visibility.ReaderLine(
                branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base,
            ),
            # The same product-level switch every other narrowed read carries: a
            # visibility rule applied to some readers and not others lies selectively.
            apply_branch_scope=settings.branch_scoped_reads,
        ))

    async def get_knowledge_batch(
        self, request: GetKnowledgeBatchRequest,
    ) -> DomainJsonResponse:
        line = visibility.ReaderLine(
            branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base,
        )
        read = knowledge_reads.visible_texts if request.fqns_only else knowledge_reads.get_knowledge_batch
        return _json_resp(await read(
            self._repo, request.project_id, list(request.fqns), request.caller_user_id,
            line=line if settings.branch_scoped_reads else None,
        ))
