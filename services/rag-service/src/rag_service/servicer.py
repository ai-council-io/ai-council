from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ai_council_proto.ai_council.common.v1 import DegradedSource, Fqn, Timestamp
from ai_council_proto.ai_council.rag.v1 import (
    ArchContext,
    BriefMeOnRequest,
    BriefMeOnResponse,
    CheckConventionsRequest,
    CheckConventionsResponse,
    CommitForTaskRequest,
    CommitForTaskResponse,
    ConventionCheckResult,
    ConventionItem,
    CreateMrForTaskRequest,
    CreateMrForTaskResponse,
    DependencyItem,
    ExportProjectKnowledgeRequest,
    ExportProjectKnowledgeResponse,
    FindingItem,
    FindSimilarRequest,
    FindSimilarResponse,
    GetKnowledgeAccessReportRequest,
    GetKnowledgeAccessReportResponse,
    GetSessionFeedRequest,
    GetSessionFeedResponse,
    GetStackGuidanceRequest,
    GetStackGuidanceResponse,
    IndexKnowledgeEntryRequest,
    IndexKnowledgeEntryResponse,
    IntentWarning,
    KnowledgeAccessItem,
    KnowledgeItem,
    ProcedureItem,
    PushForTaskRequest,
    PushForTaskResponse,
    QueryRequest,
    QueryResponse,
    RagServiceBase,
    RefreshKnowledgeVectorsRequest,
    RefreshKnowledgeVectorsResponse,
    RemoveKnowledgeEntriesRequest,
    RemoveKnowledgeEntriesResponse,
    ResolvedKnowledgeAddress,
    RunPreCommitCheckForTaskRequest,
    RunPreCommitCheckForTaskResponse,
    SimilarItem,
    SmellItem,
    Source,
    SourceType,
    SuggestCommitMessageForTaskRequest,
    SuggestCommitMessageForTaskResponse,
    TicketAdviceRequest,
    TicketAdviceResponse,
)
from ai_council_proto.ai_council.rag.v1 import (
    ContradictionItem as ProtoContradictionItem,
)
from ai_council_shared.telemetry.render_report import delivery_counts
from ai_council_shared.tenant_scope import require_scope
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from rag_service.config import settings as rag_settings
from rag_service.create_mr_for_task import (
    MRAlreadyExistsError,
)
from rag_service.create_mr_for_task import (
    create_mr_for_task as _default_create_mr_glue,
)
from rag_service.dispatch_commit import (
    CommitDispatchError,
)
from rag_service.dispatch_commit import (
    dispatch_commit as _default_commit_dispatcher,
)
from rag_service.dispatch_commit_message import CommitMessageDispatchError
from rag_service.dispatch_create_mr import CreateMrDispatchError
from rag_service.dispatch_get_diff import GetDiffDispatchError
from rag_service.dispatch_push import (
    PushDispatchError,
    PushDispatchPermanentError,
)
from rag_service.dispatch_run_precommit_check import (
    PreCommitCheckDispatchError,
)
from rag_service.dispatch_run_precommit_check import (
    dispatch_run_precommit_check as _default_precommit_dispatcher,
)
from rag_service.enforcement import (
    BriefingHandler,
    ConventionCheckHandler,
    SimilarityHandler,
)
from rag_service.export_project_knowledge import (
    ExportFailedError,
    ProjectNotFoundError,
)
from rag_service.export_project_knowledge import (
    export_project_knowledge as _default_export_glue,
)
from rag_service.fetch_branch_protection import BranchProtectionFetchError
from rag_service.grpc_server import RAGServiceServicer
from rag_service.knowledge_access import build_access_report
from rag_service.knowledge_import_rpcs import KnowledgeImportRpcs, KnowledgeImportRuns
from rag_service.knowledge_index import REFRESH_LIMIT, KnowledgeIndexer
from rag_service.push_for_task import (
    push_for_task as _default_push_glue,
)
from rag_service.push_policy import (
    PolicyBlockedError,
    PolicyConfirmationsMissingError,
)
from rag_service.reader_line import ReaderLine, asker_line
from rag_service.session_feed import build_session_feed
from rag_service.smell_delta_gate import (
    SmellDeltaViolationError,
)
from rag_service.stack_guidance import StackGuidanceHandler
from rag_service.suggest_commit_message_for_task import (
    suggest_commit_message_for_task as _default_commit_message_glue,
)
from rag_service.ticket_advice import TicketAdviceHandler

logger = logging.getLogger(__name__)


# Type alias for the commit-message orchestration glue (T8.2.b.3.b).
# The real signature is `(*, vm_id, task_id, project_id, provider, model,
# caller_user_id, include_untracked, ...) -> str`; we use Callable[..., Awaitable[str]]
# so test injections + production default share one type hint.
CommitMessageGlue = Callable[..., Awaitable[str]]

# Type alias for the commit dispatcher (T8.2.d.1.b.1). Real signature
# is `dispatch_commit(*, vm_id, task_id, message, ...) -> CommitResult`;
# we keep the Callable[..., Awaitable[Any]] alias loose for the same
# test-injection convenience as `CommitMessageGlue`. The handler
# inspects the return shape (`.sha`, `.subject`, `.signed`).
CommitDispatcher = Callable[..., Awaitable[Any]]

# Type alias for the push orchestration glue (T8.3.4.b.2.b.1). Real
# signature is `push_for_task(*, user_id, task_id, vm_id, branch,
# force_push, confirmed_reasons, provider, provider_repo_id, remote,
# ...) -> PushResult`; aliased loosely to keep test-injection +
# production default sharing one type hint. The handler inspects the
# return shape (`.pushed_sha`, `.remote_ref`).
PushGlue = Callable[..., Awaitable[Any]]

# Type alias for the create-MR orchestration glue (T8.4). Real signature
# is `create_mr_for_task(*, user_id, project_id, task_id, provider,
# provider_repo_id, source_branch, target_branch, title, description,
# ...) -> CreateMrResult`; aliased loosely to keep test-injection +
# production default sharing one type hint.  The handler inspects the
# return shape (`.provider_mr_id`, `.number`, `.web_url`, `.mr_state`,
# `.source_branch`, `.target_branch`).
CreateMrGlue = Callable[..., Awaitable[Any]]


# Wire format for FAILED_PRECONDITION error messages from `push_for_task`
# (T8.3.4.b.2.b.2).  The api-gateway endpoint (T8.3.5) parses these
# back out to drive the per-reason confirmation modal.
#
# Format: ``"<gloss>: reasons=<code1>,<code2>,..."``
#
# The two distinct gloss prefixes disambiguate the policy-violation
# subtype without a second proto field — operators see different
# UI sections (BLOCK section disables the Push button; confirmation
# section shows a checkbox per reason).
_PUSH_BLOCKED_GLOSS = "push blocked by policy"
_PUSH_NEEDS_CONFIRMS_GLOSS = "push requires confirmations"
# T-WD-011 — pre-MR critical-smell gate refused.  Wire format is
# ``"push blocked by critical smells: <json>"`` so the api-gateway
# parser can use the same gloss + JSON-decode path with a distinct
# prefix discriminator.
_PUSH_SMELL_DELTA_GLOSS = "push blocked by critical smells"
# The agent reached the remote over SSH and tripped a host-key / publickey
# check — an ambient ``insteadOf`` rewrite re-routed an ADR-025 HTTPS push.
# Retrying is useless, so this must NOT ride the UNAVAILABLE/503 path the
# operator reads as "press retry". Fourth gloss in the same wire format; the
# api-gateway routes on the prefix and answers 409 with the message intact.
_PUSH_REMOTE_TRANSPORT_GLOSS = "push blocked by remote transport"


def _json_of(entry: dict[str, Any], key: str) -> str:
    """A mark graph-service puts beside an entry as an object, carried whole as JSON; "" when there is none."""
    return json.dumps(entry[key]) if isinstance(entry.get(key), dict) else ""


def _knowledge_item(entry: dict[str, Any]) -> KnowledgeItem:
    """One knowledge entry on the wire, built in ONE place.

    Three call sites used to construct this message field by field, and a field-by-field
    projection drops whatever it does not name — silently, with every test green. That has
    cost this exact message `branches` once (2026-08-05, four services deep) and would have
    cost it `contradictions` again: the third site was added without `branches` while this
    block was being written, and the gate that caught it counted occurrences of a field name
    in a file, which is a proxy for the property rather than the property.

    One constructor makes the property structural: a field added to the message reaches every
    caller, and `test_a_knowledge_item_is_built_in_one_place` keeps it that way.
    """
    return KnowledgeItem(
        fqn=str(entry.get("fqn", "")),
        type=str(entry.get("type", "")),
        title=str(entry.get("title", "")),
        content=str(entry.get("content", "")),
        created_at=str(entry.get("created_at", "")),
        # Which branches the entry lives on (ADR-061). A note on somebody's feature branch is
        # a proposal; the same note on the default is settled, and a reader that cannot see
        # which is which draws every other conclusion on the same missing information.
        branches=[str(b) for b in (entry.get("branches") or []) if b],
        # AF-134: what disagrees with this entry, delivered beside it rather than only in a
        # report nobody opens.
        contradictions=[
            ProtoContradictionItem(
                fqn=str(c.get("fqn", "")),
                title=str(c.get("title", "")),
                reason=str(c.get("reason", "")),
                source=str(c.get("source", "")),
                since=str(c.get("since", "")),
                direction=str(c.get("direction", "")),
                stale_reason=str(c.get("stale_reason", "")),
            )
            for c in (entry.get("contradictions") or [])
            if isinstance(c, dict)
        ],
        # Why this entry is in front of this reader — the anchor whose match delivered it.
        # Computed at bind time, dropped at read time until 2026-08-23, and the difference
        # measured that night between content that arrives and content that is recognised.
        matched_by=[str(m) for m in (entry.get("matched_by") or []) if m],
        # The version handed over (KC-0.1): what the reader's hook keys a whole brief entry by,
        # so the next file's Read hook does not send the same body again.
        content_hash=str(entry.get("content_hash") or ""),
        # What knowledge review found for the reader's line (KC-2.8), carried whole as JSON.
        claim_json=_json_of(entry, "claim"),
        # The ticket an entry distilled from a ticket records (R-KR-47), carried whole as JSON.
        history_json=_json_of(entry, "history"),
        # Work the entry was written over, not on its line yet (R-KR-55), carried whole as JSON.
        uncommitted_json=_json_of(entry, "uncommitted"),
        # Why its writer's branch was not measured (HK-D25 rule 8); graph-service puts it beside the entry only as text.
        line_unmeasured=str(entry.get("line_unmeasured", "")),
        # Another branch's text the delivered one conflicts with on the reader's line, and what review found about the
        # two (ADR-233 BR-D5, BR-4.6c) — graph-service puts the address on the entry and the verdict beside it.
        revision_conflict=str(entry.get("revision_conflict") or ""),
        revision_conflict_review_json=_json_of(entry, "revision_conflict_review"),
        # The entries this one replaces on the reader's line (R-KR-25) — why it is here at all.
        inherited_json=(
            json.dumps(entry["inherited_from"]) if isinstance(entry.get("inherited_from"), list)
            and entry["inherited_from"] else ""
        ),
    )


def _arch_context(arch: dict[str, Any]) -> ArchContext:
    """The target's architecture group, as the brief carries it."""
    return ArchContext(
        arch_group=arch.get("arch_group", ""),
        layer=arch.get("layer", ""),
        bounded_context=arch.get("bounded_context", ""),
    )


def _brief_response(result: dict[str, Any]) -> BriefMeOnResponse:
    """The brief as it leaves rag-service, mapped in ONE place: every field the briefing carries is
    named here, or it does not cross (`api_gateway.routes.enforcement._brief_response` is the other
    end)."""
    return BriefMeOnResponse(
        degraded=_degraded_items(result),
        target_fqn=result.get("target_fqn", ""),
        target_type=result.get("target_type", ""),
        target_file=result.get("target_file", ""),
        arch_context=_arch_context(result.get("arch_context", {})),
        knowledge=[_knowledge_item(k) for k in result.get("knowledge", [])],
        conventions=[
            ConventionItem(
                fqn=c.get("fqn", ""),
                name=c.get("name", ""),
                description=c.get("description", ""),
                severity=c.get("severity", ""),
                category=c.get("category", ""),
            )
            for c in result.get("conventions", [])
        ],
        dependencies=[
            DependencyItem(
                fqn=d.get("fqn", ""),
                name=d.get("name", ""),
                node_type=d.get("node_type", ""),
                relationship=d.get("relationship", ""),
            )
            for d in result.get("dependencies", [])
        ],
        smells=[
            SmellItem(
                type=s.get("type", ""),
                severity=s.get("severity", ""),
                description=s.get("description", ""),
                entity_fqn=s.get("entity_fqn", ""),
            )
            for s in result.get("smells", [])
        ],
        similar=RagServiceImpl._to_similar_items(result.get("similar", [])),  # noqa: SLF001
        summary=result.get("summary", ""),
        findings=RagServiceImpl._to_finding_items(result.get("findings", [])),  # noqa: SLF001
        # KC-2.8, R-KR-32: what replaced the target's approach, when every entry about it was replaced.
        replaced_approach_json=json.dumps(result["replaced_approach"]) if result.get("replaced_approach") else "",
    )


def _format_smell_delta_error(violations: tuple[Any, ...]) -> str:
    """Serialise smell-delta violations into the wire format the
    api-gateway parses for the structured 412 response (T-WD-011).

    Format: ``"push blocked by critical smells: <json>"`` where
    ``<json>`` is a JSON array of smell dicts.  Stable wire format —
    do not repurpose the gloss prefix without bumping the api-gateway
    parser.
    """
    body = json.dumps([
        {
            "smell_type": v.smell_type,
            "severity": v.severity,
            "description": v.description,
            "file_path": v.file_path,
            "entity_fqn": v.entity_fqn,
        }
        for v in violations
    ])
    return f"{_PUSH_SMELL_DELTA_GLOSS}: {body}"


def _format_policy_error(
    gloss: str, reasons: tuple[Any, ...],
) -> str:
    """Serialise reason codes into the canonical wire format.

    ``reasons`` is a tuple of ``PolicyReason`` (StrEnum) values; the
    helper extracts ``.value`` so the wire format carries the stable
    string codes that the api-gateway expects to round-trip.
    """
    codes = ",".join(r.value for r in reasons) or "(none)"
    return f"{gloss}: reasons={codes}"


def _degraded_items(result: dict[str, object]) -> list[DegradedSource]:
    """Carry declared degradation onto the wire (AM-1.6.b-1).

    Dropping it here would be the same defect this field exists to fix, one hop
    later: the answer would reach the agent looking complete.
    """
    raw = result.get("degraded") or []
    if not isinstance(raw, list):
        return []
    return [
        DegradedSource(
            kind=str(d.get("kind", "")),
            target=str(d.get("target", "")),
            detail=str(d.get("detail", "")),
        )
        for d in raw
        if isinstance(d, dict)
    ]


class RagServiceImpl(KnowledgeImportRpcs, RagServiceBase):
    """gRPC implementation of RagService (betterproto/grpclib).

    Delegates business logic to the internal RAGServiceServicer.
    """

    def __init__(
        self,
        inner: RAGServiceServicer,
        stack_guidance_handler: StackGuidanceHandler | None = None,
        knowledge_indexer: KnowledgeIndexer | None = None,
        briefing_handler: BriefingHandler | None = None,
        convention_check_handler: ConventionCheckHandler | None = None,
        similarity_handler: SimilarityHandler | None = None,
        ticket_advice_handler: TicketAdviceHandler | None = None,
        commit_message_glue: CommitMessageGlue | None = None,
        commit_dispatcher: CommitDispatcher | None = None,
        push_glue: PushGlue | None = None,
        create_mr_glue: CreateMrGlue | None = None,
        export_glue: Callable[..., Awaitable[Any]] | None = None,
        precommit_dispatcher: Callable[..., Awaitable[Any]] | None = None,
    ) -> None:
        self._inner = inner
        self._stack_guidance = stack_guidance_handler or StackGuidanceHandler()
        self._indexer = knowledge_indexer or KnowledgeIndexer()
        self._briefing = briefing_handler or BriefingHandler()
        self._convention_check = convention_check_handler or ConventionCheckHandler()
        self._similarity = similarity_handler or SimilarityHandler()
        self._ticket_advice = ticket_advice_handler or TicketAdviceHandler()
        self._commit_message_glue = commit_message_glue or _default_commit_message_glue
        self._commit_dispatcher = commit_dispatcher or _default_commit_dispatcher
        self._push_glue = push_glue or _default_push_glue
        self._create_mr_glue = create_mr_glue or _default_create_mr_glue
        self._export_glue = export_glue or _default_export_glue
        self._precommit_dispatcher = (
            precommit_dispatcher or _default_precommit_dispatcher
        )
        self._knowledge_imports = KnowledgeImportRuns()

    async def query(self, query_request: QueryRequest) -> QueryResponse:
        req = query_request
        result = await self._inner.answer_question(
            project_id=req.project_id, question=req.question, use_cache=True, line=asker_line(req),
        )

        type_map = {"graph": SourceType.GRAPH, "vector": SourceType.VECTOR}
        sources = [
            Source(
                fqn=Fqn(value=s.get("fqn", "")),
                text=s.get("text", ""),
                score=s.get("score", 0.0),
                source_type=type_map.get(s.get("source", ""), SourceType.HYBRID),
            )
            for s in result.get("sources", [])
        ]

        return QueryResponse(
            answer=result.get("answer", ""),
            sources=sources,
            # The same helper every other degraded response uses. Dropping the markers here
            # would be the defect the field exists to fix, one hop later — and it matters more
            # on this RPC than on the others, because `Query` can now legitimately return an
            # empty answer, so an unreported outage reads as "the project knows nothing".
            degraded=_degraded_items(result),
        )

    async def get_stack_guidance(
        self,
        get_stack_guidance_request: GetStackGuidanceRequest,
    ) -> GetStackGuidanceResponse:
        """Get expert guidance for the project's technology stack."""
        req = get_stack_guidance_request
        result = await self._stack_guidance.get_guidance(
            project_id=req.project_id,
            focus=req.focus,
        )
        return GetStackGuidanceResponse(
            guidance=result["guidance"],
            guide_tech_name=result["guide_tech_name"],
            source=result["source"],
        )

    async def index_knowledge_entry(
        self,
        index_knowledge_entry_request: IndexKnowledgeEntryRequest,
    ) -> IndexKnowledgeEntryResponse:
        """Upsert a knowledge entry's vector representation."""
        req = index_knowledge_entry_request
        point_id = await self._indexer.index(
            project_id=req.project_id,
            fqn=req.fqn,
            title=req.title,
            content=req.content,
            entry_type=req.entry_type or "note", revision=req.revision,
        )
        return IndexKnowledgeEntryResponse(point_id=point_id)

    async def remove_knowledge_entries(
        self,
        remove_knowledge_entries_request: RemoveKnowledgeEntriesRequest,
    ) -> RemoveKnowledgeEntriesResponse:
        """Delete vector(s) for the given knowledge-entry FQNs."""
        req = remove_knowledge_entries_request
        deleted = await self._indexer.remove(
            project_id=req.project_id,
            fqns=list(req.fqns),
        )
        return RemoveKnowledgeEntriesResponse(deleted_count=deleted)

    async def refresh_knowledge_vectors(
        self,
        refresh_knowledge_vectors_request: RefreshKnowledgeVectorsRequest,
    ) -> RefreshKnowledgeVectorsResponse:
        """Rebuild the project's stale knowledge vectors, at most ``limit`` (KC-2.21).

        Errors-as-data: a listing or hash read that failed comes back in ``failure`` with zero
        counts, so the caller can tell "could not check" from "nothing stale" without parsing a
        status.
        """
        req = refresh_knowledge_vectors_request
        outcome = await self._indexer.refresh(
            project_id=req.project_id, limit=req.limit or REFRESH_LIMIT,
        )
        return RefreshKnowledgeVectorsResponse(
            entries=outcome.entries, stale=outcome.stale, rebuilt=outcome.rebuilt,
            skipped=outcome.skipped, failed=outcome.failed, deferred=outcome.deferred,
            failure=outcome.failure,
        )

    # --- Enforcement Tools (Stage 1) ---

    async def get_session_feed(
        self,
        get_session_feed_request: GetSessionFeedRequest,
    ) -> GetSessionFeedResponse:
        """One session's rows together with the entries their addresses name (ADR-205).

        Composition, not proxying, and the same reason the access report lives here:
        telemetry keeps hashed addresses and the graph keeps titles, so joining them is
        business logic that "No smart API gateway" keeps out of the gateway.

        It replaced `ResolveKnowledgeAddresses`, which answered about addresses alone: the
        join was then started by the BROWSER, which fetched rows, collected addresses, asked
        again in chunks of 400, and left the reader watching the feed redraw itself — about
        twenty seconds on the largest session measured.

        The chunking the old road needed is gone, and the PAGE that replaced it is a
        different thing: chunks cut one answer into HTTP-sized pieces the reader had to
        reassemble, while a page is a bounded read of a feed too long to show at once (8 658
        rows on the largest session measured). Within a page nothing is cut — matching costs
        8 ms per 400 addresses against a list pulled once (`CANDIDATES_HELD_FOR_S`), so a page
        cannot come back silently half-named.
        """
        req = get_session_feed_request
        require_scope(req.scope)
        feed = await build_session_feed(
            telemetry_host=rag_settings.telemetry_service_host,
            graph_host=rag_settings.graph_service_host,
            session_id=req.session_id,
            scope=req.scope,
            limit=req.limit,
            before=req.before,
            after=req.after,
        )
        return GetSessionFeedResponse(
            session_id=feed.session_id,
            entries=list(feed.entries),
            # Forwarded whole: a gap is WHERE the feed went quiet, and a hop that drops it
            # makes a session that lost events look like a session that was simply idle.
            gaps=list(feed.gaps),
            names=[
                ResolvedKnowledgeAddress(
                    address=item.address,
                    fqn=item.fqn,
                    title=item.title,
                    type=item.type,
                    kind=item.kind,
                )
                for item in feed.names
            ],
            # Both residual buckets travel. "Gone" and "a kind I do not resolve" are
            # different answers, and a hop that drops the second makes those addresses
            # disappear from the feed rather than be described — the defect that cost the
            # access panel 7 856 reads.
            vanished=list(feed.vanished),
            unresolvable_kind=list(feed.unresolvable_kind),
            # Named so the gateway can judge EVERY project of this feed, not only the ones
            # that resolved: a deleted project answers nothing, and that is the one case
            # where saying nothing becomes a false claim about an entry.
            projects=list(feed.projects),
            # Where this page sits and how long the session is. Dropped here, the reader takes
            # a bounded page for the whole trail and has no way to ask for the rest.
            older_cursor=feed.older_cursor,
            newer_cursor=feed.newer_cursor,
            total_entries=feed.total_entries,
        )

    async def get_knowledge_access_report(
        self,
        get_knowledge_access_report_request: GetKnowledgeAccessReportRequest,
    ) -> GetKnowledgeAccessReportResponse:
        """Which entries agents actually read, with titles restored.

        Composition rather than proxying: telemetry keeps hashed identifiers and
        counts, the graph keeps titles, and joining them is business logic that
        "No smart API gateway" keeps out of the gateway.

        The tenant lens arrives already resolved and is FORWARDED, not applied
        here — telemetry owns the rows. `require_scope` refuses an unscoped
        request at this boundary rather than letting it cost a round trip and
        come back named after the wrong service (ADR-065).
        """
        req = get_knowledge_access_report_request
        report = await build_access_report(
            telemetry_host=rag_settings.telemetry_service_host,
            graph_host=rag_settings.graph_service_host,
            project_id=req.project_id,
            scope=require_scope(req.scope),
            limit=req.limit if req.limit > 0 else 20,
        )
        response = GetKnowledgeAccessReportResponse(
            items=[
                KnowledgeAccessItem(
                    fqn=item.fqn,
                    title=item.title,
                    type=item.type,
                    access_count=item.access_count,
                    last_at=Timestamp(seconds=int(item.last_at.timestamp())),
                    # The last hop that can lose them: the panel is the only reader.
                    **delivery_counts(item),
                )
                for item in report.matched
            ],
            # `vanished` only — a row of another kind is not a deleted entry, and
            # this field is rendered to a person as "entries that no longer exist".
            vanished_count=len(report.vanished),
            vanished_access_count=sum(row.access_count for row in report.vanished),
            # The bucket beside it, carried for the same reason `vanished` is: the
            # rejoin can put a row here and only here, so a hop that omits it makes
            # those reads disappear rather than be described. On this install it is
            # the LARGER of the two — 7 856 reads of 12 136 unresolved.
            # Since KR-50 telemetry counts every address of another kind it did not list; the
            # rejoin's bucket holds the listed rows it could not call knowledge. Two disjoint sets.
            not_knowledge_count=len(report.not_knowledge) + report.not_knowledge_unlisted_count,
            not_knowledge_access_count=sum(
                row.access_count for row in report.not_knowledge
            ) + report.not_knowledge_unlisted_access_count,
            frozen_days=report.frozen_days,
            days_with_lost_events=report.days_with_lost_events,
        )
        if report.reports_since is not None:
            # Left unset when no client has ever reported, and that absence is the
            # message. Stamping the epoch instead would name a day on which nothing
            # happened, and the panel would read it as a channel that has worked.
            response.reports_since = Timestamp(
                seconds=int(report.reports_since.timestamp()),
            )
        return response

    async def brief_me_on(
        self,
        brief_me_on_request: BriefMeOnRequest,
    ) -> BriefMeOnResponse:
        """Aggregate everything needed before working with a target."""
        req = brief_me_on_request
        result = await self._briefing.brief(
            project_id=req.project_id,
            target=req.target,
            scope=req.scope or "edit",
            entity_conventions_only=req.entity_conventions_only,
            line=ReaderLine.of(req),
        )

        return _brief_response(result)

    async def check_conventions_before_editing(
        self,
        check_conventions_request: CheckConventionsRequest,
    ) -> CheckConventionsResponse:
        """Check applicable conventions before editing files."""
        req = check_conventions_request
        result = await self._convention_check.check(
            project_id=req.project_id,
            paths=list(req.paths),
            intent=req.intent,
            line=ReaderLine.of(req),
        )

        return CheckConventionsResponse(
            degraded=_degraded_items(result),
            results=[
                ConventionCheckResult(
                    path=r.get("path", ""),
                    resolved_fqn=r.get("resolved_fqn", ""),
                    conventions=[
                        ConventionItem(
                            fqn=c.get("fqn", ""),
                            name=c.get("name", ""),
                            description=c.get("description", ""),
                            severity=c.get("severity", ""),
                            category=c.get("category", ""),
                        )
                        for c in r.get("conventions", [])
                    ],
                    recent_violations=[
                        SmellItem(
                            type=s.get("type", ""),
                            severity=s.get("severity", ""),
                            description=s.get("description", ""),
                            entity_fqn=s.get("entity_fqn", ""),
                        )
                        for s in r.get("recent_violations", [])
                    ],
                    positive_examples=self._to_similar_items(
                        r.get("positive_examples", []),
                    ),
                    findings=self._to_finding_items(r.get("findings", [])),
                    bound_knowledge_fqns=list(r.get("bound_knowledge_fqns", [])),
                    bound_knowledge_count=int(r.get("bound_knowledge_count", 0)),
                )
                for r in result.get("results", [])
            ],
            warnings=[
                IntentWarning(
                    convention_name=w.get("convention_name", ""),
                    severity=w.get("severity", ""),
                    reason=w.get("reason", ""),
                )
                for w in result.get("warnings", [])
            ],
            project_conventions=[
                ConventionItem(
                    fqn=c.get("fqn", ""),
                    name=c.get("name", ""),
                    description=c.get("description", ""),
                    severity=c.get("severity", ""),
                    category=c.get("category", ""),
                )
                for c in result.get("project_conventions", [])
            ],
            # AM-11.4: instructions matched by intent, kept separate from the rules above.
            procedures=[
                ProcedureItem(
                    fqn=p.get("fqn", ""),
                    title=p.get("title", ""),
                    content=p.get("content", ""),
                    applies_when=p.get("applies_when", ""),
                )
                for p in result.get("procedures", [])
            ],
        )

    async def find_similar_implementations(
        self,
        find_similar_request: FindSimilarRequest,
    ) -> FindSimilarResponse:
        """Find similar implementations via semantic search."""
        req = find_similar_request
        result = await self._similarity.find(
            project_id=req.project_id, description=req.description, entity_type=req.entity_type,
            limit=req.limit or 10, line=asker_line(req),
        )

        return FindSimilarResponse(
            results=self._to_similar_items(result.get("results", [])),
            total_searched=result.get("total_searched", 0),
            degraded=_degraded_items(result),
            matched_knowledge=[
                _knowledge_item(k)
                for k in result.get("matched_knowledge", [])
            ],
        )

    async def recommend_for_ticket(
        self, ticket_advice_request: TicketAdviceRequest,
    ) -> TicketAdviceResponse:
        """Advice for one ticket, computed from the graph (AF-70).

        A JSON report rather than a typed message:
        the sections are heterogeneous and will grow, and the defect this programme keeps
        finding is a field the producer returns and one of the hops in between drops.
        """
        req = ticket_advice_request
        result = await self._ticket_advice.advise(
            project_id=req.project_id,
            external_id=req.external_id,
            plan=req.plan,
        )
        return TicketAdviceResponse(json_payload=json.dumps(result))

    @staticmethod
    def _to_similar_items(items: list[dict]) -> list[SimilarItem]:
        """Convert dicts to SimilarItem proto messages."""
        return [
            SimilarItem(
                fqn=it.get("fqn", ""),
                name=it.get("name", ""),
                node_type=it.get("node_type", ""),
                file_path=it.get("file_path", ""),
                start_line=int(it.get("start_line", 0)),
                snippet=it.get("snippet", ""),
                score=float(it.get("score", 0.0)),
                patterns=it.get("patterns", []),
                knowledge=[_knowledge_item(k) for k in it.get("knowledge", [])],
            )
            for it in items
        ]

    @staticmethod
    def _to_finding_items(items: list[dict]) -> list[FindingItem]:
        """Convert dicts to FindingItem proto messages (source-first, ADR-040)."""
        return [
            FindingItem(
                source=it.get("source", ""),
                kind=it.get("kind", ""),
                severity=it.get("severity", ""),
                message=it.get("message", ""),
                line=int(it.get("line") or 0),
            )
            for it in items
        ]

    # --- Workspace «Generate Message» orchestration (T8.2.b.4.a) ---

    async def suggest_commit_message_for_task(
        self,
        suggest_commit_message_for_task_request: SuggestCommitMessageForTaskRequest,
    ) -> SuggestCommitMessageForTaskResponse:
        """Run the «Generate Message» orchestration on the agent's VM.

        Thin gRPC envelope around ``suggest_commit_message_for_task``
        (T8.2.b.3.b) — the glue owns the diff-fetch + prompt-assembly
        + LLM-dispatch sequence. This handler maps the glue's three
        exception categories to grpclib statuses so the api-gateway
        proxy (T8.2.b.4.b) can render distinct HTTP responses without
        re-classifying.
        """
        req = suggest_commit_message_for_task_request
        try:
            commit_message = await self._commit_message_glue(
                vm_id=req.vm_id,
                task_id=req.task_id,
                project_id=req.project_id,
                provider=req.provider,
                model=req.model,
                caller_user_id=req.caller_user_id,
                include_untracked=req.include_untracked,
                paths=tuple(req.paths or ()),
            )
        except ValueError as exc:
            # Empty diff (no working-tree changes) — surfaces from the
            # b.1 builder's fail-fast. api-gateway should map to 400.
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except (GetDiffDispatchError, CommitMessageDispatchError) as exc:
            # Agent unreachable / runner subprocess failed / agent-side
            # error. api-gateway should map to 503.
            raise GRPCError(GRPCStatus.UNAVAILABLE, str(exc)) from exc
        except Exception as exc:
            # Defensive — never let a stray traceback escape as
            # something more specific than INTERNAL. The operator gets
            # a 500 with the message, the log gets the full traceback.
            logger.exception(
                "Unexpected error in suggest_commit_message_for_task: "
                "task_id=%s provider=%s",
                req.task_id, req.provider,
            )
            raise GRPCError(GRPCStatus.INTERNAL, str(exc)) from exc

        return SuggestCommitMessageForTaskResponse(commit_message=commit_message)

    # --- Workspace «Commit» dispatch (T8.2.d.1.b.2) ---

    async def commit_for_task(
        self,
        commit_for_task_request: CommitForTaskRequest,
    ) -> CommitForTaskResponse:
        """Dispatch the operator's commit message to the agent's VM.

        Thin gRPC envelope around ``dispatch_commit`` (T8.2.d.1.b.1).
        Agent runs `git add -A` + `git commit -m … [-S]`. This handler
        maps the dispatcher's exception categories to grpclib statuses
        per the canonical phrases established in
        ``council_agent.handlers.commit``:

          * "nothing to commit" substring → INVALID_ARGUMENT (api-gateway → 400)
          * other CommitDispatchError      → UNAVAILABLE       (api-gateway → 503)
          * unexpected exception           → INTERNAL          (api-gateway → 500)
        """
        req = commit_for_task_request
        try:
            result = await self._commit_dispatcher(
                vm_id=req.vm_id,
                task_id=req.task_id,
                message=req.message,
                staged_paths=list(req.staged_paths),
            )
        except CommitDispatchError as exc:
            text = str(exc)
            if "nothing to commit" in text:
                raise GRPCError(GRPCStatus.INVALID_ARGUMENT, text) from exc
            raise GRPCError(GRPCStatus.UNAVAILABLE, text) from exc
        except Exception as exc:
            logger.exception(
                "Unexpected error in commit_for_task: task_id=%s vm_id=%s",
                req.task_id, req.vm_id,
            )
            raise GRPCError(GRPCStatus.INTERNAL, str(exc)) from exc

        return CommitForTaskResponse(
            commit_sha=result.sha,
            commit_subject=result.subject,
            signed=result.signed,
        )

    async def run_pre_commit_check_for_task(
        self,
        run_pre_commit_check_for_task_request: RunPreCommitCheckForTaskRequest,
    ) -> RunPreCommitCheckForTaskResponse:
        """Dispatch the resolved pre-commit command to the agent's VM
        (T8.2.d.2.d, ADR-035).

        Thin envelope around ``dispatch_run_precommit_check``. A non-zero
        exit code is a NORMAL RESULT (findings) returned in the response —
        NOT an error. Only a dispatch failure (validation / agent spawn
        error / transport) maps to a gRPC status:

          * PreCommitCheckDispatchError → UNAVAILABLE (api-gateway → 503)
          * unexpected exception        → INTERNAL    (api-gateway → 500)
        """
        req = run_pre_commit_check_for_task_request
        try:
            result = await self._precommit_dispatcher(
                vm_id=req.vm_id,
                task_id=req.task_id,
                command=req.command,
            )
        except PreCommitCheckDispatchError as exc:
            raise GRPCError(GRPCStatus.UNAVAILABLE, str(exc)) from exc
        except Exception as exc:
            logger.exception(
                "Unexpected error in run_precommit_check_for_task: "
                "task_id=%s vm_id=%s",
                req.task_id, req.vm_id,
            )
            raise GRPCError(GRPCStatus.INTERNAL, str(exc)) from exc

        return RunPreCommitCheckForTaskResponse(
            exit_code=result.exit_code,
            output=result.output,
        )

    # --- Workspace «Push» policy-gated dispatch (T8.3.4.b.2.b.2) ---

    async def push_for_task(
        self,
        push_for_task_request: PushForTaskRequest,
    ) -> PushForTaskResponse:
        """Run the policy-aware push orchestration for the operator's
        «Push» click.

        Thin gRPC envelope around the ``push_for_task`` glue
        (T8.3.4.b.2.b.1).  The glue chains fresh forge protection
        fetch → forge_login resolver → ``PushPolicyEvaluator`` →
        ``dispatch_push``; on policy violation it raises a typed
        exception that this handler maps to FAILED_PRECONDITION with
        the reason codes serialised into the error message string.

        Status mapping (locked from T8.3.4.b.2.b.1's hand-off note):

          * INVALID_ARGUMENT — empty caller field (vm_id / task_id /
            remote / branch / provider / provider_repo_id), surfaced
            as ``ValueError`` from the glue.
          * FAILED_PRECONDITION — policy refused.  Two distinct
            gloss prefixes disambiguate the violation type:
              - "push blocked by policy: reasons=…" — BLOCK reasons,
                cannot be confirmed away (forge would reject).
              - "push requires confirmations: reasons=…" — delta
                between requires_confirmation and confirmed_reasons,
                operator must tick the missing checkboxes.
              - "push blocked by remote transport: …" — the agent
                reached the remote over SSH (host-key / publickey);
                an `insteadOf` rewrite hijacked the HTTPS push and no
                retry can fix it.
          * UNAVAILABLE — forge / agent / dispatch transient failures.
          * INTERNAL — anything unexpected.
        """
        req = push_for_task_request
        try:
            result = await self._push_glue(
                user_id=req.user_id,
                project_id=req.project_id,
                task_id=req.task_id,
                vm_id=req.vm_id,
                branch=req.branch,
                force_push=req.force_push,
                confirmed_reasons=tuple(req.confirmed_reasons),
                provider=req.provider,
                provider_repo_id=req.provider_repo_id,
                remote=req.remote,
                repo_name=req.repo_name,
            )
        except ValueError as exc:
            # Caller bug — empty required field.  Glue's local
            # validation surfaces here.
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except SmellDeltaViolationError as exc:
            # T-WD-011 — pre-MR critical-smell gate refused.  Same
            # wire-format pattern as the must-convention gate; the
            # api-gateway parser routes on the gloss prefix to emit a
            # distinct 412 detail type.
            raise GRPCError(
                GRPCStatus.FAILED_PRECONDITION,
                _format_smell_delta_error(exc.violations),
            ) from exc
        except PolicyBlockedError as exc:
            # BLOCK reasons cannot be confirmed away — forge would
            # reject regardless of operator intent.
            raise GRPCError(
                GRPCStatus.FAILED_PRECONDITION,
                _format_policy_error(_PUSH_BLOCKED_GLOSS, exc.reasons),
            ) from exc
        except PolicyConfirmationsMissingError as exc:
            # Operator hasn't ticked every required reason.  The set
            # carried on the exception is the **delta** — only the
            # unticked ones — so the UI highlights specifically the
            # checkboxes that still need attention.
            raise GRPCError(
                GRPCStatus.FAILED_PRECONDITION,
                _format_policy_error(
                    _PUSH_NEEDS_CONFIRMS_GLOSS, exc.reasons,
                ),
            ) from exc
        except PushDispatchPermanentError as exc:
            # The agent reached the remote over SSH — an ambient `insteadOf`
            # rewrite hijacked the HTTPS push. No retry can fix it, so it must
            # not go out as UNAVAILABLE.
            logger.warning(
                "push_for_task: non-retryable remote-transport failure "
                "task_id=%s vm_id=%s branch=%s: %s",
                req.task_id, req.vm_id, req.branch, exc,
            )
            raise GRPCError(
                GRPCStatus.FAILED_PRECONDITION,
                f"{_PUSH_REMOTE_TRANSPORT_GLOSS}: {exc}",
            ) from exc
        except (BranchProtectionFetchError, PushDispatchError) as exc:
            # Forge unreachable / agent dispatch failed / forge
            # rejected the push.  Operator clicks retry.
            #
            # LOGGED, not just re-raised. Until 2026-08-21 this branch was
            # silent: the reason a push failed existed only in the audit_log
            # payload, so `docker logs rag-service` showed nothing at all
            # while an operator was staring at a bare 503.
            logger.warning(
                "push_for_task failed: task_id=%s vm_id=%s branch=%s: %s",
                req.task_id, req.vm_id, req.branch, exc,
            )
            raise GRPCError(GRPCStatus.UNAVAILABLE, str(exc)) from exc
        except Exception as exc:
            logger.exception(
                "Unexpected error in push_for_task: task_id=%s vm_id=%s "
                "branch=%s",
                req.task_id, req.vm_id, req.branch,
            )
            raise GRPCError(GRPCStatus.INTERNAL, str(exc)) from exc

        return PushForTaskResponse(
            pushed_sha=result.pushed_sha, remote_ref=result.remote_ref,
            protection_unreadable_because=result.protection_unreadable_because,
        )

    # --- Workspace «Create MR» orchestration (T8.4) ---

    async def create_mr_for_task(
        self,
        create_mr_for_task_request: CreateMrForTaskRequest,
    ) -> CreateMrForTaskResponse:
        """Run the «Create MR» orchestration for the operator's click.

        Thin gRPC envelope around the ``create_mr_for_task`` glue
        (T8.4).  The glue chains forge ``CreateMR`` → state ``SetTaskMR``
        (best-effort) → state ``UpdateTask`` (best-effort) → audit row;
        once the forge call succeeds the handler returns success
        regardless of state-service health (the polling sweep eventually
        catches up).

        Status mapping:

          * INVALID_ARGUMENT — empty caller field (any required
            user_id / project_id / task_id / provider /
            provider_repo_id / source_branch / target_branch / title),
            surfaced as ``ValueError`` from the glue or dispatcher.
          * ALREADY_EXISTS — step-0 idempotency pre-check found a
            non-empty ``mr_provider_id`` on the task row
            (``MRAlreadyExistsError``); api-gateway → 409.  The error
            message embeds the existing MR identity so the UI can
            render "view MR" without an extra fetch.
          * NOT_FOUND / UNAVAILABLE / etc. — propagated verbatim from
            the step-0 ``GetTask`` call when state-service surfaces a
            ``GRPCError``.  Operator sees 404 for a stale task row and
            503 for a state-service outage instead of a misleading 500.
          * UNAVAILABLE — forge unreachable, OAuth resolution failed,
            forge rejected create (translated from
            ``CreateMrDispatchError``).
          * INTERNAL — anything unexpected.
        """
        req = create_mr_for_task_request
        try:
            result = await self._create_mr_glue(
                user_id=req.user_id,
                project_id=req.project_id,
                task_id=req.task_id,
                provider=req.provider,
                provider_repo_id=req.provider_repo_id,
                source_branch=req.source_branch,
                target_branch=req.target_branch,
                title=req.title,
                description=req.description,
                repo_name=req.repo_name,
            )
        except MRAlreadyExistsError as exc:
            # Double-click / replay protection (T8.5.followup-b).
            # The exception's __str__ carries the existing MR identity
            # ("task X already has MR !42 (https://...)") so the
            # api-gateway can surface it verbatim in the 409 body.
            raise GRPCError(GRPCStatus.ALREADY_EXISTS, str(exc)) from exc
        except GRPCError:
            # The step-0 GetTask pre-check (T8.5.followup-b) propagates
            # state-service ``GRPCError`` verbatim — NOT_FOUND (task
            # hard-deleted mid-flight) should reach the api-gateway as
            # 404, UNAVAILABLE (state-service flap) as 503.  Without
            # this re-raise the catch-all ``except Exception`` below
            # would collapse both to INTERNAL/500 and the operator
            # would lose the ability to distinguish "stale row" from
            # "infrastructure outage".
            raise
        except ValueError as exc:
            # Caller bug — empty required field.  Glue + dispatcher
            # local validation surfaces here.
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except CreateMrDispatchError as exc:
            # Forge unreachable / forge rejected the create.  Operator
            # clicks retry once the forge stabilises.  api-gateway → 503.
            raise GRPCError(GRPCStatus.UNAVAILABLE, str(exc)) from exc
        except Exception as exc:
            logger.exception(
                "Unexpected error in create_mr_for_task: task_id=%s "
                "provider=%s",
                req.task_id, req.provider,
            )
            raise GRPCError(GRPCStatus.INTERNAL, str(exc)) from exc

        return CreateMrForTaskResponse(
            provider_mr_id=result.provider_mr_id,
            number=result.number,
            web_url=result.web_url,
            mr_state=result.mr_state,
            source_branch=result.source_branch,
            target_branch=result.target_branch,
        )

    # --- User-facing canonical export (T12.1) ---

    async def export_project_knowledge(
        self,
        export_project_knowledge_request: ExportProjectKnowledgeRequest,
    ) -> ExportProjectKnowledgeResponse:
        """Synchronous canonical-JSON export of a project's conventions
        + knowledge subgraph (P12.1, ADR-023 layer 2 reused).

        Thin gRPC envelope around the ``export_project_knowledge`` glue
        (which composes graph-service subgraph fetch + state-service
        author resolution + shared envelope builder).  Status mapping:

          * INVALID_ARGUMENT — empty project_id (caller bug).
          * NOT_FOUND        — ``ProjectNotFoundError`` (project does
            not exist).  api-gateway → 404.
          * UNAVAILABLE      — ``ExportFailedError`` (graph-service or
            state-service transport failure).  api-gateway → 503.
          * INTERNAL         — anything unexpected.

        Ownership is gated at the api-gateway layer BEFORE this RPC is
        dispatched — rag-service is downstream of the auth boundary and
        trusts that callers have proven they own the project.
        """
        req = export_project_knowledge_request
        try:
            result = await self._export_glue(
                req.project_id,
                # Not an authorisation decision — that happened at the gateway —
                # but the identity the draft rule needs one hop down: a draft
                # belongs to its author, and the bundle used to carry everyone's
                # (AF-123). `include_all_drafts` is the gateway's declared
                # admin override, or the backup path's contract.
                caller_user_id=req.caller_user_id,
                all_drafts=req.include_all_drafts,
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except ProjectNotFoundError as exc:
            raise GRPCError(GRPCStatus.NOT_FOUND, str(exc)) from exc
        except ExportFailedError as exc:
            raise GRPCError(GRPCStatus.UNAVAILABLE, str(exc)) from exc
        except Exception as exc:
            logger.exception(
                "Unexpected error in export_project_knowledge: project_id=%s",
                req.project_id,
            )
            raise GRPCError(GRPCStatus.INTERNAL, str(exc)) from exc

        return ExportProjectKnowledgeResponse(
            bundle=result.bundle,
            convention_count=result.convention_count,
            knowledge_entry_count=result.knowledge_entry_count,
            # What the policy withheld. Surfaced rather than swallowed: an export
            # reporting only what it kept invites trusting it for a completeness
            # it never claimed.
            dropped=dict(result.dropped),
        )
