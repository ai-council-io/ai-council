"""Quality RPCs: requirement coverage, drift, architecture and patterns, the unified problem feed and its
lines, analysis sources, fitness functions, and the architecture as of an instant with its overlay lag.
"""

from __future__ import annotations

import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ArchitectureAsOfRequest,
    DomainJsonResponse,
    FindingsRequest,
    GetRequirementCoverageRequest,
    GetRequirementCoverageResponse,
    ProblemKindsRequest,
    ProblemsByKindRequest,
    ProjectRequest,
    RequirementCoverageRow,
    RequirementDuplicateNumber,
    RequirementEntryRef,
    RequirementTestRef,
    RequirementUnknownReference,
    RiskiestProblemsRequest,
)
from ai_council_shared.versioned_edges import VERSIONED_EDGE_KINDS
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.config import settings
from graph_service.domain import (
    architecture,
    branches,
    component_vocabulary,
    drift,
    edge_versioning,
    quality,
    requirement_coverage,
    visibility,
)
from graph_service.domain import repo_roots as repository_roots
from graph_service.line_scope import _line_scope
from graph_service.project_summary_rpcs import kept_answer
from graph_service.reader_overlay import _overlay_of
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp

logger = logging.getLogger(__name__)


class QualityRpcs:
    """What a project's analysis says about its code, and how its architecture looked at an instant."""

    _repo: Neo4jRepository

    async def get_requirement_coverage(
        self, get_requirement_coverage_request: GetRequirementCoverageRequest,
    ) -> GetRequirementCoverageResponse:
        """Which requirements no test covers, and every break in the tracing (KC-2.13, R-KR-45).

        The breaks are the domain's (`CoverageReport.breaks`), sent as lists: a reader shows them,
        it does not decide them again.
        """
        req = get_requirement_coverage_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        report = await requirement_coverage.coverage_for(self._repo, req.project_id)
        breaks = report.breaks()
        return GetRequirementCoverageResponse(
            requirements=[
                RequirementCoverageRow(
                    id=r.id, fqn=r.fqn, title=r.title, status=r.status,
                    tests=[RequirementTestRef(path=t.path, test=t.test, line=t.line) for t in r.tests],
                    items=[RequirementEntryRef(fqn=i.fqn, title=i.title, status=i.status) for i in r.items],
                )
                for r in report.requirements
            ],
            unknown_references=[
                RequirementUnknownReference(id=u.id, path=u.path, test=u.test, line=u.line)
                for u in report.unknown_references
            ],
            duplicates=[
                RequirementDuplicateNumber(
                    id=d.id, entries=[RequirementEntryRef(fqn=e.fqn, title=e.title) for e in d.entries],
                )
                for d in report.duplicates
            ],
            untested=breaks["untested"],
            unnamed=breaks["unnamed"],
            no_open_item=breaks["no_open_item"],
            items_without_status=[
                RequirementEntryRef(fqn=i.fqn, title=i.title, status=i.status) for i in report.items_without_status
            ],
            tested_but_not_implemented=list(report.tested_but_not_implemented),
            unreadable_files=list(report.unreadable_files),
            untested_unknown=report.untested_unknown(),
            reason=report.reason,
            items_read=report.items_read,
        )

    async def get_drift(self, request: ProjectRequest) -> DomainJsonResponse:
        return _json_resp(await drift.get_drift(self._repo, request.project_id))

    async def get_architecture(self, request: ProjectRequest) -> DomainJsonResponse:
        return _json_resp(await architecture.get_architecture(
            self._repo, request.project_id,
        ))

    async def get_component_vocabulary(self, request: ProjectRequest) -> DomainJsonResponse:
        """The names a defect's component tag may use without being called foreign (ADR-234, DF-7.3)."""
        return _json_resp(await component_vocabulary.read(
            self._repo, request.project_id,
            repo_roots=await repository_roots.repo_roots(settings.state_service_host, request.project_id),
        ))

    async def get_patterns(self, request: ProjectRequest) -> DomainJsonResponse:
        return _json_resp(await architecture.get_patterns(
            self._repo, request.project_id,
        ))

    async def get_findings(self, request: FindingsRequest) -> DomainJsonResponse:
        # The same lines as the rest of the feed, from the same helper: a review
        # finding lives only in its branch's overlay, so a caller naming no branch
        # reads the base alone and one naming a branch reads base + that line.
        return await kept_answer(self._repo, "findings", request, lambda: self._findings(request))

    async def _findings(self, request: FindingsRequest) -> object:
        return await quality.get_findings(
            self._repo, request.project_id,
            scopes=await self._feed_scopes(request.project_id, request),
        )

    async def get_analysis_sources(
        self, request: ProjectRequest,
    ) -> DomainJsonResponse:
        # Surface connected-but-not-yet-pulled externals too, so the UI can opt a
        # project into a freshly-connected source (ADR-040 optionality bootstrap).
        connected = await quality.list_connected_external_sources(
            settings.state_service_host,
        )
        return _json_resp(await quality.get_analysis_sources(
            self._repo, request.project_id, connected,
        ))

    async def _feed_scopes(self, project_id: str, request: object) -> list[str] | None:
        """The lines the unified problem feed spans for this request.

        One helper for all three feed RPCs because they ask one question, and two
        implementations of one question drift — invisibly, since both look right in
        isolation. It reads `branch`/`repo_id` structurally rather than by message
        type: the three requests are three messages and the fields mean the same
        thing on each.

        `None` (no branch named) leaves the domain on the base alone, which is what
        every caller got before this parameter existed.
        """
        branch = str(getattr(request, "branch", "") or "")
        # `"*"` is the reading tools' ALL-BRANCHES sentinel, not a branch name.
        # Composing `overlay/branch/<repo>/*` would address a scope no write has
        # ever used, so the branch half would come back empty while the answer
        # claimed to span a line. The feed has no all-branches form — that would
        # be a union over every overlay, a different question with a different
        # denominator — so the sentinel reads as the base, and every row still
        # says `origin: base`, which is what tells the reader no branch was read.
        if not branch or branch == "*":
            return None
        repo_id = str(getattr(request, "repo_id", "") or "")
        if repo_id:
            return [project_id, _line_scope(project_id, branch=branch, repo_id=repo_id)]

        # No repository named. `branch_overlay_key` REFUSES half an address, so
        # composing one here raised `ValueError` and the whole feed came back
        # empty with a 200 — a failure dressed as "this project is clean".
        # Found by the peer session `ai-council-2d`, whose control was the one my
        # own three could not be: they read a project with NO base findings, so
        # "base -> 0" was expected and could not go red on this axis. Theirs read
        # a project with 3 276 of them, and 127 kinds became 0.
        #
        # A branch with no repository binds to EVERY repository that has a branch
        # by that name — the rule the knowledge road already applies
        # (`knowledge/decision/e6d72ab05f4d48a293542c0c1dd081a6`), and for its
        # reason: two repositories of one project routinely both call it `main`.
        # A branch the graph has never seen resolves to nothing and the answer is
        # the base alone, reported rather than refused: every row then says
        # `origin: base`, which is what tells the reader no branch rows arrived.
        rows = await self._repo.query(
            "MATCH (b:Branch {project_id: $pid, name: $branch}) "
            "RETURN DISTINCT b.repo_id AS repo_id",
            pid=project_id, branch=branch,
        )
        overlays = [
            _line_scope(project_id, branch=branch, repo_id=str(row["repo_id"]))
            for row in rows if row.get("repo_id")
        ]
        return [project_id, *overlays]

    async def get_problem_kinds(
        self, request: ProblemKindsRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await quality.get_problem_kinds(
            self._repo, request.project_id,
            scopes=await self._feed_scopes(request.project_id, request),
        ))

    async def get_problems_by_kind(
        self, request: ProblemsByKindRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await quality.get_problems_by_kind(
            self._repo, request.project_id,
            quality.KindPage(request.kind, request.offset, request.limit),
            scopes=await self._feed_scopes(request.project_id, request),
        ))

    async def get_riskiest_problems(
        self, request: RiskiestProblemsRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await quality.get_riskiest_problems(
            self._repo, request.project_id, request.limit,
            scopes=await self._feed_scopes(request.project_id, request),
        ))

    async def get_fitness_functions(
        self, request: ProjectRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await quality.get_fitness_functions(
            self._repo, request.project_id,
        ))

    async def get_architecture_as_of(
        self, architecture_as_of_request: ArchitectureAsOfRequest,
    ) -> DomainJsonResponse:
        """How the architecture looked at an instant, and what changed since (AM-9.2, ADR-064).

        Reading is a point in `(line, moment)`: `read_layers` answers the first coordinate and
        the half-open interval answers the second. The two filters do not know about each
        other, which is ADR-063's position on the axes, held here rather than restated.
        """
        req = architecture_as_of_request
        kinds = list(req.kinds) or list(VERSIONED_EDGE_KINDS)
        try:
            at = edge_versioning.normalise_instant(req.at, default_now=True)
            compare_to = (
                edge_versioning.normalise_instant(req.compare_to) if req.compare_to else ""
            )
        except edge_versioning.InstantError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc

        layers = await visibility.read_layers(
            self._repo,
            project_id=req.project_id,
            repo_id=req.repo_id,
            branch=req.branch,
            task_id=req.task_id,
        ) if settings.branch_scoped_reads else [
            visibility.ReadLayer(scope=req.project_id, kind="base"),
        ]

        slices: list[edge_versioning.LayerSlice] = []
        compare_slices: list[edge_versioning.LayerSlice] = []
        per_layer_bounds: list[dict[str, Any]] = []
        for layer in layers:
            rows = await edge_versioning.edges_as_of(self._repo, layer.scope, at, kinds)
            slices.append(edge_versioning.LayerSlice(
                scope=layer.scope, kind=layer.kind, branch=layer.branch, rows=tuple(rows),
            ))
            per_layer_bounds.append(
                await edge_versioning.history_bounds(self._repo, layer.scope),
            )
            if compare_to:
                other = await edge_versioning.edges_as_of(
                    self._repo, layer.scope, compare_to, kinds,
                )
                compare_slices.append(edge_versioning.LayerSlice(
                    scope=layer.scope, kind=layer.kind, branch=layer.branch,
                    rows=tuple(other),
                ))

        return _json_resp(edge_versioning.summarise_as_of(
            at=at,
            slices=slices,
            bounds=edge_versioning.merge_bounds(per_layer_bounds),
            kinds=kinds,
            branch=req.branch,
            compare_to=compare_to,
            compare_slices=compare_slices,
            horizon=edge_versioning.retention_horizon(
                settings.edge_history_retention_days,
            ),
            overlay=await self._overlay_lag(req.project_id, req.branch, req.repo_id),
        ))

    async def _overlay_lag(
        self, project_id: str, branch: str, repo_id: str,
    ) -> dict[str, str] | None:
        """How far behind the branch's overlay is, and mark that somebody asked.

        This is where the branch axis of an answer meets the reader. Two things happen at once
        and neither works alone:

        * the lag is READ, so the answer can say it rather than presenting a slice measured
          against a base that moved months ago as if it were current (AF-66/AF-67);
        * the demand is WRITTEN, so the refresh sweep computes overlays for branches people
          actually ask about instead of for every branch a mirror happens to carry. Recency is
          only a proxy for "somebody cares"; this read is the evidence.

        Never fails the answer. A branch we cannot place, a repository we cannot disambiguate,
        a graph that will not answer — all mean "no lag information", which the summariser
        renders as no note at all rather than as a claim of freshness.

        It orders and does not stamp the reader: the stamp belongs to the path roads
        (`_reader_on_line`, KR-20), the one point a developer's reads converge on.
        """
        placed = await _overlay_of(self._repo, project_id, branch, repo_id)
        if placed is None:
            return None
        resolved_repo, lag = placed
        if lag.get("stale") != "true" or lag.get("is_base") == "true":
            return None
        try:
            # Through the order, not the bare mark: a lagging overlay on a merged or
            # never-pushed line is not work, and marking it would be a write no pass reads.
            await branches.order_overlay(
                self._repo, project_id=project_id, repo_id=resolved_repo, name=branch,
            )
        except Exception:
            # A lost demand mark costs one sweep of latency. Failing the read would cost the
            # answer, which is the thing the reader actually asked for.
            logger.warning(
                "could not mark overlay demand for %s@%s", branch, project_id, exc_info=True,
            )
        return lag
