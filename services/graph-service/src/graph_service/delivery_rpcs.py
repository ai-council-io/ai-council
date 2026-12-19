"""Context and delivery RPCs: the rules, knowledge and context that reach a reader of a path or an
entity, and the rebinds of a project's knowledge and entities. Every road that starts from a path
resolves it through ``domain/file_scope`` (ADR-186).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    ConventionsForPathsRequest,
    DomainJsonResponse,
    GetEntityContextRequest,
    ProjectEntityRequest,
    ProjectRequest,
    RebindEntitiesRequest,
    ResolveEntityFilesRequest,
    ResolveFilePathsRequest,
)
from ai_council_shared.knowledge_redelivery import REDELIVERY_WINDOW_MAX_MINUTES
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.config import settings
from graph_service.domain import (
    branches,
    claim_delivery,
    context,
    conventions,
    entity,
    file_scope,
    search,
    visibility,
)
from graph_service.domain import repo_roots as repository_roots
from graph_service.domain.fqn import resolve_fqn
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.knowledge import reads as knowledge_reads
from graph_service.domain.redelivery import held_within
from graph_service.reader_overlay import _overlay_of
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp

logger = logging.getLogger(__name__)


#: How long one path read's check of a branch's overlay stands for the next read of that branch
#: in this process (`GraphServiceImpl._order_overlay_for_reader`). The hook reads on every Read
#: and Edit, so a check per read would put a write per read on one `:Branch` node; ten minutes
#: holds it to six per hour per branch while keeping the demand of a branch still in use recent —
#: the pass (hourly) builds asked-about overlays newest demand first.
READER_DEMAND_REFRESH_S = 600.0


def _entity_reader(request: ProjectEntityRequest | GetEntityContextRequest) -> visibility.ReaderLine:
    """Where the reader of an entity read stands, as its request states it. ``task_id`` is not read here: on this
    request it names a writer's stand (``approve``), and the entity reads have never taken one."""
    return visibility.ReaderLine(branch=request.branch, repo_id=request.repo_id, base=request.base)


async def _reader_on_line(repo: Neo4jRepository, project_id: str, branch: str, repo_id: str) -> None:
    """What a path read on ``branch`` writes (KR-20): the reader's stamp on every visit, the overlay fresh
    or not, and the order when it lags — one read of the line for both (`branches.mark_reader_seen`, which
    says why the stamp is not the order).

    The task `GraphServiceImpl._order_overlay_for_reader` starts and nobody awaits: it never fails the read
    it follows, and a write that did not land is logged at WARNING with its cause. Losing a stamp costs the
    line at most the window until the next read; failing the read costs the answer.
    """
    placed = await _overlay_of(repo, project_id, branch, repo_id)
    if placed is None:
        return
    resolved_repo, lag = placed
    try:
        await branches.mark_reader_seen(
            repo, project_id=project_id, repo_id=resolved_repo, name=branch,
            overlay_lags=lag.get("stale") == "true" and lag.get("is_base") != "true",
        )
    except Exception:
        logger.warning("could not record the reader on %s@%s", branch, project_id, exc_info=True)


class DeliveryRpcs:
    """What reaches a reader of a path or an entity, over the servicer's repository.

    The reader-demand cache is declared here and created by the assembled class's ``__init__``.
    """

    _repo: Neo4jRepository
    _reader_demand_checked: dict[tuple[str, str, str], float]
    _reader_demand_tasks: set[asyncio.Task[Any]]

    async def get_entity_context(
        self, request: GetEntityContextRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await entity.get_entity_context(
            self._repo,
            request.project_id,
            request.fqn,
            caller_user_id=request.caller_user_id,
            scope=entity.EntityContextScope(
                repo_roots=await repository_roots.repo_roots(settings.state_service_host, request.project_id),
                line=_entity_reader(request),
                apply_branch_scope=settings.branch_scoped_reads,
            ),
        ))

    async def resolve_fqn(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        resolved = await resolve_fqn(
            request.fqn, request.project_id, self._repo,
        )
        return _json_resp({"fqn": resolved})

    async def rebind_knowledge(
        self, request: ProjectRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await knowledge_linking.rebind_all_knowledge(
            self._repo, request.project_id,
        ))

    async def rebind_entities(
        self, rebind_entities_request: RebindEntitiesRequest,
    ) -> DomainJsonResponse:
        """Re-bind conventions and knowledge for the entities of one edited file.

        Called by the incremental path, which re-creates a file's nodes on
        every edit (dropping their inbound APPLIES_TO/DOCUMENTS edges) and
        creates them for the first time when the file is new.
        """
        req = rebind_entities_request
        fqns = list(req.fqns)
        return _json_resp({
            "conventions": await conventions.rebind_conventions_for_entities(
                self._repo, req.project_id, fqns,
            ),
            "knowledge": await knowledge_linking.link_knowledge_for_entities(
                self._repo, req.project_id, fqns,
            ),
        })

    async def get_conventions_for_path(
        self, conventions_for_path_request: ConventionsForPathRequest,
    ) -> DomainJsonResponse:
        """Conventions reaching one file, seen from the reader's branch.

        The layers are resolved HERE rather than inside the domain call because
        the same resolution serves knowledge reads, and two independent notions
        of "which layers can this reader see" would drift apart — one of them
        silently, since both return plausible answers.

        Gated on the same ``branch_scoped_reads`` lever as every other branch
        behaviour. Widening delivery takes no rule away from anyone, so it is
        safe on its own merits; the lever is about keeping the branch model one
        switch rather than N, so an operator never has half of it on.
        """
        req = conventions_for_path_request
        audiences, scopes, roots = await self._delivery_reader(
            project_id=req.project_id, branch=req.branch, repo_id=req.repo_id,
            reader_audience=req.reader_audience,
        )
        return _json_resp(await conventions.get_conventions_for_path(
            self._repo, req.project_id, req.file_path,
            caller_user_id=req.caller_user_id,
            scopes=scopes,
            audiences=audiences,
            repo_roots=roots,
        ))

    async def get_conventions_for_paths(
        self, conventions_for_paths_request: ConventionsForPathsRequest,
    ) -> DomainJsonResponse:
        """The conventions of many files for one reader, in one read (ADR-169).

        The batched form of `get_conventions_for_path`: the same reader and layers resolved
        in the same place (`_delivery_reader`), and the same domain function, which answers a
        single path as a batch of one. The answer names every distinct rule ONCE and, per path,
        the rules that reach it with the road that delivered them — a review of thousands of
        files shares one rulebook, and repeating it per file would make the response grow with
        files × rules instead of files + rules.
        """
        req = conventions_for_paths_request
        audiences, scopes, roots = await self._delivery_reader(
            project_id=req.project_id, branch=req.branch, repo_id=req.repo_id,
            reader_audience=req.reader_audience,
        )
        per_path = await conventions.get_conventions_for_paths(
            self._repo, req.project_id, list(req.file_paths),
            caller_user_id=req.caller_user_id,
            scopes=scopes,
            audiences=audiences,
            repo_roots=roots,
        )
        return _json_resp(conventions.pack_rules_by_path(per_path))

    async def _delivery_reader(
        self, *, project_id: str, branch: str, repo_id: str, reader_audience: str,
    ) -> tuple[Sequence[str], list[str] | None, Sequence[str]]:
        """Who is reading and which layers they see: ``(audiences, scopes, repo_roots)``.

        One place for both path roads, because two independent notions of "which layers can
        this reader see" drift apart silently — both return plausible answers.

        The audience is resolved FIRST, before any read: an unknown reader role is the
        caller's mistake, and answering it with the authoring rulebook would hand a review
        runner a set that looks healthy and signs the wrong rules into every unit fingerprint
        it computes. Refusing costs one round trip; coercing costs a run nobody can tell was
        wrong.

        A reader standing on a branch is also the evidence that its overlay is wanted (ADR-075),
        so this is where a path read orders a lagging one — see `_order_overlay_for_reader`.
        """
        try:
            audiences = conventions.delivery_audiences_for_reader(reader_audience)
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc

        scopes: list[str] | None = None
        if settings.branch_scoped_reads and branch:
            layers = await visibility.read_layers(
                self._repo, project_id=project_id, repo_id=repo_id, branch=branch,
            )
            scopes = [layer.scope for layer in layers]
            self._order_overlay_for_reader(project_id=project_id, repo_id=repo_id, branch=branch)
        # A path glob is read from the repository root, whichever spelling the caller sent
        # (ADR-148); the roots are the project's repository names.
        roots = await repository_roots.repo_roots(settings.state_service_host, project_id)
        return audiences, scopes, roots

    def _order_overlay_for_reader(self, *, project_id: str, repo_id: str, branch: str) -> None:
        """Record the reader on the branch a path read just served, and order the rebuild of its
        overlay when it lags — without the read waiting.

        **Two writes on the read path, on purpose, and the reader is the evidence (KR-20).** Every path
        read on a line meets here (`_delivery_reader`): the Read/Edit hook, `check_conventions_before_editing`
        and a code review's rule read (seen stamping live 2026-10-27), so a reader is seen once. The STAMP
        (`branches.mark_reader_seen` → ``reader_seen_at``) is written on every visit past the
        throttle, the overlay fresh or not; its reader is `branches.worked_on`, which serves a line
        somebody reads on for the activity window — the overlay refresh and the knowledge review
        alike. The ORDER (``overlay_demanded_at``) only when the overlay lags; its reader is the
        branch-overlay pass, which builds asked-about overlays first and clears the order when it
        builds. Until KR-20 the order was the only write here, and the review read it as "somebody
        works on this line" — true only between the read and the build.

        Why the order exists: the review orders its own branch (`DemandBranchOverlay`); a developer
        has only the reads, and until these ordered anything, an overlay built under an old recipe
        stayed old for as long as nobody reviewed its branch. Measured 2026-09-30 on the stand,
        active non-base branches with an overlay: recipe "" (older than every recipe) 62, all at
        their tip and none demanded; behind their tip 25 —
        ``MATCH (b:Branch) WHERE coalesce(b.overlay_sha,'') <> '' AND coalesce(b.is_base,'false')
        <> 'true' AND coalesce(b.status,'active') = 'active' RETURN coalesce(b.overlay_recipe,''),
        b.overlay_sha = b.tip_sha, b.overlay_demanded_at IS NOT NULL, count(*)``.

        **What it does not do.** It never makes the read wait and never fails it: the work is a task
        of its own (`_reader_on_line`, which catches and logs everything), and the answer the read
        returns does not say the overlay lags — `architecture_as_of` does, these roads do not. It
        visits a branch at most once per :data:`READER_DEMAND_REFRESH_S` per process, so a restart
        forgets the window (one more visit), two replicas visit twice, and the stamp on a line in use
        is up to ten minutes old. A line no pass builds — merged, deleted, the base line — gets
        neither write (`branches.why_no_pass_builds`); a line the graph does not hold yet gets
        nothing, and the first read after the pass that brings it in stamps it.
        """
        now = time.monotonic()
        key = (project_id, repo_id, branch)
        checked = self._reader_demand_checked.get(key)
        if checked is not None and now - checked < READER_DEMAND_REFRESH_S:
            return
        self._reader_demand_checked = {
            seen: at for seen, at in self._reader_demand_checked.items()
            if now - at < READER_DEMAND_REFRESH_S
        }
        self._reader_demand_checked[key] = now
        task = asyncio.create_task(_reader_on_line(self._repo, project_id, branch, repo_id))
        self._reader_demand_tasks.add(task)
        task.add_done_callback(self._reader_demand_tasks.discard)

    async def get_context_for_path(
        self, conventions_for_path_request: ConventionsForPathRequest,
    ) -> DomainJsonResponse:
        req = conventions_for_path_request
        # This RPC serves ONE audience, and says so rather than ignoring the
        # field. The message is shared with `GetConventionsForPath`, so
        # `reader_audience` is expressible here — and `context.get_context_for_path`
        # asks for `AUTHORING_DELIVERY_AUDIENCES` unconditionally, because this is
        # the Read/Edit hooks' channel. A review runner sending "review" would
        # therefore get the authoring rulebook back with nothing to say so: the
        # "the field exists and is unused" shape this project has already paid
        # for once (check_freshness held a `branch` it never passed).
        if req.reader_audience:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "GetContextForPath serves the authoring channel and takes no "
                "reader_audience; ask GetConventionsForPath with "
                "reader_audience='review' for the review rulebook",
            )
        # What the reader holds, so the answer need not repeat itself — said by the hook that
        # showed it (KC-0.1), applied here before the payload is built, so the response and the
        # delivery record the gateway writes from it describe the same thing by construction.
        # The reader's own window when they named one (ADR-157), the installation's otherwise.
        # Absent and 0 differ — 0 is "never withhold" — which is why the field is optional.
        window_minutes = settings.knowledge_redelivery_window_minutes
        if req.redelivery_window_minutes is not None:
            if not 0 <= req.redelivery_window_minutes <= REDELIVERY_WINDOW_MAX_MINUTES:
                raise GRPCError(
                    GRPCStatus.INVALID_ARGUMENT,
                    f"redelivery_window_minutes must be between 0 and "
                    f"{REDELIVERY_WINDOW_MAX_MINUTES}, got {req.redelivery_window_minutes}",
                )
            window_minutes = req.redelivery_window_minutes
        held = held_within(req.held, window_minutes)
        # The layers and the roots every path road reads with — the same resolution as
        # `GetConventionsForPath`, so the hook and the review see one branch (`_delivery_reader`).
        _audiences, scopes, roots = await self._delivery_reader(
            project_id=req.project_id, branch=req.branch, repo_id=req.repo_id, reader_audience="",
        )
        return _json_resp(await context.get_context_for_path(
            self._repo, req.project_id, req.file_path,
            caller_user_id=req.caller_user_id,
            line=visibility.ReaderLine(branch=req.branch, repo_id=req.repo_id, base=req.base),
            apply_branch_scope=settings.branch_scoped_reads,
            held=held,
            repo_roots=roots,
            scopes=scopes,
        ))

    async def resolve_file_paths(
        self, resolve_file_paths_request: ResolveFilePathsRequest,
    ) -> DomainJsonResponse:
        """The ``:File`` each path names for its reader — the path roads' own resolution, served.

        ``brief_me_on`` held a resolver of its own in rag-service, one Cypher over the base graph
        matching the target against every FQN, and so answered a path by other rules than the
        hook: no branch layers, no repository roots, an absolute path from a checkout named
        otherwise than its repository found nothing (ADR-186, amended 2026-09-30). This is the
        same `_delivery_reader` and the same `file_scope.anchors_for_paths` every path road
        reads with, and a file is named by the same copy (`file_scope.reader_anchor`).

        What it does not do: resolve anything but files. A directory, a package or an entity
        name answers ``null`` — the caller's own entity lookup stays for those. A path that
        names two files answers ``null`` too, with the candidates under ``ambiguous``.
        """
        req = resolve_file_paths_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "resolve_file_paths: project_id is required")
        _audiences, scopes, roots = await self._delivery_reader(
            project_id=req.project_id, branch=req.branch, repo_id=req.repo_id, reader_audience="",
        )
        ties: dict[str, list[str]] = {}
        found = await file_scope.anchors_for_paths(
            self._repo, list(req.paths), scopes or [req.project_id], roots, ties,
        )
        files: dict[str, dict[str, str] | None] = {}
        for path in dict.fromkeys(req.paths):
            anchors = found.get(path)
            if not anchors:
                files[path] = None
                continue
            anchor = file_scope.reader_anchor(anchors, req.project_id)
            files[path] = {"fqn": anchor.file_fqn, "path": anchor.path, "layer": anchor.layer}
        return _json_resp({"files": files, "ambiguous": ties})

    async def get_knowledge_for_entity(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        """Knowledge documenting one entity, seen from the reader's branch.

        Narrowing is decided by the server's ``branch_scoped_reads`` lever, not
        by the presence of the field: visibility is product policy, and one
        switch beats remembering N call sites (ADR-061 §13).
        """
        return _json_resp(await knowledge_reads.get_knowledge_for_entity(
            self._repo, request.project_id, request.fqn,
            caller_user_id=request.caller_user_id,
            line=_entity_reader(request),
            apply_branch_scope=settings.branch_scoped_reads,
        ))

    async def get_knowledge_for_briefing(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        """The broad, self-ranked set ``brief_me_on`` needs (ADR-061 B2.4.c.2).

        rag-service used to run this query itself through the generic Query RPC,
        which meant the project's main reading tool saw neither branch scope nor
        the draft filter. Both live in the domain, so the query moved here.
        """
        entries = await knowledge_reads.get_knowledge_for_briefing(
            self._repo, request.project_id, request.fqn,
            caller_user_id=request.caller_user_id,
            line=_entity_reader(request),
            apply_branch_scope=settings.branch_scoped_reads,
        )
        # Each entry's position for the reader (KC-2.8), through the road the hook's read takes. A
        # brief delivers, so an archived position's entry — false since it was written — is not
        # handed over (R-KR-26), and R-KR-32 is judged here, over every entry about the target:
        # rag-service keeps only its top ten.
        delivery = await claim_delivery.deliver(
            self._repo, entries, project_id=request.project_id, line=_entity_reader(request),
            apply_branch_scope=settings.branch_scoped_reads,
            # A replacement inherits the replaced entry's place in the brief too (R-KR-25).
            read_inherited=knowledge_reads.briefing_inherited_reader(
                self._repo, request.project_id, request.fqn, caller_user_id=request.caller_user_id,
                line=_entity_reader(request),
                apply_branch_scope=settings.branch_scoped_reads,
            ),
        )
        return _json_resp(claim_delivery.briefing_payload(delivery.entries, delivery.replaced_approach))

    async def resolve_entity_files(
        self, request: ResolveEntityFilesRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await search.resolve_entity_files(
            self._repo, request.project_id, list(request.fqns),
        ))
