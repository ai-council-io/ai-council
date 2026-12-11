"""A review run is dispatched ONE WAVE per workflow execution, and every dispatch is bounded (ADR-169).

Production, 2026-09-25: one review of 270 files went to Temporal as ONE `ReviewGroupsWorkflow`
start of 199 calls and 12 939 026 bytes; the gRPC frontend refused it at 4 MiB and the run
reported "could not reach the model" (``knowledge/note/051d7b47…``). Since then:

* the judge cuts a run into dispatches of at most `REVIEW_CALLS_IN_FLIGHT` calls — one wave each,
  the unit the workflow runs anyway — sent one after another, their answers concatenated in order;
* every dispatch carries the project whose rules its groups NAME (``rules_project_id``) and the
  run's one checkout name, so all of them stand in one tree;
* each is waited out under `review_run_budget_seconds` of its own calls, and the waits add up to
  the run's ceiling;
* a dispatch that fails costs ITS groups, not the run's;
* both of Temporal's size walls are named — 2 MiB (``limit.blobSize.error``) and 4 MiB (the
  frontend's gRPC receive limit) — with two different sentences, and neither says "model";
* a dispatch heavier than `REVIEW_DISPATCH_CAP_BYTES` is refused by name BEFORE it is sent, so the
  bound is checked by the sender rather than discovered by the server;
* each group's answer must say it read every rule it was sent (``rules_read``); a count that
  disagrees fails that group, because a unit signed with rules its model did not read is a
  review that read less than it claims.
"""
from __future__ import annotations

import pytest
from ai_council_shared.agent_budgets import REVIEW_CALLS_IN_FLIGHT, review_run_budget_seconds
from ai_council_shared.agent_job_contract import (
    ReviewGroupInput,
    ReviewUnitInput,
    wrap_review_answer,
)
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from review_service.group_judge import REVIEW_DISPATCH_CAP_BYTES, TemporalGroupJudge
from temporalio.service import RPCError, RPCStatusCode

from tests.scale_profile import TEMPORAL_BLOB_REFUSAL, TEMPORAL_GRPC_REFUSAL

PID = "11111111-1111-1111-1111-111111111111"
_ADDRESS = ReviewMaterialAddress(
    project_id=PID, repo_id="rid", base_sha="base-sha", head_sha="head-sha",
)


def _group(i: int, *, refs: int = 2, hunks: str = "") -> ReviewGroupInput:
    return ReviewGroupInput(
        anchor=f"d{i}",
        units=[ReviewUnitInput(path=f"d{i}/a.py", operation="modified", hunks=hunks)],
        rule_refs=[f"{i:032x}{r}.md"[-35:] for r in range(refs)],
        model="claude-opus-5", language="en",
    )


class _Temporal:
    """Answers each dispatch the way the workflow would: one outcome per group, each reply in the
    v10 envelope counting the rules the group named — unless a test scripts otherwise."""

    def __init__(self) -> None:
        self.dispatches: list[dict[str, object]] = []
        self.refuse: dict[int, Exception] = {}
        self.short_read: set[str] = set()

    async def execute_workflow(self, name: str, arg: object, **kwargs: object) -> object:
        assert isinstance(arg, ReviewGroupsInput)
        index = len(self.dispatches)
        self.dispatches.append({"name": name, "arg": arg, **kwargs})
        if index in self.refuse:
            raise self.refuse[index]
        return [
            ReviewGroupOutcome(
                anchor=g.anchor,
                reply=wrap_review_answer(
                    f"reply for {g.anchor}", ["claude-opus-5"],
                    rules_read=len(g.rules) + len(g.rule_refs) - (g.anchor in self.short_read),
                ),
            )
            for g in arg.groups
        ]


def _judge(temporal: _Temporal) -> TemporalGroupJudge:
    judge = TemporalGroupJudge(
        host="temporal:7233", namespace="ai-council", task_queue="ai-council-orchestrator",
    )
    judge._client = temporal  # type: ignore[assignment]  # noqa: SLF001 - the seam under test
    return judge


async def _judged(temporal: _Temporal, groups: list[ReviewGroupInput]) -> list:
    return list(await _judge(temporal)(groups, address=_ADDRESS, rules_project_id=PID))


class TestOneWaveADispatch:
    @pytest.mark.asyncio
    async def test_a_run_goes_out_in_waves_and_comes_back_in_order(self) -> None:
        temporal = _Temporal()
        groups = [_group(i) for i in range(2 * REVIEW_CALLS_IN_FLIGHT + 5)]

        judgements = await _judged(temporal, groups)

        sizes = [len(d["arg"].groups) for d in temporal.dispatches]  # type: ignore[attr-defined]
        assert sizes == [REVIEW_CALLS_IN_FLIGHT, REVIEW_CALLS_IN_FLIGHT, 5]
        assert [j.reply for j in judgements] == [f"reply for {g.anchor}" for g in groups]

    @pytest.mark.asyncio
    async def test_every_dispatch_names_the_rules_project_and_the_runs_one_tree(self) -> None:
        temporal = _Temporal()

        await _judged(temporal, [_group(i) for i in range(REVIEW_CALLS_IN_FLIGHT + 1)])

        inputs = [d["arg"] for d in temporal.dispatches]
        assert {i.rules_project_id for i in inputs} == {PID}  # type: ignore[attr-defined]
        names = {i.checkout_name for i in inputs}  # type: ignore[attr-defined]
        assert len(names) == 1 and "" not in names, names
        ids = [d["id"] for d in temporal.dispatches]
        assert len(set(ids)) == len(ids), "two dispatches of one run shared a workflow id"

    @pytest.mark.asyncio
    async def test_each_dispatch_is_waited_out_under_its_own_budget(self) -> None:
        temporal = _Temporal()
        waits: list[float] = []
        judge = _judge(temporal)

        import asyncio

        real_wait_for = asyncio.wait_for

        async def _recording(awaitable, timeout):  # type: ignore[no-untyped-def]
            waits.append(timeout)
            return await real_wait_for(awaitable, timeout)

        import review_service.group_judge as module

        original = module.asyncio.wait_for
        module.asyncio.wait_for = _recording  # type: ignore[assignment]
        try:
            groups = [_group(i) for i in range(REVIEW_CALLS_IN_FLIGHT + 3)]
            await judge(groups, address=_ADDRESS, rules_project_id=PID)
        finally:
            module.asyncio.wait_for = original  # type: ignore[assignment]

        assert waits == [
            review_run_budget_seconds(REVIEW_CALLS_IN_FLIGHT), review_run_budget_seconds(3),
        ]
        assert sum(waits) == review_run_budget_seconds(len(groups))


class TestAFailedDispatchCostsItsOwnGroups:
    @pytest.mark.asyncio
    async def test_the_other_waves_are_still_judged(self) -> None:
        temporal = _Temporal()
        temporal.refuse[1] = RuntimeError("temporal restarted")
        groups = [_group(i) for i in range(2 * REVIEW_CALLS_IN_FLIGHT + 1)]

        judgements = await _judged(temporal, groups)

        failed = [j for j in judgements if j.reason]
        assert len(failed) == REVIEW_CALLS_IN_FLIGHT
        assert all("temporal restarted" in j.reason for j in failed)
        assert judgements[0].reply and judgements[-1].reply


class TestBothWallsAreNamed:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "sentence", "wall"),
        [
            (RPCStatusCode.INVALID_ARGUMENT, TEMPORAL_BLOB_REFUSAL, "2 MiB"),
            (RPCStatusCode.RESOURCE_EXHAUSTED, TEMPORAL_GRPC_REFUSAL, "4 MiB"),
        ],
    )
    async def test_a_size_refusal_says_nothing_started_and_names_its_wall(
        self, status: RPCStatusCode, sentence: str, wall: str,
    ) -> None:
        temporal = _Temporal()
        temporal.refuse[0] = RPCError(sentence, status, b"")

        judgements = await _judged(temporal, [_group(0)])

        reason = judgements[0].reason
        assert "never started" in reason
        assert wall in reason
        assert "model" not in reason.split("Root cause")[0].replace("no model was called", "")


class TestTheSenderBoundsTheMessage:
    @pytest.mark.asyncio
    async def test_a_dispatch_over_the_cap_is_refused_before_it_is_sent(self) -> None:
        temporal = _Temporal()
        heavy = "+" + "Ж" * (REVIEW_DISPATCH_CAP_BYTES // 3)

        judgements = await _judged(temporal, [_group(0, hunks=heavy)])

        assert temporal.dispatches == []
        assert str(REVIEW_DISPATCH_CAP_BYTES) in judgements[0].reason
        assert "Nothing was judged" in judgements[0].reason


class TestTheDoerSaysWhatItRead:
    @pytest.mark.asyncio
    async def test_a_group_that_read_fewer_rules_than_it_named_fails_alone(self) -> None:
        temporal = _Temporal()
        temporal.short_read.add("d1")

        judgements = await _judged(temporal, [_group(0), _group(1), _group(2)])

        assert judgements[0].reply and judgements[2].reply
        assert "read 1 of the 2 rule(s)" in judgements[1].reason
