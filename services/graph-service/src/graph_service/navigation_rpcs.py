"""Navigation RPCs: the project's tree, search, usages and paths, where a location or a path lands in the
graph, impact, the project graph view and the technologies it uses.
"""

from __future__ import annotations

from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    FindPathRequest,
    FindUsagesRequest,
    GetProjectGraphRequest,
    MapPathsToFqnRequest,
    MapPathsToFqnResponse,
    PathFqnEntry,
    ProjectEntityRequest,
    ProjectRequest,
    ResolveLocationRequest,
    SearchEntitiesRequest,
    TreeRequest,
)
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.config import settings
from graph_service.domain import (
    dependencies,
    graph_view,
    paths,
    search,
    technology,
    tree,
)
from graph_service.domain import repo_roots as repository_roots
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp


class NavigationRpcs:
    """Reading a project's code graph to find one's way in it."""

    _repo: Neo4jRepository

    async def get_tree(self, request: TreeRequest) -> DomainJsonResponse:
        # One page of one level (ADR-161). Both refusals are the caller's to fix, and each says
        # which: a page outside the bounds, or a parent this project's tree does not hold.
        try:
            level = await tree.get_tree_level(
                self._repo, request.project_id,
                parent_fqn=request.parent_fqn,
                offset=request.offset,
                limit=request.limit or tree.TREE_PAGE_DEFAULT,
            )
        except tree.TreePageRefusedError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except tree.TreeParentNotFoundError as exc:
            raise GRPCError(GRPCStatus.NOT_FOUND, str(exc)) from exc
        return _json_resp(level)

    async def get_tree_path(self, request: ProjectEntityRequest) -> DomainJsonResponse:
        return _json_resp(await tree.get_tree_path(self._repo, request.project_id, request.fqn))

    async def get_entity_detail(
        self, request: ProjectEntityRequest,
    ) -> DomainJsonResponse:
        result = await tree.get_entity_detail(
            self._repo, request.project_id, request.fqn,
        )
        return _json_resp(result)

    async def search_entities(
        self, request: SearchEntitiesRequest,
    ) -> DomainJsonResponse:
        try:
            found = await search.search_entities(
                self._repo, request.project_id, request.query,
                limit=request.limit or 30,
                label=request.label,
                filters=dict(request.filters) if request.filters else None,
            )
        except search.SearchRefusedError as exc:
            # A filter the search cannot apply is the caller's to fix, and the sentence says how.
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return _json_resp(found)

    async def find_usages(self, request: FindUsagesRequest) -> DomainJsonResponse:
        return _json_resp(await search.find_usages(
            self._repo, request.project_id, request.fqn,
            limit=request.limit or 50, exclude_tests=request.exclude_tests,
        ))

    async def find_path(self, request: FindPathRequest) -> DomainJsonResponse:
        return _json_resp(await paths.find_path(
            self._repo, request.project_id, request.from_fqn, request.to_fqn,
            rels=list(request.rels) or None, max_depth=request.max_depth or 8,
        ))

    async def resolve_location(
        self, request: ResolveLocationRequest,
    ) -> DomainJsonResponse:
        # The repository roots are what let the resolver read the caller's spelling against the
        # one the project stores, the same way every other path road reads them (ADR-148).
        return _json_resp(await search.resolve_location(
            self._repo, request.project_id, request.file_path, request.line,
            repo_roots=await repository_roots.repo_roots(
                settings.state_service_host, request.project_id,
            ),
        ))

    async def map_paths_to_fqn(
        self, map_paths_to_fqn_request: MapPathsToFqnRequest,
    ) -> MapPathsToFqnResponse:
        # Typed response (not DomainJsonResponse) — task-workspace-service
        # consumes this often enough that the JSON envelope would just be
        # noise.  See ADR-034 for the contract.
        #
        # Only the project's BASE layer: this RPC carries no reader's branch, so whether a path
        # counts as KNOWN is decided against the base graph. That is ADR-034's deliberate phase
        # boundary ("honestly conservative" for a file that exists only on a branch) and not a
        # statement about SPELLING, which the resolver now reads whatever the caller sent.
        req = map_paths_to_fqn_request
        result = await search.map_paths_to_fqn(
            self._repo, req.project_id, list(req.paths),
            repo_roots=await repository_roots.repo_roots(
                settings.state_service_host, req.project_id,
            ),
        )
        return MapPathsToFqnResponse(entries=[
            PathFqnEntry(
                path=entry["path"],
                fqns=list(entry["fqns"]),
                stored_path=entry["stored_path"],
                ambiguous=list(entry["ambiguous"]),
            )
            for entry in result["entries"]
        ])

    async def get_impact(self, request: ProjectEntityRequest) -> DomainJsonResponse:
        return _json_resp(await dependencies.get_impact(
            self._repo, request.project_id, request.fqn,
        ))

    async def get_project_graph(
        self, request: GetProjectGraphRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await graph_view.get_project_graph(
            self._repo, request.project_id,
            level=request.level or "package",
            depth=request.depth or 2,
            start_fqn=request.start_fqn or None,
            include_tests=request.include_tests,
        ))

    # --- Graph-boundary reads (ADR-078) -----------------------------------
    #
    # Each of these replaces Cypher that used to be written in api-gateway,
    # rag-service or the orchestrator and shipped through the generic `Query`
    # RPC. The projections live with the schema they read; what the rows MEAN
    # stays with the caller.

    async def get_technologies(self, request: ProjectRequest) -> DomainJsonResponse:
        return _json_resp(await technology.get_technologies(
            self._repo, request.project_id,
        ))
