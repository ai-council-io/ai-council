"""Branch sync activity — wiring and failure policy (ADR-061, B1.2.c).

git reading is proven in ``tests/unit/test_shared/test_git_branches.py`` against
real repositories; the graph rules in ``tests/unit/test_graph_service/``. What is
left to prove here is what this activity itself decides: which directory each
repository maps to, that a known parent beats an inferred one, and that one bad
repository costs one repository.
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.forge.v1 import ForgeMergeRequest, ListMergedMRsResponse
from ai_council_proto.ai_council.graph.v1 import (
    ListLineCutoffsResponse,
    ListStaleAnchorsResponse,
    ListUnplacedAnchorsResponse,
    SyncBranchesResponse,
)
from ai_council_shared.git_branches.content_merges import ContentMerges
from ai_council_shared.git_branches.parents import ParentGuess
from ai_council_shared.git_branches.reachability import ReachabilityIndex
from ai_council_shared.git_branches.refs import BranchRef, BranchReport
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from orchestrator_service.activities.sync_branches import (
    RepoToSync,
    resolve_repos_to_sync,
    sync_project_branches,
)

from tests.scale_profile import HEADROOM, OVERLAY_PLAN_PATHS

PID = "11111111-1111-1111-1111-111111111111"
REPO_A = "aaaaaaaa-0000-0000-0000-000000000000"
REPO_B = "bbbbbbbb-0000-0000-0000-000000000000"


def _Resp(refused: str = "") -> SyncBranchesResponse:  # noqa: N802 — reads as a type at the call sites
    """The REAL response message, not a hand-written twin of it.

    A twin has to be remembered whenever the sweep starts reporting something new, and the
    field it forgets does not fail as a missing field — ``sync_project_branches`` catches the
    ``AttributeError`` and files it as a per-repository ERROR, which reads like a broken
    repository. Measured here: adding two counters turned five unrelated tests red with
    "api: '_Resp' object has no attribute …".
    """
    return SyncBranchesResponse(branches_upserted=2, edges_written=1, refused=refused)


def _patches(
    *,
    branches: dict[str, list[BranchRef]] | None = None,
    parent: tuple[str, bool] = ("stable", True),
    responses: list[Any] | None = None,
) -> Any:
    """Patch the three seams: git listing, parent inference, and the stub."""
    listing = branches or {}
    stub = AsyncMock()
    stub.sync_branches = AsyncMock(side_effect=responses or [_Resp()] * 10)

    async def _list(repo_dir: Path) -> BranchReport:
        # A report, not a bare list: an empty one now has to say whether git
        # answered. These fixtures always stand for a repository that answered.
        return BranchReport(refs=listing.get(repo_dir.name, []))

    async def _infer(_repo_dir: Path, **_kw: Any) -> ParentGuess:
        # ``rank_parent``, not ``infer_parent``: the sweep needs the winning DISTANCE to compare
        # a moved candidate against a recorded answer (ADR-106), so that is the function it
        # calls. A fake of the projection would never fire, and every branch would come back
        # parentless while the test read as exercising the inference.
        return ParentGuess(parent[0], inferred=parent[1], hops=1)

    @contextlib.contextmanager
    def _inference() -> Iterator[None]:
        # The index is a git read the fake repositories here cannot answer; an index that
        # knows no tip is a real value of the type, and it sends every question to the
        # patched inference unchanged.
        with patch(
            "orchestrator_service.activities.sync_branches.rank_parent", _infer,
        ), patch(
            "orchestrator_service.activities.sync_branches.build_reachability_index",
            AsyncMock(return_value=ReachabilityIndex()),
        ):
            yield

    return (
        patch(
            "orchestrator_service.activities.sync_branches.list_branches", _list,
        ),
        _inference(),
        patch(
            "orchestrator_service.activities.sync_branches.create_stub",
            return_value=(stub, AsyncMock()),
        ),
        patch(
            "orchestrator_service.activities.sync_branches.close_channel_safely",
            AsyncMock(),
        ),
        stub,
    )


@pytest.mark.asyncio
class TestRepositoryMapping:
    async def test_each_repository_is_read_from_its_own_subdirectory(
        self, tmp_path: Path,
    ) -> None:
        """Multi-repo layout (ADR-046): `<clones>/<project>/<repo-name>`. Reading
        the project root for every repository would give each one the other's
        branches."""
        p1, p2, p3, p4, stub = _patches(
            branches={
                "api": [BranchRef("main", "a")],
                "web": [BranchRef("main", "b"), BranchRef("feat/x", "c")],
            },
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            result = await sync_project_branches(
                PID,
                [
                    RepoToSync(name="api", repo_id=REPO_A, default_branch="main"),
                    RepoToSync(name="web", repo_id=REPO_B, default_branch="main"),
                ],
            )

        assert result.repos_synced == 2
        sent = [c.args[0] for c in stub.sync_branches.await_args_list]
        assert [r.repo_id for r in sent] == [REPO_A, REPO_B]
        assert [len(r.branches) for r in sent] == [1, 2]

    async def test_an_empty_repo_name_means_the_project_root(
        self, tmp_path: Path,
    ) -> None:
        """The legacy single-repo layout, still in use for projects created
        before ADR-046."""
        root_name = Path(tmp_path / PID).name
        p1, p2, p3, p4, stub = _patches(
            branches={root_name: [BranchRef("main", "a")]},
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            result = await sync_project_branches(
                PID, [RepoToSync(name="", repo_id=REPO_A)],
            )
        assert result.repos_synced == 1
        assert len(stub.sync_branches.await_args_list[0].args[0].branches) == 1


@pytest.mark.asyncio
class TestParents:
    async def test_a_known_parent_beats_the_inference_and_is_marked_exact(
        self, tmp_path: Path,
    ) -> None:
        """A workspace task records its base_branch, so it KNOWS what git can only
        guess. Marking that as inferred would throw away the one piece of certain
        information the system has (ADR-061 §7)."""
        p1, p2, p3, p4, stub = _patches(
            branches={"api": [BranchRef("feat/x", "c")]},
            parent=("guessed-wrong", True),
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID,
                [RepoToSync(name="api", repo_id=REPO_A)],
                {f"{REPO_A}/feat/x": "stable"},
            )
        spec = stub.sync_branches.await_args_list[0].args[0].branches[0]
        assert spec.parent == "stable"
        assert spec.parent_inferred is False

    async def test_without_a_known_parent_the_guess_is_flagged(
        self, tmp_path: Path,
    ) -> None:
        p1, p2, p3, p4, stub = _patches(
            branches={"api": [BranchRef("feat/x", "c")]},
            parent=("stable", True),
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A)],
            )
        spec = stub.sync_branches.await_args_list[0].args[0].branches[0]
        assert spec.parent_inferred is True

    async def test_a_known_parent_is_scoped_to_its_repository(
        self, tmp_path: Path,
    ) -> None:
        """`feat/x` exists in both repositories; the override must not leak from
        one to the other."""
        p1, p2, p3, p4, stub = _patches(
            branches={
                "api": [BranchRef("feat/x", "c")],
                "web": [BranchRef("feat/x", "d")],
            },
            parent=("inferred-one", True),
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID,
                [
                    RepoToSync(name="api", repo_id=REPO_A),
                    RepoToSync(name="web", repo_id=REPO_B),
                ],
                {f"{REPO_A}/feat/x": "stable"},
            )
        api_spec = stub.sync_branches.await_args_list[0].args[0].branches[0]
        web_spec = stub.sync_branches.await_args_list[1].args[0].branches[0]
        assert (api_spec.parent, api_spec.parent_inferred) == ("stable", False)
        assert (web_spec.parent, web_spec.parent_inferred) == ("inferred-one", True)


@pytest.mark.asyncio
class TestFailurePolicy:
    async def test_one_broken_repository_costs_one_repository(
        self, tmp_path: Path,
    ) -> None:
        """A multi-repo project has up to 26 of them here. Losing 25 because one
        clone is unreadable is the failure ADR-060 §3 already fixed for analysis
        layers."""
        p1, p2, p3, p4, stub = _patches(
            branches={"api": [BranchRef("main", "a")], "web": [BranchRef("main", "b")]},
            responses=[RuntimeError("neo4j is down"), _Resp()],
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            result = await sync_project_branches(
                PID,
                [
                    RepoToSync(name="api", repo_id=REPO_A),
                    RepoToSync(name="web", repo_id=REPO_B),
                ],
            )
        assert result.repos_synced == 1
        assert len(result.errors) == 1
        assert "api" in result.errors[0]
        assert "neo4j is down" in result.errors[0]

    async def test_a_refusal_is_reported_not_counted_as_success(
        self, tmp_path: Path,
    ) -> None:
        """SyncBranches refuses an empty report over a populated graph. Counting
        that as a synced repository would turn a protective refusal into a silent
        no-op."""
        p1, p2, p3, p4, _stub = _patches(
            branches={"api": []},
            responses=[_Resp(refused="empty branch report")],
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            result = await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A)],
            )
        assert result.repos_synced == 0
        assert result.refused and "api" in result.refused[0]
        assert result.errors == []

    async def test_no_channel_leaks_when_a_repository_blows_up(
        self, tmp_path: Path,
    ) -> None:
        """Counted against `create_stub`, not asserted as a fixed number: the
        activity opens a channel per service it talks to, and that count grows.
        The property worth holding is "every channel opened is closed" — a fixed
        expectation would have to be edited each time and would eventually be
        edited to match a leak."""
        p1, p2, _p3, p4, stub = _patches(
            branches={"api": [BranchRef("main", "a")]},
            responses=[RuntimeError("boom")],
        )
        opened = 0

        def _open(_cls: Any, _host: str, **_kw: Any) -> Any:
            nonlocal opened
            opened += 1
            return stub, AsyncMock()

        closer = AsyncMock()
        with p1, p2, patch(
            "orchestrator_service.activities.sync_branches.create_stub", _open,
        ), patch(
            "orchestrator_service.activities.sync_branches.close_channel_safely",
            closer,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            cfg.state_service_host = "s"
            await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A)],
            )
        assert opened > 0
        assert closer.await_count == opened


@pytest.mark.asyncio
class TestMergesFromGit:
    """Ordinary merges are read from history and sent along with the branches
    (B1.3.a). Without them the graph knows the branch tree and nothing about what
    was ever merged — so knowledge would never reach a target after a merge."""

    async def test_merges_reach_the_request(self, tmp_path: Path) -> None:
        p1, p2, p3, p4, stub = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
        )

        async def _merged(
            _repo_dir: Path, *, target: BranchRef, candidates: list[str],
        ) -> list[str]:
            return ["feat/x"] if target.name == "main" else []

        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.merged_into", _merged,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            )

        sent = stub.sync_branches.await_args_list[0].args[0]
        assert [(m.source, m.target, m.kind) for m in sent.merges] == [
            ("feat/x", "main", "merge"),
        ]

    async def test_every_branch_is_a_possible_target(
        self, tmp_path: Path,
    ) -> None:
        """A stack of task branches merges into its parent long before anything
        reaches the default branch. Asking only about the default would leave the
        middle of the stack disconnected."""
        asked: list[str] = []

        async def _merged(
            _repo_dir: Path, *, target: BranchRef, candidates: list[str],
        ) -> list[str]:
            asked.append(target.name)
            return []

        p1, p2, p3, p4, _stub = _patches(
            branches={
                "api": [
                    BranchRef("main", "a"),
                    BranchRef("feat/a", "b"),
                    BranchRef("feat/a1", "c"),
                ],
            },
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.merged_into", _merged,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            )

        assert sorted(asked) == ["feat/a", "feat/a1", "main"]

    async def test_a_branch_ancestor_is_not_recorded_as_merged_into_it(
        self, tmp_path: Path,
    ) -> None:
        """``main`` is reachable from every branch cut off it, so git answers
        "main is merged into feat/x" for all of them — indistinguishable, by
        reachability alone, from a fast-forward merge. The parent chain tells them
        apart. Keeping the edge would add one per branch and claim, on the screen a
        human checks Council with, that main was merged into a feature branch;
        the relation is already carried the right way round by BRANCHED_FROM."""

        async def _merged(
            _d: Path, *, target: BranchRef, candidates: list[str],
        ) -> list[str]:
            # What git really reports for a stack: everything below is reachable.
            reach = {
                "feat/a": ["main"],
                "feat/a1": ["main", "feat/a"],
                "main": ["feat/a"],  # a genuine merge back into the default
            }
            return reach.get(target.name, [])

        parents = {"feat/a": "main", "feat/a1": "feat/a", "main": ""}

        async def _infer(
            _repo_dir: Path, *, branch: BranchRef, **_kw: Any,
        ) -> ParentGuess:
            return ParentGuess(parents[branch.name], inferred=True, hops=1)

        p1, _p2, p3, p4, stub = _patches(
            branches={
                "api": [
                    BranchRef("main", "a"),
                    BranchRef("feat/a", "b"),
                    BranchRef("feat/a1", "c"),
                ],
            },
        )
        with p1, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.rank_parent", _infer,
        ), patch(
            "orchestrator_service.activities.sync_branches.merged_into", _merged,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            )

        merges = stub.sync_branches.await_args_list[0].args[0].merges
        # feat/a → main survives: a real merge back into the default branch.
        # main → feat/a and main → feat/a1 are dropped — the recorded default is
        # never "merged into" a feature branch, it is what they descend from.
        #
        # feat/a → feat/a1 IS kept, and that changed on 2026-08-02. It used to be
        # filtered by walking the inferred parent chain, which failed both ways
        # on the first live run: parents are inferred, the inference flips when
        # branches merge into one another, and the guard then invented
        # main → feat/x while suppressing a real feat → feat merge. Recording
        # descent between two feature branches is cosmetic — a reader of feat/a1
        # sees feat/a's knowledge either way — whereas losing a real merge is not.
        assert sorted((m.source, m.target) for m in merges) == [
            ("feat/a", "feat/a1"), ("feat/a", "main"),
        ]


def _MR(  # noqa: N802 — reads as a type at the call sites
    source: str = "feat/x",
    target: str = "main",
    sha: str = "abc123",
    squash: bool = False,
) -> ForgeMergeRequest:
    """A merged merge request as forge-service puts it on the wire — the REAL message.

    It used to be a class with four attributes, and the forge pass reading a fifth (``line``,
    ADR-181) turned every test here into an ``AttributeError`` filed as a per-repository error.
    A merge request from the repository itself carries its branch as its line.
    """
    return ForgeMergeRequest(
        source_branch=source, target_branch=target, merge_commit_sha=sha, squash=squash,
        line=source,
    )


@pytest.mark.asyncio
class TestMergesFromForge:
    """The forge is the ONLY source that sees a squash or rebase merge: those
    replace the source's commits, so git reachability correctly reports nothing
    (ADR-061 §8)."""

    @staticmethod
    def _forge(mrs: list[ForgeMergeRequest] | Exception) -> Any:
        stub = AsyncMock()
        if isinstance(mrs, Exception):
            stub.list_merged_m_rs = AsyncMock(side_effect=mrs)
        else:
            stub.list_merged_m_rs = AsyncMock(return_value=ListMergedMRsResponse(mrs=mrs))
        return stub

    async def _run(
        self, tmp_path: Path, forge_stub: Any, repo: RepoToSync, **kw: Any,
    ) -> Any:
        p1, p2, p3, p4, graph = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
        )

        def _stub_for(cls: Any, _host: str, **_kw: Any) -> Any:
            name = getattr(cls, "__name__", "")
            return (forge_stub, AsyncMock()) if "Forge" in name else (graph, AsyncMock())

        with p1, p2, p4, patch(
            "orchestrator_service.activities.sync_branches.create_stub", _stub_for,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            cfg.forge_service_host = "f"
            await sync_project_branches(PID, [repo], **kw)
        return graph

    async def test_a_squash_merge_arrives_with_its_commit(
        self, tmp_path: Path,
    ) -> None:
        graph = await self._run(
            tmp_path,
            self._forge([_MR(sha="squash999", squash=True)]),
            RepoToSync(
                name="api", repo_id=REPO_A, provider="gitlab",
                provider_repo_id="7", default_branch="main",
            ),
            owner_user_id="u-1",
        )
        merges = graph.sync_branches.await_args_list[0].args[0].merges
        assert [(m.source, m.target, m.kind, m.merge_commit_sha) for m in merges] == [
            ("feat/x", "main", "squash", "squash999"),
        ]

    async def test_a_local_repository_never_asks_the_forge(
        self, tmp_path: Path,
    ) -> None:
        """No forge identity means no merge requests exist. git history is the
        whole truth there, not a degraded one."""
        forge = self._forge([])
        await self._run(
            tmp_path,
            forge,
            RepoToSync(name="api", repo_id=REPO_A, default_branch="main"),
            owner_user_id="u-1",
        )
        forge.list_merged_m_rs.assert_not_awaited()

    async def test_a_dead_forge_does_not_cost_the_git_side_merges(
        self, tmp_path: Path,
    ) -> None:
        """Additive pass: losing the forge costs the squash edges until the next
        sweep. Failing the activity would also throw away the git-side edges,
        which are right there and free."""
        async def _merged(
            _d: Path, *, target: BranchRef, candidates: list[str],
        ) -> list[str]:
            return ["feat/x"] if target.name == "main" else []

        p1, p2, p3, p4, graph = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
        )
        forge = self._forge(RuntimeError("forge is down"))

        def _stub_for(cls: Any, _host: str, **_kw: Any) -> Any:
            name = getattr(cls, "__name__", "")
            return (forge, AsyncMock()) if "Forge" in name else (graph, AsyncMock())

        with p1, p2, p4, patch(
            "orchestrator_service.activities.sync_branches.create_stub", _stub_for,
        ), patch(
            "orchestrator_service.activities.sync_branches.merged_into", _merged,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            cfg.forge_service_host = "f"
            result = await sync_project_branches(
                PID,
                [RepoToSync(
                    name="api", repo_id=REPO_A, provider="gitlab",
                    provider_repo_id="7", default_branch="main",
                )],
                owner_user_id="u-1",
            )

        assert result.repos_synced == 1, "the repository must still sync"
        merges = graph.sync_branches.await_args_list[0].args[0].merges
        assert [(m.source, m.target) for m in merges] == [("feat/x", "main")]

    async def test_the_forge_version_wins_over_the_git_one(
        self, tmp_path: Path,
    ) -> None:
        """An ordinary merge through an MR appears in BOTH passes. The forge entry
        carries merge_commit_sha and the git one does not — keeping the forge
        version is what makes later re-anchoring possible."""
        async def _merged(
            _d: Path, *, target: BranchRef, candidates: list[str],
        ) -> list[str]:
            return ["feat/x"] if target.name == "main" else []

        p1, p2, p3, p4, graph = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
        )
        forge = self._forge([_MR(sha="mrsha1")])

        def _stub_for(cls: Any, _host: str, **_kw: Any) -> Any:
            name = getattr(cls, "__name__", "")
            return (forge, AsyncMock()) if "Forge" in name else (graph, AsyncMock())

        with p1, p2, p4, patch(
            "orchestrator_service.activities.sync_branches.create_stub", _stub_for,
        ), patch(
            "orchestrator_service.activities.sync_branches.merged_into", _merged,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            cfg.forge_service_host = "f"
            await sync_project_branches(
                PID,
                [RepoToSync(
                    name="api", repo_id=REPO_A, provider="gitlab",
                    provider_repo_id="7", default_branch="main",
                )],
                owner_user_id="u-1",
            )

        merges = graph.sync_branches.await_args_list[0].args[0].merges
        assert len(merges) == 1, "one edge per (source, target)"
        assert merges[0].merge_commit_sha == "mrsha1"


class _Task:
    def __init__(
        self, branch: str, repo_state: dict[str, Any], created_at: int = 0,
    ) -> None:
        self.branch = branch
        self.repo_state_json = json.dumps(repo_state)
        self.created_at = created_at


@pytest.mark.asyncio
class TestParentsFromTaskRows:
    """A workspace task was TOLD which branch to cut from, and stores it per
    repository in `repo_state` (ADR-046). That is the one place in the system
    where the parent is a fact rather than a merge-base guess (ADR-061 §7)."""

    async def _run(self, tmp_path: Path, tasks: list[Any] | Exception) -> Any:
        p1, p2, _p3, p4, graph = _patches(
            branches={"api": [BranchRef("feat/x", "b")]},
            parent=("guessed", True),
        )
        state = AsyncMock()
        if isinstance(tasks, Exception):
            state.list_tasks = AsyncMock(side_effect=tasks)
        else:
            state.list_tasks = AsyncMock(
                return_value=type("R", (), {"tasks": tasks})(),
            )
        # Kept so a test can read what the sweep actually asked for, not only
        # what it did with the answer.
        self._state = state

        def _stub_for(cls: Any, _host: str, **_kw: Any) -> Any:
            name = getattr(cls, "__name__", "")
            return (state, AsyncMock()) if "State" in name else (graph, AsyncMock())

        with p1, p2, p4, patch(
            "orchestrator_service.activities.sync_branches.create_stub", _stub_for,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            cfg.state_service_host = "s"
            await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            )
        return graph.sync_branches.await_args_list[0].args[0].branches[0]

    async def test_the_sweep_states_the_wide_lens_it_needs(
        self, tmp_path: Path,
    ) -> None:
        """A sweep has no tenant, and must SAY so rather than omit the lens.

        state-service refuses an unscoped list (ADR-065), so a sweep that left
        ``scope`` unset would stop reading task rows altogether and every branch
        parent would silently fall back to a merge-base guess — the failure
        would look like worse inference, not like a refused call. Narrowing it
        to one company would be the same loss, quieter.
        """
        await self._run(
            tmp_path, [_Task("feat/x", {"api": {"base_branch": "stable"}})],
        )
        asked = self._state.list_tasks.await_args.args[0]
        assert asked.scope.all_companies is True, (
            "the branch sweep asked state-service for tasks without declaring "
            "the cross-tenant pass it needs; that read is refused"
        )
        assert not asked.scope.company_id, (
            "a sweep pinned to one company would miss every other tenant's "
            "task rows and guess their branch parents instead"
        )

    async def test_a_stored_base_branch_beats_the_guess(
        self, tmp_path: Path,
    ) -> None:
        spec = await self._run(
            tmp_path,
            [_Task("feat/x", {"api": {"base_branch": "stable"}})],
        )
        assert spec.parent == "stable"
        assert spec.parent_inferred is False

    async def test_the_newest_task_wins_when_they_disagree(
        self, tmp_path: Path,
    ) -> None:
        """A branch re-created from a different base is the newest truth, and a
        stable rule beats whichever row the database happened to return first."""
        spec = await self._run(
            tmp_path,
            [
                _Task("feat/x", {"api": {"base_branch": "old-base"}}, created_at=1),
                _Task("feat/x", {"api": {"base_branch": "new-base"}}, created_at=2),
            ],
        )
        assert spec.parent == "new-base"

    async def test_a_task_working_on_the_branch_records_no_parent(
        self, tmp_path: Path,
    ) -> None:
        """base_branch equal to the task's own branch means it worked ON that
        branch rather than cutting a new one — there is no relation to record."""
        spec = await self._run(
            tmp_path,
            [_Task("feat/x", {"api": {"base_branch": "feat/x"}})],
        )
        assert spec.parent == "guessed"
        assert spec.parent_inferred is True

    async def test_a_dead_state_service_costs_precision_not_the_sweep(
        self, tmp_path: Path,
    ) -> None:
        spec = await self._run(tmp_path, RuntimeError("state-service is down"))
        assert spec.parent == "guessed"
        assert spec.parent_inferred is True

    async def test_broken_repo_state_json_is_skipped(
        self, tmp_path: Path,
    ) -> None:
        """One malformed row must not cost the parents of every other task."""
        bad = _Task("feat/x", {})
        bad.repo_state_json = "{not json"
        spec = await self._run(tmp_path, [bad])
        assert spec.parent == "guessed"


class _Repo:
    def __init__(
        self,
        name: str,
        rid: str = "",
        provider: str = "",
        default_branch: str = "",
        provider_repo_id: str = "",
    ) -> None:
        self.name = name
        self.id = rid
        self.provider = provider
        self.default_branch = default_branch
        self.provider_repo_id = provider_repo_id
        # Both fields of the state `Repository` the resolver reads (as `resolve_analyze_input` does).
        self.canonical_url = ""
        self.local_path = ""


class _Project:
    def __init__(self, repos: list[_Repo], owner_id: str = "") -> None:
        self.repositories = repos
        self.owner_id = owner_id


@pytest.mark.asyncio
class TestResolveReposToSync:
    """The manual trigger (B1.5.b) has only a project id. Turning that into the
    repository set is a separate activity ON PURPOSE: the 2026-07-09 incident was
    caused by resolving a project's repositories when the request was made rather
    than when the work runs (see ``resolve_analyze_input``)."""

    async def _run(
        self, project: Any | Exception, requester: str = "",
    ) -> Any:
        state = AsyncMock()
        if isinstance(project, Exception):
            state.get_project = AsyncMock(side_effect=project)
        else:
            state.get_project = AsyncMock(
                return_value=type("R", (), {"project": project})(),
            )
        with patch(
            "orchestrator_service.activities.sync_branches.create_stub",
            return_value=(state, AsyncMock()),
        ), patch(
            "orchestrator_service.activities.sync_branches.close_channel_safely",
            AsyncMock(),
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.state_service_host = "s"
            return await resolve_repos_to_sync(PID, requester)

    async def test_repositories_become_sync_targets(self) -> None:
        resolved = await self._run(
            _Project(
                [
                    _Repo("api", REPO_A, provider="gitlab",
                          default_branch="stable", provider_repo_id="77"),
                ],
                owner_id="owner-1",
            ),
        )
        assert resolved.problem == ""
        assert resolved.owner_user_id == "owner-1"
        repo = resolved.repos[0]
        assert (repo.name, repo.repo_id) == ("api", REPO_A)
        assert repo.default_branch == "stable"
        assert (repo.provider, repo.provider_repo_id) == ("gitlab", "77")

    async def test_a_repository_without_an_id_is_not_swept(self) -> None:
        """The graph scopes branches by ``repositories.id`` (ADR-046). Writing
        branches nothing can address is worse than writing none — the same reason
        step 2.6b runs in repos-mode only."""
        resolved = await self._run(_Project([_Repo("legacy")]))
        assert resolved.repos == []
        assert resolved.problem, "a project with nothing to sweep must SAY so"
        # …and it must say it as a PROBLEM, not as "nothing to sweep" (audit AF-255).
        # Repositories that exist and cannot be keyed is a defect somebody has to fix;
        # a project with no repositories is a state nobody has to do anything about.
        assert not resolved.nothing_to_sweep

    async def test_a_project_with_no_repositories_says_so(self) -> None:
        """Zeros across the board read as 'swept, all clean'. They are not the
        same as 'there was nothing to sweep', and only one of the two is worth
        the user's attention."""
        resolved = await self._run(_Project([]))
        assert resolved.repos == []
        assert resolved.nothing_to_sweep

    async def test_nothing_to_sweep_is_not_a_problem(self) -> None:
        """The two facts travel apart (audit AF-255).

        An empty project used to fill `problem`, which the workflow copies into the journal's
        `errors`. Measured on the live install before the split: 196 of ~200 error rows were
        that one sentence, 98 fires each for two empty projects — so every real failure sat
        underneath them, and no list of failures could have been worth opening.
        """
        resolved = await self._run(_Project([]))
        assert not resolved.problem

    async def test_a_deleted_project_is_data_not_a_crash(self) -> None:
        """Same error model as ``resolve_analyze_input``: a gone project is an
        answer, everything else is retryable and must raise."""
        resolved = await self._run(
            GRPCError(GRPCStatus.NOT_FOUND, "no such project"),
        )
        assert resolved.repos == []
        assert "exist" in resolved.problem.lower()

    async def test_a_state_service_blip_raises_so_temporal_can_retry(self) -> None:
        with pytest.raises(GRPCError):
            await self._run(GRPCError(GRPCStatus.UNAVAILABLE, "down"))

    async def test_the_owner_token_is_preferred_over_the_requester(self) -> None:
        """Owner-token model (ADR-024 §3): merge requests are listed under the
        project owner's forge identity, and the caller is only the fallback."""
        resolved = await self._run(
            _Project([_Repo("api", REPO_A)], owner_id="owner-1"),
            requester="clicker-9",
        )
        assert resolved.owner_user_id == "owner-1"

    async def test_the_requester_is_used_when_the_project_has_no_owner(
        self,
    ) -> None:
        resolved = await self._run(
            _Project([_Repo("api", REPO_A)]), requester="clicker-9",
        )
        assert resolved.owner_user_id == "clicker-9"


@pytest.mark.asyncio
class TestMergesFromContent:
    """The local squash with no merge request (ADR-061 §8, B3.2): invisible to
    the forge, invisible to reachability, visible only by comparing content."""

    async def _run(
        self, tmp_path: Path, *, content: list[str], default: str = "main",
    ) -> list[Any]:
        async def _content(
            _d: Path, *, target: BranchRef, candidates: list[BranchRef], **_: object,
        ) -> ContentMerges:
            self.asked_target = target.name
            return ContentMerges(merged=content)

        async def _merged(
            _d: Path, *, target: BranchRef, candidates: list[BranchRef],
        ) -> list[str]:
            return []

        p1, p2, p3, p4, stub = _patches(
            branches={"api": [BranchRef("main", "m1"), BranchRef("feat/x", "x1")]},
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.merged_into", _merged,
        ), patch(
            "orchestrator_service.activities.sync_branches.content_merged_into",
            _content,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID,
                [RepoToSync(name="api", repo_id=REPO_A, default_branch=default)],
            )
        # The branches are written first; content merges follow as an ADDITIVE write of their
        # own (ADR-168), so that write is where they are read.
        writes = [call.args[0] for call in stub.sync_branches.await_args_list]
        assert not writes[0].additive, "control: the branches were written first"
        assert not any(merge.kind == "squash" for merge in writes[0].merges), (
            "a content merge travelled with the branch write it must not hold up"
        )
        return [merge for write in writes[1:] if write.additive for merge in write.merges]

    async def test_a_locally_squashed_branch_becomes_an_edge(
        self, tmp_path: Path,
    ) -> None:
        merges = await self._run(tmp_path, content=["feat/x"])

        assert [(m.source, m.target, m.kind) for m in merges] == [
            ("feat/x", "main", "squash"),
        ]
        # The tip is the honest handle: the exact commit carrying the squashed
        # work is not identifiable, which is why this pass exists at all.
        assert merges[0].merge_commit_sha == "m1"

    async def test_only_the_default_branch_is_asked_about(
        self, tmp_path: Path,
    ) -> None:
        """Content comparison costs a `git cherry` per pair. Asking all 45
        targets would be 45x the work for a case that essentially only happens
        into the default branch."""
        await self._run(tmp_path, content=[])
        assert self.asked_target == "main"

    async def test_a_repository_with_no_default_branch_is_skipped(
        self, tmp_path: Path,
    ) -> None:
        self.asked_target = ""
        merges = await self._run(tmp_path, content=["feat/x"], default="")
        assert merges == []
        assert self.asked_target == ""


def _with_paths(plan: Any) -> Any:  # noqa: ANN401 — an OverlayPlan, imported lazily like the rest
    """*plan* with ``keep``/``rescan`` read back from its paths file, as the worker reads them."""
    from ai_council_shared.analysis_contract import read_overlay_paths

    paths = read_overlay_paths(Path(plan.paths_file))
    return dataclasses.replace(plan, keep=paths.keep, rescan=paths.rescan)


@pytest.mark.asyncio
class TestPlanningAnOverlayRecompute:
    """Two different diffs, and conflating them corrupts the overlay (B4.4).

    Every `keep`/`rescan` below carries the repository segment (D2). `changed_paths`
    asks git INSIDE one repository, so it answers `old.py`; the overlay's nodes are
    analysed from the exported tree under the repository's name, and the base graph
    from the project root where that repository is a subdirectory. The plan is the
    hop that puts the two into one coordinate system, and getting it wrong is silent
    — see `test_the_overlay_and_its_changed_set_share_coordinates.py` for the seam.
    """

    async def _plan(
        self, tmp_path: Path, stale: list[Any], *, repo_name: str = "api",
    ) -> list[Any]:
        from orchestrator_service.activities.sync_branches import (
            plan_overlay_recompute,
        )

        async def _list(_repo_dir: Path) -> BranchReport:
            return BranchReport(
                refs=[BranchRef("main", "base2"), BranchRef("feat/x", "head1")],
            )

        seen: list[tuple[str, str]] = []

        async def _changed(_d: Path, *, base: str, head: str) -> list[str]:
            seen.append((base, head))
            return {
                # base2 → head1: the branch's whole difference from the base as it stands now.
                "base2": ["old.py", "new.py"],
                # the branch's own watermark → its tip: what the BRANCH did.
                "mark1": ["new.py"],
                # the recorded base → the base now: what the BASE did underneath it.
                "base1": ["moved_by_base.py"],
            }.get(base, [])

        self.seen = seen
        with patch(
            "orchestrator_service.activities.sync_branches.list_branches", _list,
        ), patch(
            "orchestrator_service.activities.sync_branches.changed_paths", _changed,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            plans = await plan_overlay_recompute(
                PID,
                [RepoToSync(name=repo_name, repo_id=REPO_A, default_branch="main")],
                stale,
            )
        # The lists travel in a file on the shared volume, not in the plan (see
        # `TestAPlanStaysSmallWhateverTheBranchChanged`); read them back the way the worker does.
        return [_with_paths(plan) for plan in plans]

    async def test_keep_is_the_whole_branch_and_rescan_is_only_the_new_work(
        self, tmp_path: Path,
    ) -> None:
        """Using rescan as the keep-set would delete everything the branch
        changed BEFORE this push — the overlay would shrink to the last commit
        and forget the rest."""
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(
                repo_id=REPO_A, branch="feat/x",
                computed_from="mark1", tip="head1",
                # The base stands exactly where the overlay was measured against,
                # so this is the "only the branch moved" case.
                base_computed_from="base2", base_tip="base2", base_branch="main",
            ),
        ])

        assert plans[0].keep == ["api/old.py", "api/new.py"]
        assert plans[0].rescan == ["api/new.py"]
        assert ("base2", "head1") in self.seen
        assert ("mark1", "head1") in self.seen
        # The base did not move, so no diff was asked for it. A plan that asks
        # anyway is paying for a git diff on every branch of the project.
        assert ("base1", "base2") not in self.seen

    async def test_the_plan_carries_the_base_it_measured_against(
        self, tmp_path: Path,
    ) -> None:
        """The half of the watermark that did not exist (AF-66).

        The planner has always read the base tip live and written it nowhere, so the next sweep
        had nothing to compare against and a moved base was invisible. What it read has to reach
        the stamp, or the fix is only in the diff and not in the record.
        """
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(
                repo_id=REPO_A, branch="feat/x", computed_from="mark1", tip="head1",
                base_computed_from="base2", base_tip="base2", base_branch="main",
            ),
        ])

        assert (plans[0].base_branch, plans[0].base_tip) == ("main", "base2")

    async def test_a_moved_base_puts_what_the_base_changed_into_the_rescan(
        self, tmp_path: Path,
    ) -> None:
        """The case the branch axis alone cannot see, and the one that corrupts the overlay.

        The branch has not moved at all — its tip is exactly its watermark — while the base has.
        Its difference from the base has still changed, so `keep` grew; with `rescan` empty the
        prune would retain files no analysis had ever written into the overlay, and the branch
        would report a difference nobody computed.
        """
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(
                repo_id=REPO_A, branch="feat/x",
                computed_from="head1", tip="head1",          # the branch stood still
                base_computed_from="base1", base_tip="base2",  # the base moved
                base_branch="main",
            ),
        ])

        assert plans[0].rescan == ["api/moved_by_base.py"]
        assert ("base1", "base2") in self.seen

    async def test_an_overlay_with_no_recorded_base_is_rescanned_in_full(
        self, tmp_path: Path,
    ) -> None:
        """Every overlay built before AF-66 is in this state, and it is unknowable, not clean.

        Without the base watermark there is no way to ask whether the base moved. Answering the
        cheap way — "assume it did not" — keeps exactly the defect this closes; one full pass
        buys the stamp, and the overlay is incremental again from then on.
        """
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(
                repo_id=REPO_A, branch="feat/x", computed_from="mark1", tip="head1",
                base_tip="base2", base_branch="main",
            ),
        ])

        assert plans[0].rescan == plans[0].keep == ["api/old.py", "api/new.py"]

    async def test_an_unreachable_old_base_falls_back_to_a_full_pass(
        self, tmp_path: Path,
    ) -> None:
        """A force-pushed base leaves a commit git cannot diff from.

        `changed_paths` answers `[]` on failure, which is indistinguishable from "no files
        changed" — and read that way it would silently skip everything the base introduced. The
        two shas differ, so an empty answer between them is a failure to look, not a look that
        found nothing.
        """
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(
                repo_id=REPO_A, branch="feat/x", computed_from="mark1", tip="head1",
                base_computed_from="gone-from-history", base_tip="base2",
                base_branch="main",
            ),
        ])

        assert plans[0].rescan == plans[0].keep == ["api/old.py", "api/new.py"]

    async def test_a_branch_never_analysed_rescans_everything(
        self, tmp_path: Path,
    ) -> None:
        """A first pass is a full one. Pretending otherwise would build an
        overlay of one commit and call it the branch."""
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(repo_id=REPO_A, branch="feat/x", tip="head1"),
        ])

        assert plans[0].rescan == plans[0].keep == ["api/old.py", "api/new.py"]

    async def test_an_overlay_built_under_another_recipe_is_rescanned_in_full(
        self, tmp_path: Path,
    ) -> None:
        """A recipe change moves no commit, so both diffs answer only what the commits did — and the
        whole point of the bump is the files nobody touched: rewritten under the new recipe they meet
        the old ones in one overlay (KR-17: stub marks left on real nodes stay until their file is
        written again). graph-service names the reason «Needs a FULL pass»; this is where it gets one.
        """
        from ai_council_shared.overlay_recipe import RECIPE_CHANGED
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(
                repo_id=REPO_A, branch="feat/x", computed_from="mark1", tip="head1",
                base_computed_from="base2", base_tip="base2", base_branch="main",
                reason=RECIPE_CHANGED,
            ),
        ])

        assert plans[0].rescan == plans[0].keep == ["api/old.py", "api/new.py"]

    async def test_a_repository_that_is_the_project_root_keeps_flat_paths(
        self, tmp_path: Path,
    ) -> None:
        """The control for every prefixed assertion above, at the plan itself.

        A nameless repository is the pre-ADR-046 layout: the repository IS the
        project root, so the base graph carries no segment either and the export
        lands flat. A planner that prefixed unconditionally would put this branch's
        changed set one segment ahead of its own nodes — the same empty overlay as
        not prefixing at all, pointing the other way. Without this row, "the plan
        prefixes" and "the plan prefixes when there is a name" are the same test.
        """
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(repo_id=REPO_A, branch="feat/x", tip="head1"),
        ], repo_name="")

        assert plans[0].rescan == plans[0].keep == ["old.py", "new.py"]

    async def test_the_base_branch_itself_is_skipped(
        self, tmp_path: Path,
    ) -> None:
        """Its difference from itself is empty, and the base graph already
        describes it."""
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(repo_id=REPO_A, branch="main", tip="base2"),
        ])

        assert plans == []

    async def test_an_unknown_repository_is_skipped_not_guessed_at(
        self, tmp_path: Path,
    ) -> None:
        from orchestrator_service.activities.sync_branches import StaleOverlaySpec

        plans = await self._plan(tmp_path, [
            StaleOverlaySpec(repo_id="ghost", branch="feat/x", tip="head1"),
        ])

        assert plans == []


@pytest.mark.asyncio
class TestEveryStubTheSweepOpensOutlivesItsBudget:
    """The graph write of a 2 590-branch sweep died as "Deadline exceeded" (prod 2026-09-17).

    The activity ran under a thirty-minute ``start_to_close`` and opened its graph stub on
    the generic 120 s default, so the ONE call that carries every branch was cut long before
    the budget it had been given. ``test_activity_budget_deadlines`` reaches the stubs a
    placeholder run can reach; the forge stub sits behind a readable repository, so the
    whole set is pinned here, with each seam faked and the repository answering.

    Read by stub CLASS, not by count: the sweep opens state, graph and forge stubs, and a
    new service it starts talking to must arrive already carrying the derived deadline.
    """

    async def test_state_graph_and_forge_all_carry_the_sweep_budget(
        self, tmp_path: Path,
    ) -> None:
        from ai_council_shared.grpc_client import deadline_for_budget
        from orchestrator_service.activities import sync_branches as module

        p1, p2, _p3, p4, graph = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
        )
        state = AsyncMock()
        state.list_tasks = AsyncMock(return_value=type("R", (), {"tasks": []})())
        forge = AsyncMock()
        forge.list_merged_m_rs = AsyncMock(return_value=type("R", (), {"mrs": []})())
        opened: dict[str, list[object]] = {}

        def _stub_for(cls: Any, _host: str, **kwargs: Any) -> Any:
            name = getattr(cls, "__name__", "")
            opened.setdefault(name, []).append(kwargs.get("timeout", "generic default"))
            if "Forge" in name:
                return forge, AsyncMock()
            if "State" in name:
                return state, AsyncMock()
            return graph, AsyncMock()

        with p1, p2, p4, patch(
            "orchestrator_service.activities.sync_branches.create_stub", _stub_for,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "g"
            cfg.state_service_host = "s"
            cfg.forge_service_host = "f"
            await sync_project_branches(
                PID,
                [RepoToSync(
                    name="api", repo_id=REPO_A, default_branch="main",
                    provider="gitlab", provider_repo_id="7",
                )],
                owner_user_id="owner-1",
            )

        expected = deadline_for_budget(module.SWEEP_BUDGET_S)
        assert set(opened) == {"StateServiceStub", "GraphServiceStub", "ForgeServiceStub"}, (
            f"the sweep reached {sorted(opened)} — a fake no longer standing where the "
            "activity opens its stubs would make every assertion below vacuous"
        )
        assert {name: set(values) for name, values in opened.items()} == {
            name: {expected} for name in opened
        }
        assert module.SWEEP_TIMEOUT.total_seconds() == module.SWEEP_BUDGET_S

    async def test_refreshing_refs_reads_the_project_under_the_refresh_budget(
        self, tmp_path: Path,
    ) -> None:
        """The refresh resolves the project, mints a forge token per repository, and lists
        each repository's open merge requests (ADR-181).

        The resolve is the refresh's own call and takes the refresh budget. The mint is one
        item of a loop over repositories and takes the forge credential's OWN budget: a mint
        stretched to the whole refresh would let one hung forge eat every other repository's
        fetch. The listing is the refresh's own call again — it runs inside the refresh's
        ``start_to_close`` and pages the forge up to the cap — so it takes the refresh budget.
        """
        from ai_council_shared.grpc_client import deadline_for_budget
        from orchestrator_service.activities import forge_credentials
        from orchestrator_service.activities import sync_branches as module

        (tmp_path / PID / "api" / ".git").mkdir(parents=True)
        project = _Project(
            [_Repo("api", REPO_A, provider="gitlab", provider_repo_id="7")],
            owner_id="owner-1",
        )
        state = AsyncMock()
        state.get_project = AsyncMock(return_value=type("R", (), {"project": project})())
        forge = AsyncMock()
        forge.get_push_credential = AsyncMock(side_effect=OSError("no forge here"))
        opened: dict[str, list[object]] = {}

        def _stub_for(cls: Any, _host: str, **kwargs: Any) -> Any:
            name = getattr(cls, "__name__", "")
            opened.setdefault(name, []).append(kwargs.get("timeout", "generic default"))
            return (forge if "Forge" in name else state), AsyncMock()

        async def _list(_repo_dir: Path) -> BranchReport:
            return BranchReport(refs=[BranchRef("main", "a")])

        with patch(
            "orchestrator_service.activities.sync_branches.create_stub", _stub_for,
        ), patch(
            "orchestrator_service.activities.forge_credentials.create_stub", _stub_for,
        ), patch(
            "orchestrator_service.activities.sync_branches.close_channel_safely",
            AsyncMock(),
        ), patch(
            "orchestrator_service.activities.forge_credentials.close_channel_safely",
            AsyncMock(),
        ), patch(
            "orchestrator_service.activities.sync_branches.list_branches", _list,
        ), patch(
            "orchestrator_service.activities.sync_branches.populate_remote_branches",
            AsyncMock(),
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg, patch(
            "orchestrator_service.activities.forge_credentials.settings",
        ) as forge_cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.state_service_host = "s"
            cfg.clone_depth = 0
            forge_cfg.forge_service_host = "f"
            await module.refresh_branch_refs(PID, "owner-1")

        assert opened.get("StateServiceStub") == [
            deadline_for_budget(module.REFRESH_BUDGET_S),
        ]
        assert opened.get("ForgeServiceStub") == [
            deadline_for_budget(forge_credentials.FORGE_CREDENTIAL_BUDGET_S),
            deadline_for_budget(module.REFRESH_BUDGET_S),
        ]
        assert module.REFRESH_TIMEOUT.total_seconds() == module.REFRESH_BUDGET_S


@pytest.mark.asyncio
class TestOneIndexPerRepository:
    """The reachability index is built once per repository and handed to every question.

    It used to live in a single module-level slot keyed on the exact candidate set. The cycle
    repair asks with the cycle's members left out, so every repair question missed the slot and
    re-read the whole commit graph — 1 974 re-inferences over 865 branches, 64% of a cold pass
    (2026-09-16). Passing the object makes a second read impossible to do by accident.
    """

    async def test_every_inference_of_a_repository_gets_the_same_index(
        self, tmp_path: Path,
    ) -> None:
        # "stable" is not a branch here, so the chain from every branch strands and the
        # repair re-infers — the path that used to rebuild the index per question.
        p1, _p2, p3, p4, _stub = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
            parent=("stable", True),
        )
        index = ReachabilityIndex()
        build = AsyncMock(return_value=index)
        seen: list[tuple[int, int]] = []

        async def _infer(_repo_dir: Path, **kw: Any) -> ParentGuess:
            seen.append((id(kw["index"]), len(kw["candidates"])))
            return ParentGuess("stable", inferred=True, hops=1)

        with p1, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.rank_parent", _infer,
        ), patch(
            "orchestrator_service.activities.sync_branches.build_reachability_index", build,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            )

        build.assert_awaited_once()
        assert {identity for identity, _ in seen} == {id(index)}
        # The control: the repair really ran, with a narrower candidate set than the primary
        # pass — otherwise "one build" would hold on a sweep that never asked twice.
        assert len({size for _, size in seen}) > 1, seen

    async def test_an_index_that_could_not_be_built_is_named_in_the_journal(
        self, tmp_path: Path,
    ) -> None:
        """The pass still answers — every parent the same, slower — and says why."""
        p1, _p2, p3, p4, _stub = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
            parent=("main", True),
        )
        reason = "git rev-list timed out after 120.0s reading the commit graph of 2 branch tips"

        async def _infer(_repo_dir: Path, **_kw: Any) -> ParentGuess:
            return ParentGuess("main", inferred=True, hops=1)

        with p1, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.rank_parent", _infer,
        ), patch(
            "orchestrator_service.activities.sync_branches.build_reachability_index",
            AsyncMock(return_value=ReachabilityIndex.unavailable(reason)),
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            result = await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            )

        assert result.repos_synced == 1
        assert len(result.errors) == 1
        assert result.errors[0].startswith("api: ")
        assert reason in result.errors[0]

    async def test_a_built_index_adds_nothing_to_the_journal(self, tmp_path: Path) -> None:
        """The control: the line above must come from the refusal, not from every pass."""
        p1, p2, p3, p4, _stub = _patches(
            branches={"api": [BranchRef("main", "a"), BranchRef("feat/x", "b")]},
            parent=("main", True),
        )
        with p1, p2, p3, p4, patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            cfg.graph_service_host = "h"
            result = await sync_project_branches(
                PID, [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
            )
        assert (result.repos_synced, result.errors) == (1, [])


@pytest.mark.asyncio
class _RecordingGraph:
    """graph-service as the sweep sees it: the inference cache is graph-service's OWN servicer over
    an in-memory graph, so what ``landed`` means is decided by the producer, and every write the
    sweep makes is kept in order."""

    def __init__(self) -> None:
        from graph_service.audit import NullAuditEmitter
        from graph_service.servicer import GraphServiceImpl

        from tests.unit.branch_inference_store_double import InferenceGraph

        self.cache = InferenceGraph()
        self._servicer = GraphServiceImpl(
            repository=self.cache,  # type: ignore[arg-type] — structural: query + write_transaction
            audit=NullAuditEmitter(),
        )
        #: ("sync", additive) and ("record", finished), in the order the sweep sent them.
        self.events: list[tuple[str, bool]] = []

    async def get_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        return await self._servicer.get_branch_inference(req)

    async def record_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        self.events.append(("record", req.finished))
        return await self._servicer.record_branch_inference(req)

    async def get_branches(self, _req: Any) -> Any:  # noqa: ANN401
        from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse

        return DomainJsonResponse(json_payload=json.dumps({"branches": []}))

    async def list_stale_anchors(self, *_a: object, **_k: object) -> ListStaleAnchorsResponse:
        # The sweep's first graph question (ADR-167): nothing hidden here.
        return ListStaleAnchorsResponse()

    async def list_unplaced_anchors(self, *_a: object, **_k: object) -> ListUnplacedAnchorsResponse:
        # After the write (BR-3.1c): no anchor here waits for git to place it.
        return ListUnplacedAnchorsResponse()

    async def list_line_cutoffs(self, *_a: object, **_k: object) -> ListLineCutoffsResponse:
        # After the merges (BR-3.2): no fork and no merge here waits for git.
        return ListLineCutoffsResponse()

    async def sync_branches(self, req: Any) -> SyncBranchesResponse:  # noqa: ANN401
        self.events.append(("sync", req.additive))
        return SyncBranchesResponse(branches_upserted=len(req.branches))

    def landed(self) -> bool:
        return any(state.get("landed") == "true" for state in self.cache.states.values())


@pytest.mark.asyncio
class TestTheFastPathWhenNothingMoved:
    """A repository whose refs did not move re-derives the same merges from the same commits.
    The two GIT-derived passes cost a git process per branch to produce edges the graph already
    holds, so they are skipped — and the skip rests entirely on WHEN the pass is stamped landed.

    Driven through both phases against the real cache rather than read off the source: the
    ordering these pin used to be asserted by searching one function's text, and ADR-168 moved
    the stamp into another function — a text search would have kept passing on a file that no
    longer said anything about it."""

    REFS = [BranchRef("stable", "s1"), BranchRef("feat/x", "x1")]

    @contextlib.contextmanager
    def _sweep(self, ran: list[str]) -> Iterator[None]:
        async def _pass(name: str, value: Any) -> Any:  # noqa: ANN401
            ran.append(name)
            return value

        async def _forge(*_a: object, **_k: object) -> list[Any]:
            return await _pass("forge", [])

        async def _git(*_a: object, **_k: object) -> list[Any]:
            return await _pass("git", [])

        async def _vanished(*_a: object, **_k: object) -> list[Any]:
            return await _pass("vanished", [])

        async def _content(*_a: object, **_k: object) -> Any:  # noqa: ANN401
            from ai_council_proto.ai_council.graph.v1 import MergeSpec
            from orchestrator_service.activities.sync_branches import ContentMergePass

            # One squash found, so the pass writes twice and the stamp has two writes to follow.
            return await _pass("content", ContentMergePass(merges=[
                MergeSpec(source="feat/x", target="stable", merge_commit_sha="s1", kind="squash"),
            ]))

        with patch(
            "orchestrator_service.activities.sync_branches.list_branches",
            AsyncMock(return_value=BranchReport(refs=self.REFS)),
        ), patch(
            "orchestrator_service.activities.sync_branches.repo_tree",
            lambda *_a, **_k: (Path("/nonexistent"), ""),
        ), patch(
            "orchestrator_service.activities.sync_branches.build_reachability_index",
            AsyncMock(return_value=ReachabilityIndex()),
        ), patch(
            "orchestrator_service.activities.sync_branches.is_shallow_clone",
            AsyncMock(return_value=False),
        ), patch(
            "orchestrator_service.activities.sync_branches.checked_out_branch",
            AsyncMock(return_value=""),
        ), patch(
            "orchestrator_service.activities.sync_branches.rank_parent",
            AsyncMock(return_value=ParentGuess("stable", inferred=True, hops=1)),
        ), patch(
            "orchestrator_service.activities.sync_branches.first_parent_shas",
            AsyncMock(return_value=set()),
        ), patch(
            "orchestrator_service.activities.sync_branches._merges_from_forge", _forge,
        ), patch(
            "orchestrator_service.activities.sync_branches._merges_from_git", _git,
        ), patch(
            "orchestrator_service.activities.sync_branches._merges_from_vanished", _vanished,
        ), patch(
            "orchestrator_service.activities.sync_branches._merges_from_content", _content,
        ):
            yield

    async def _pass(self, graph: _RecordingGraph) -> list[str]:
        from orchestrator_service.activities import sync_branches as mod
        from orchestrator_service.activities.sync_branches import BranchSyncResult

        ran: list[str] = []
        result = BranchSyncResult()
        with self._sweep(ran):
            written = await mod._write_branches(  # noqa: SLF001 — one repository's pass
                graph,  # type: ignore[arg-type] — a structural double of the stub
                PID, RepoToSync(name="api", repo_id=REPO_A, default_branch="stable"),
                {}, result, "u-1",
            )
            assert written is not None, "control: the branches were written"
            await mod._settle_merges(graph, PID, written, result)  # type: ignore[arg-type]  # noqa: SLF001
        return ran

    async def test_the_finished_stamp_lands_after_every_graph_write(self) -> None:
        """Before this ordering the cache said "finished" while the graph had not been written.
        A pass killed between the two left the refs unmoved and the merges missing, and the NEXT
        pass — reading "nothing moved" — would skip the very passes that supply them."""
        graph = _RecordingGraph()

        await self._pass(graph)

        stamps = [i for i, event in enumerate(graph.events) if event == ("record", True)]
        writes = [i for i, (kind, _) in enumerate(graph.events) if kind == "sync"]
        assert len(stamps) == 1 and graph.landed(), f"control: the pass landed once: {graph.events}"
        assert len(writes) == 2, f"control: branches, then the squash it found: {graph.events}"
        assert stamps[0] > max(writes), (
            f"the pass was stamped landed before a graph write it depends on: {graph.events}"
        )

    async def test_only_the_two_git_derived_passes_are_skipped(self) -> None:
        """The forge pass reads a source outside this repository; the vanished pass answers
        about branches that are no longer in the refs at all. Neither is a function of what the
        refs currently say, so "nothing moved" is not evidence about either — and putting one
        behind the guard would silently stop recording real merges."""
        graph = _RecordingGraph()

        first = await self._pass(graph)
        second = await self._pass(graph)

        assert sorted(first) == ["content", "forge", "git", "vanished"], (
            f"control: a first pass runs every merge pass: {first}"
        )
        assert sorted(second) == ["forge", "vanished"], (
            f"on a landed repository where nothing moved the skip may cover exactly the two "
            f"passes whose answers are a function of the refs; ran {second}"
        )


#: Ten times the paths the largest measured plan named (``tests/scale_profile.py``).
_TEN_TIMES_THE_LARGEST_PLAN = OVERLAY_PLAN_PATHS * HEADROOM


@pytest.mark.asyncio
class TestAPlanStaysSmallWhateverTheBranchChanged:
    """The plan crosses Temporal; the branch's path lists must not ride in it.

    Measured on the stand (keycloak, 2026-11-30 … 12-03): the planner's result carried every
    overlay's ``keep`` and ``rescan`` — about 100 bytes a path — and grew past Temporal's 2 MB
    result wall whenever the stale overlays together differed from the base by ~20 000 files.
    Temporal then refused the result ("Complete result exceeds size limit", later the 4 MB gRPC
    wall), no plan reached the workflow and none of keycloak's overlays was rebuilt that pass.
    The lists now travel in a file on the shared volume the worker already reads the tree from.
    """

    async def _planning(self, tmp_path: Path, files: int) -> Any:  # noqa: ANN401
        from orchestrator_service.activities.sync_branches import (
            StaleOverlaySpec,
            plan_overlay_recompute_v2,
        )

        async def _list(_repo_dir: Path) -> BranchReport:
            return BranchReport(
                refs=[BranchRef("main", "base2"), BranchRef("feat/x", "head1")],
            )

        async def _changed(_d: Path, *, base: str, head: str) -> list[str]:
            del base, head
            return [f"module_{i // 100}/src/main/java/org/example/File{i}.java" for i in range(files)]

        with patch(
            "orchestrator_service.activities.sync_branches.list_branches", _list,
        ), patch(
            "orchestrator_service.activities.sync_branches.changed_paths", _changed,
        ), patch(
            "orchestrator_service.activities.sync_branches.settings",
        ) as cfg:
            cfg.clones_dir = str(tmp_path)
            return await plan_overlay_recompute_v2(
                PID,
                [RepoToSync(name="api", repo_id=REPO_A, default_branch="main")],
                [StaleOverlaySpec(repo_id=REPO_A, branch="feat/x", tip="head1")],
            )

    async def test_the_result_weighs_the_same_for_one_file_and_ten_times_the_largest_plan(
        self, tmp_path: Path,
    ) -> None:
        from ai_council_shared.temporal_wire import wire_bytes

        # Volumes of one name length: the paths file's own path is in the plan.
        small = wire_bytes(await self._planning(tmp_path / "a", 1))
        large = wire_bytes(await self._planning(tmp_path / "b", _TEN_TIMES_THE_LARGEST_PLAN))

        assert large == small, (small, large)
        assert large < 4_096, large

    async def test_the_lists_arrive_whole_in_the_paths_file(self, tmp_path: Path) -> None:
        planning = await self._planning(tmp_path, _TEN_TIMES_THE_LARGEST_PLAN)

        plan = _with_paths(planning.plans[0])
        assert len(plan.keep) == _TEN_TIMES_THE_LARGEST_PLAN
        # Never analysed: the first pass is a full one, so rescan is the whole difference.
        assert plan.rescan == plan.keep
        assert plan.keep[0] == "api/module_0/src/main/java/org/example/File0.java"
        # On the shared volume, inside the overlay area, where the worker may read it.
        assert Path(planning.plans[0].paths_file).is_relative_to(tmp_path)
