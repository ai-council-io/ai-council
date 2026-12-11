"""A real git repository and a graph double for the branch sweep (ADR-168 gates).

The defect these gates exist for lived in the gap between a fake and git: every earlier test of
the sweep's merge passes replaced ``content_merged_into`` with a function that answered ONE
target in ONE call, so "one target's check" read as a single step — while the real check was
939 candidates and two git processes each, silent for longer than the heartbeat window. So the
merge passes here run on real git, and only the two things a unit test cannot own are doubled:

* **the ranking** (``rank_parent``) — one ranking is the unit ADR-136 beats around, and its own
  cost belongs to that decision; here it answers the true parent without a git process;
* **graph-service** — the inference cache is graph-service's OWN servicer over an in-memory graph
  (``tests.unit.branch_inference_store_double``), so what a batch leaves behind is decided by the
  producer; the branch writes are recorded as the requests the sweep sent.
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from ai_council_proto.ai_council.forge.v1 import ForgeMergeRequest, ListMergedMRsResponse
from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    ListLineCutoffsResponse,
    ListStaleAnchorsResponse,
    ListUnplacedAnchorsResponse,
    PlaceAnchorsRequest,
    PlaceAnchorsResponse,
    ReadmitAnchorsRequest,
    ReadmitAnchorsResponse,
    RecordLineCutoffsRequest,
    RecordLineCutoffsResponse,
    StaleAnchor,
    SyncBranchesRequest,
    SyncBranchesResponse,
    UnplacedLine,
)
from ai_council_shared.git_branches.parents import ParentGuess
from graph_service.audit import NullAuditEmitter
from graph_service.servicer import GraphServiceImpl
from orchestrator_service.activities import sync_branches as mod

from tests.unit.branch_inference_store_double import InferenceGraph

PID = "ad000000-5f57-44b1-ad65-f833eccb8d0f"
REPO = "974bbafa-a1a7-4599-bc97-7fa3733f53b7"

_ENV = {
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_SYSTEM": "/dev/null",
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True, capture_output=True, text=True, env={**os.environ, **_ENV},
    ).stdout.strip()


def commit(repo: Path, name: str, body: str) -> None:
    (repo / name).write_text(body)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"{name}={body}")


def build(repo: Path, *, branches: int, shared: int = 4) -> None:
    """``main``, a ``line`` main never took, ``branches`` branches cut from its tip, and ``sq``.

    Every ``bNN`` carries the ``shared`` commits of ``line`` in its own range against ``main`` —
    the shape that made the content pass re-diff one history once per branch. ``sq`` was
    squash-merged into ``main`` and kept: the one real content merge, so a pass that writes none
    is visibly wrong rather than merely quiet.
    """
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    commit(repo, "base.txt", "base")
    git(repo, "checkout", "-q", "-b", "line")
    for i in range(shared):
        commit(repo, f"line{i}.txt", str(i))
    for b in range(branches):
        git(repo, "checkout", "-q", "-b", f"b{b:02d}", "line")
        commit(repo, f"b{b:02d}.txt", str(b))
    git(repo, "checkout", "-q", "-b", "sq", "main")
    commit(repo, "sq.txt", "squashed")
    git(repo, "checkout", "-q", "main")
    git(repo, "merge", "-q", "--squash", "sq")
    git(repo, "commit", "-qm", "squashed sq")


def vanish(repo: Path, count: int, *, merged: int = 0) -> list[dict[str, str]]:
    """Branches the graph still knows whose refs are gone: the vanished-branch rescue's input.

    The first ``merged`` of them were merged into ``main`` before they went — "merge and delete
    the branch" in one action — so ancestry answers for them and the rescue asks nothing more. The
    rest were abandoned, and the rescue goes on to compare their content. Both shapes are needed:
    a step missing from only one of the two roads is invisible on an input made of the other.
    """
    rows: list[dict[str, str]] = []
    for i in range(count):
        name = f"gone{i}"
        git(repo, "checkout", "-q", "-b", name, "main")
        commit(repo, f"{name}.txt", name)
        rows.append({
            "repo_id": REPO, "name": name, "status": "active",
            "tip_sha": git(repo, "rev-parse", "HEAD"), "parent": "main",
        })
        git(repo, "checkout", "-q", "main")
        if i < merged:
            git(repo, "merge", "-q", "--no-ff", "-m", f"merge {name}", name)
        git(repo, "branch", "-q", "-D", name)
    return rows


class SweepGraph:
    """The graph-service RPCs the sweep makes, with every branch write kept in order."""

    def __init__(self, known: list[dict[str, Any]] | None = None) -> None:
        # Rows as graph-service's listing answers them: strings, and `merge_request` a
        # number (`list_project_branches`, ADR-181).
        self.cache = InferenceGraph()
        self._servicer = GraphServiceImpl(
            repository=self.cache,  # type: ignore[arg-type] — structural: query + write_transaction
            audit=NullAuditEmitter(),
        )
        self.known = known or []
        self.writes: list[SyncBranchesRequest] = []
        self.refuse = False
        #: ADR-167: what ListStaleAnchors answers, the readmissions the sweep sent, and the
        #: count of deferred deletions the graph reports for each authoritative write.
        self.stale: list[StaleAnchor] = []
        self.readmissions: list[ReadmitAnchorsRequest] = []
        #: BR-3.1c: what ListUnplacedAnchors answers, and the placements the sweep sent.
        self.unplaced: list[UnplacedLine] = []
        self.placements: list[PlaceAnchorsRequest] = []
        self.cutoffs: list[RecordLineCutoffsRequest] = []
        self.deferred_answer = 0
        #: forge-service's merged merge requests (``ListMergedMRs``): every stub the sweep makes is
        #: this double, the forge's included, and it answers with the real message.
        self.merged: list[ForgeMergeRequest] = []

    async def get_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        return await self._servicer.get_branch_inference(req)

    async def record_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        return await self._servicer.record_branch_inference(req)

    async def get_branches(self, _req: Any) -> DomainJsonResponse:  # noqa: ANN401
        return DomainJsonResponse(json_payload=json.dumps({"branches": self.known}))

    async def sync_branches(self, req: SyncBranchesRequest) -> SyncBranchesResponse:
        self.writes.append(req)
        if self.refuse and not req.additive:
            return SyncBranchesResponse(refused="refused by the test")
        return SyncBranchesResponse(
            branches_upserted=len(req.branches), edges_written=len(req.merges),
            deletions_deferred=0 if req.additive else self.deferred_answer,
        )

    def merged_response(self) -> ListMergedMRsResponse:
        return ListMergedMRsResponse(mrs=list(self.merged))

    async def list_merged_m_rs(self, _req: Any) -> ListMergedMRsResponse:  # noqa: ANN401
        return self.merged_response()

    async def list_stale_anchors(self, _req: Any) -> ListStaleAnchorsResponse:  # noqa: ANN401
        return ListStaleAnchorsResponse(anchors=list(self.stale))

    async def readmit_anchors(self, req: ReadmitAnchorsRequest) -> ReadmitAnchorsResponse:
        self.readmissions.append(req)
        return ReadmitAnchorsResponse(readmitted=len(req.anchors))

    async def list_unplaced_anchors(self, _req: Any) -> ListUnplacedAnchorsResponse:  # noqa: ANN401
        return ListUnplacedAnchorsResponse(lines=list(self.unplaced))

    async def place_anchors(self, req: PlaceAnchorsRequest) -> PlaceAnchorsResponse:
        self.placements.append(req)
        return PlaceAnchorsResponse(placed=sum(len(p.entry_fqns) for p in req.placements))

    async def list_line_cutoffs(self, _req: Any) -> ListLineCutoffsResponse:  # noqa: ANN401
        return ListLineCutoffsResponse()

    async def record_line_cutoffs(self, req: RecordLineCutoffsRequest) -> RecordLineCutoffsResponse:
        self.cutoffs.append(req)
        return RecordLineCutoffsResponse(forks_recorded=len(req.forks), merges_recorded=len(req.merges))

    def authoritative(self) -> list[SyncBranchesRequest]:
        return [write for write in self.writes if not write.additive]

    def additive(self) -> list[SyncBranchesRequest]:
        return [write for write in self.writes if write.additive]

    def landed(self) -> bool:
        return any(state.get("landed") == "true" for state in self.cache.states.values())


async def _true_parent(_repo_dir: Path, **kw: Any) -> ParentGuess:  # noqa: ANN401
    name = kw["branch"].name
    if name == "main":
        return ParentGuess("", inferred=False, hops=0)
    if name.startswith("b"):
        return ParentGuess("line", inferred=True, hops=1)
    return ParentGuess("main", inferred=True, hops=1)


@contextlib.contextmanager
def sweeping(graph: SweepGraph, clones: Path) -> Iterator[None]:
    """Run the real sweep against *clones* and *graph*; nothing else is faked but the ranking."""
    with patch.object(mod, "create_stub", return_value=(graph, object())), \
         patch.object(mod, "close_channel_safely", AsyncMock()), \
         patch.object(mod, "_known_parents_from_tasks", AsyncMock(return_value={})), \
         patch.object(mod, "rank_parent", _true_parent), \
         patch.object(mod, "settings", SimpleNamespace(
             clones_dir=str(clones),
             graph_service_host="graph:0",
             state_service_host="state:0",
             forge_service_host="forge:0",
         )):
        yield
