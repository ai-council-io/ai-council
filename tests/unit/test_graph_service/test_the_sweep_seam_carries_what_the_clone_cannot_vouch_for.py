"""The graph-service hop of ADR-167: every new field crosses the servicer in both directions.

The domain half is proven against real Neo4j (``tests/integration/test_a_branch_that_returns_on_
its_line.py``). What a fake CAN prove is the seam, and the seam is where fields die silently: a
request field the servicer does not forward is a caller's instruction thrown away, and a result
field it does not copy into the response is a count nobody downstream can read.

Expectations are derived from the producers — the domain dataclasses and the generated proto
messages — rather than listed by hand, because a hand list is written by the same person who
would forget the field.
"""
from __future__ import annotations

import dataclasses
from typing import Any, TypeVar
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    AnchorReadmission as ProtoAnchorReadmission,
)
from ai_council_proto.ai_council.graph.v1 import (
    BranchSpec as ProtoBranchSpec,
)
from ai_council_proto.ai_council.graph.v1 import (
    ListStaleAnchorsRequest,
    ReadmitAnchorsRequest,
    SyncBranchesRequest,
)
from ai_council_proto.ai_council.graph.v1 import (
    StaleAnchor as ProtoStaleAnchor,
)
from graph_service.domain import anchors as anchors_domain
from graph_service.domain import branches
from grpclib import GRPCError
from grpclib.const import Status

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


def _servicer() -> Any:  # noqa: ANN401 — the servicer's constructor needs a store it never uses here
    from graph_service.audit import NullAuditEmitter
    from graph_service.servicer import GraphServiceImpl

    return GraphServiceImpl(repository=AsyncMock(), audit=NullAuditEmitter())  # type: ignore[arg-type]


_M = TypeVar("_M")


def _over_the_wire(message: _M) -> _M:
    """What the servicer actually receives: bytes, parsed back — not the object the test built."""
    return type(message)().parse(bytes(message))  # type: ignore[attr-defined]


@pytest.mark.asyncio
class TestTheSweepRequestReachesTheDomain:
    async def test_unmirrored_and_the_deferral_travel_and_the_count_comes_back(self) -> None:
        domain = AsyncMock(return_value=branches.SyncStats(deletions_deferred=3))
        request = _over_the_wire(SyncBranchesRequest(
            project_id=PID, repo_id=REPO,
            branches=[ProtoBranchSpec(name="main")],
            unmirrored=["feat/x", "feat/y"],
            deletions_deferred="the branch mirror has not listed the forge's heads yet",
        ))

        with patch("graph_service.branch_sync_rpcs.branches.sync_branches", domain), patch(
            "graph_service.branch_sync_rpcs.anchors.migrate_unanchored_to_default",
            AsyncMock(return_value=type("R", (), {"entries_anchored": 0, "left_unanchored": []})()),
        ), patch(
            "graph_service.branch_sync_rpcs.anchors.complete_anchors_for_repo", AsyncMock(return_value=0),
        ), patch(
            "graph_service.servicer.GraphServiceImpl._stale_overlays_after_sweep",
            AsyncMock(return_value=type(
                "S", (), {"overlays": [], "deferred": 0, "dormant": 0, "inactive": 0},
            )()),
        ):
            response = await _servicer().sync_branches(request)

        assert domain.await_args is not None
        kwargs = domain.await_args.kwargs
        assert kwargs["unmirrored"] == ["feat/x", "feat/y"]
        assert kwargs["deletions_deferred"] == (
            "the branch mirror has not listed the forge's heads yet"
        )
        assert response.deletions_deferred == 3

    async def test_a_request_that_says_nothing_keeps_todays_authority(self) -> None:
        """proto3 hands an old caller empty values; they must mean "authoritative as before"."""
        domain = AsyncMock(return_value=branches.SyncStats())
        request = _over_the_wire(SyncBranchesRequest(
            project_id=PID, repo_id=REPO, branches=[ProtoBranchSpec(name="main")],
        ))

        with patch("graph_service.branch_sync_rpcs.branches.sync_branches", domain), patch(
            "graph_service.branch_sync_rpcs.anchors.migrate_unanchored_to_default",
            AsyncMock(return_value=type("R", (), {"entries_anchored": 0, "left_unanchored": []})()),
        ), patch(
            "graph_service.branch_sync_rpcs.anchors.complete_anchors_for_repo", AsyncMock(return_value=0),
        ), patch(
            "graph_service.servicer.GraphServiceImpl._stale_overlays_after_sweep",
            AsyncMock(return_value=type(
                "S", (), {"overlays": [], "deferred": 0, "dormant": 0, "inactive": 0},
            )()),
        ):
            await _servicer().sync_branches(request)

        assert domain.await_args is not None
        kwargs = domain.await_args.kwargs
        assert kwargs["unmirrored"] == []
        assert kwargs["deletions_deferred"] == ""


@pytest.mark.asyncio
class TestStaleAnchorsCrossTheServicerWhole:
    async def test_every_field_the_domain_produces_is_on_the_wire(self) -> None:
        provable = anchors_domain.StaleAnchor(
            entry_fqn=f"{PID}::knowledge/note/a", branch="PROJ-10722", commit_sha="927c7351",
            anchor_state=anchors_domain.ANCHOR_ANCHORED, anchor_incarnation="2",
            branch_incarnation="3", branch_tip_sha="066187cf",
        )
        # The control for the verdict: a pending anchor names no commit git could be asked about.
        unprovable = dataclasses.replace(
            provable, entry_fqn=f"{PID}::knowledge/note/b", commit_sha="", anchor_state="pending",
        )
        with patch(
            "graph_service.branch_sync_rpcs.anchors.stale_anchors",
            AsyncMock(return_value=[provable, unprovable]),
        ):
            response = await _servicer().list_stale_anchors(
                _over_the_wire(ListStaleAnchorsRequest(project_id=PID, repo_id=REPO)),
            )

        wires = _over_the_wire(response).anchors
        for produced, wire in zip([provable, unprovable], wires, strict=True):
            for f in dataclasses.fields(anchors_domain.StaleAnchor):
                assert getattr(wire, f.name) == getattr(produced, f.name), (
                    f"StaleAnchor.{f.name} did not survive the servicer"
                )
            # The domain's verdict, not a rule the caller would have to spell again.
            assert wire.provable is produced.provable
        assert [wire.provable for wire in wires] == [True, False]
        # And the wire declares exactly what the domain produces — its fields and its verdict: a
        # field added on one side only is either a value nobody sends or a value nobody can read.
        assert {f.name for f in dataclasses.fields(anchors_domain.StaleAnchor)} | {"provable"} == {
            f.name for f in dataclasses.fields(ProtoStaleAnchor)
        }

    async def test_a_request_without_a_repository_is_refused_as_the_callers_fault(self) -> None:
        with pytest.raises(GRPCError) as caught:
            await _servicer().list_stale_anchors(ListStaleAnchorsRequest(project_id=PID))
        assert caught.value.status == Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestReadmissionCrossesTheServicer:
    async def test_the_proof_reaches_the_domain_and_the_counts_come_back(self) -> None:
        seen: list[anchors_domain.AnchorReadmission] = []

        async def fake_readmit(
            _store: object, *, project_id: str, repo_id: str,
            anchors: list[anchors_domain.AnchorReadmission],
        ) -> anchors_domain.ReadmitResult:
            assert (project_id, repo_id) == (PID, REPO)
            seen.extend(anchors)
            return anchors_domain.ReadmitResult(
                readmitted=[(anchors[0].entry_fqn, anchors[0].branch)], requested=len(anchors),
            )

        request = _over_the_wire(ReadmitAnchorsRequest(
            project_id=PID, repo_id=REPO,
            anchors=[
                ProtoAnchorReadmission(
                    entry_fqn=f"{PID}::knowledge/note/a", branch="feat/x", commit_sha="c1",
                    from_incarnation="1", to_incarnation="2",
                ),
                ProtoAnchorReadmission(
                    entry_fqn=f"{PID}::knowledge/note/b", branch="feat/x", commit_sha="c1",
                    from_incarnation="1", to_incarnation="2",
                ),
            ],
        ))

        with patch("graph_service.branch_sync_rpcs.anchors.readmit_anchors", fake_readmit):
            response = await _servicer().readmit_anchors(request)

        assert [dataclasses.asdict(a) for a in seen] == [
            {"entry_fqn": f"{PID}::knowledge/note/a", "branch": "feat/x", "commit_sha": "c1",
             "from_incarnation": "1", "to_incarnation": "2"},
            {"entry_fqn": f"{PID}::knowledge/note/b", "branch": "feat/x", "commit_sha": "c1",
             "from_incarnation": "1", "to_incarnation": "2"},
        ]
        assert (response.readmitted, response.changed_since_listed) == (1, 1)

    async def test_a_readmission_without_a_commit_is_refused(self) -> None:
        """No commit means git proved nothing — the domain refuses, the servicer says whose
        fault that is."""
        request = ReadmitAnchorsRequest(
            project_id=PID, repo_id=REPO,
            anchors=[ProtoAnchorReadmission(
                entry_fqn=f"{PID}::knowledge/note/a", branch="feat/x",
                from_incarnation="1", to_incarnation="2",
            )],
        )
        store = AsyncMock()
        servicer = _servicer()
        servicer._repo = store  # noqa: SLF001 — the real domain runs; only the store is doubled

        with pytest.raises(GRPCError) as caught:
            await servicer.readmit_anchors(request)

        assert caught.value.status == Status.INVALID_ARGUMENT
        store.query.assert_not_awaited()
