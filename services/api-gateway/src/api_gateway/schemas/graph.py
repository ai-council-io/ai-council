from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class GraphNode(BaseModel):
    """A node in the graph response."""

    id: str
    fqn: str
    label: str
    node_type: str
    properties: dict[str, object] = Field(default_factory=dict)


class GraphEdge(BaseModel):
    """An edge in the graph response."""

    source: str
    target: str
    edge_type: str
    weight: float = 1.0


class CallCoverageItem(BaseModel):
    """What a missing call edge means in one language the answer shows (ADR-158).

    ``exact``: an edge where the language's own rules name the function — to each candidate, marked
    ``candidates`` and INFERRED, where they leave several (ADR-197) — so a missing edge is not a missing
    call; ``heuristic``: edges matched by name; ``not_built``: no call edges at all.
    """

    language: str
    coverage: Literal["exact", "heuristic", "not_built"]
    note: str


class GraphDataResponse(BaseModel):
    """Graph data for visualization."""

    nodes: list[GraphNode] = []
    edges: list[GraphEdge] = []
    #: The node the ego view is centred on, as graph-service RESOLVED it.
    #: Undeclared here, pydantic drops it and the renderer silently loses the
    #: only way to tell which node the user asked about — the caller's own
    #: `start_fqn` is a shortened form that matches no returned fqn.
    #: Empty for the whole-project view, which has no centre.
    start_fqn: str = ""
    #: At a level that reads CALLS: what a missing call edge means for each language shown.
    #: Empty at a level that reads no calls. Undeclared, it would be dropped here and an empty
    #: neighbourhood would read as "calls nothing" in a language whose calls are not built.
    call_coverage: list[CallCoverageItem] = Field(default_factory=list)


class ProjectStatsResponse(BaseModel):
    """Project statistics from the graph."""

    total_nodes: int = 0
    total_edges: int = 0
    nodes_by_type: dict[str, int] = Field(default_factory=dict)
    edges_by_type: dict[str, int] = Field(default_factory=dict)
    total_loc: int = 0
    major_smells: int = 0


class SyncBranchesBody(BaseModel):
    """What a caller following a branch pass sends back (ADR-168). The body is optional.

    ``extra="forbid"``: a misspelled field would otherwise be ignored in silence, and the caller
    would start a new pass while believing it was following the old one.
    """

    model_config = ConfigDict(extra="forbid")

    #: The run a previous answer named. Set, the route asks about THAT run and starts nothing —
    #: "start or join" cannot follow a run, because a run that died is closed and asking again
    #: started a new pass the screen then reported on as if it were the first.
    follow_run_id: str = ""
