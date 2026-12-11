"""A finished task keeps its stand and loses its running stack.

2026-08-10: task 55ece313 finished its turn and left **25 containers** running
inside its stand — the whole ai-council compose stack the worker had brought up to
verify in a browser. Nothing tears that down: `reclaim_stands_without_tasks` only
acts when the task ROW is gone, and the disk-pressure cache reclaim only drops a
container when space runs short. A finished task's runtime simply kept running.

The stand itself must stay. That decision is deliberate and already encoded —
"a stand lives while its task row lives; deletion is the user's explicit signal" —
because the user may come back to read the diff. What has no purpose after the
task is done is the RUNNING STACK.

This handler already fetches the whole task via `GetTask` to answer "does it
exist", so the status is on hand and the answer costs nothing extra: no new RPC,
no second round trip, and — the reason this shape was chosen over a workflow-side
hook — no change to `task_lifecycle`, which is a long-lived Temporal workflow
where an ungated command change zombifies every in-flight execution.

The safety direction is the opposite of `live_task_ids`, and that asymmetry is the
point: `live_task_ids` drives an irreversible delete, so an omission must never
mean "dead". `finished_task_ids` drives a reversible stop, so an omission merely
means "not this pass".
"""
from __future__ import annotations

import pytest
from agent_gateway.handlers.filter_live_tasks import make_filter_live_tasks_handler
from ai_council_proto.ai_council.agent.v1 import FilterLiveTasksRequest
from ai_council_proto.ai_council.state.v1 import GetTaskResponse, Task
from grpclib import GRPCError
from grpclib import Status as GRPCStatus

_A = "11111111-1111-4111-8111-111111111111"
_B = "22222222-2222-4222-8222-222222222222"
_C = "33333333-3333-4333-8333-333333333333"


class _State:
    def __init__(self, statuses: dict[str, str | None]) -> None:
        self._statuses = statuses
        self.asked: list[str] = []

    async def get_task(self, request, /):  # noqa: ANN001, ANN202
        self.asked.append(request.task_id)
        status = self._statuses.get(request.task_id)
        if status is None:
            raise GRPCError(GRPCStatus.NOT_FOUND, "no such task")
        return GetTaskResponse(task=Task(id=request.task_id, status=status))


@pytest.mark.asyncio
class TestFinishedTasksAreNamed:
    @pytest.mark.parametrize("terminal", ["completed", "archived", "abandoned"])
    async def test_a_terminal_status_is_reported_finished(
        self, terminal: str,
    ) -> None:
        handler = make_filter_live_tasks_handler(state_client=_State({_A: terminal}))

        resp = await handler(FilterLiveTasksRequest(task_ids=[_A]), "vm-1")

        assert list(resp.finished_task_ids) == [_A]

    @pytest.mark.parametrize("working", ["created", "analyzing", "active", "submitted"])
    async def test_a_working_task_is_never_reported_finished(
        self, working: str,
    ) -> None:
        """Stopping the stack of a task still being worked on would kill the very
        thing the worker is verifying against."""
        handler = make_filter_live_tasks_handler(state_client=_State({_A: working}))

        resp = await handler(FilterLiveTasksRequest(task_ids=[_A]), "vm-1")

        assert list(resp.finished_task_ids) == []

    async def test_a_finished_task_is_still_live(self) -> None:
        """The load-bearing distinction. `live_task_ids` drives deletion, so a
        finished task must remain in it — otherwise this change would start
        deleting the stands of every completed task, which is exactly the
        behaviour the stand-lifetime decision rejected."""
        handler = make_filter_live_tasks_handler(state_client=_State({_A: "completed"}))

        resp = await handler(FilterLiveTasksRequest(task_ids=[_A]), "vm-1")

        assert list(resp.live_task_ids) == [_A]

    async def test_a_deleted_task_appears_in_neither_list(self) -> None:
        """NOT_FOUND means the row is gone: the ORPHAN path owns it, and naming it
        finished as well would have two mechanisms acting on one stand."""
        handler = make_filter_live_tasks_handler(state_client=_State({_A: None}))

        resp = await handler(FilterLiveTasksRequest(task_ids=[_A]), "vm-1")

        assert list(resp.live_task_ids) == []
        assert list(resp.finished_task_ids) == []

    async def test_a_mixed_batch_is_split_correctly(self) -> None:
        handler = make_filter_live_tasks_handler(
            state_client=_State({_A: "active", _B: "completed", _C: None}),
        )

        resp = await handler(FilterLiveTasksRequest(task_ids=[_A, _B, _C]), "vm-1")

        assert set(resp.live_task_ids) == {_A, _B}
        assert list(resp.finished_task_ids) == [_B]


@pytest.mark.asyncio
class TestTheErrorContractIsUnchanged:
    async def test_a_non_notfound_error_still_propagates(self) -> None:
        """The existing guarantee: an error must not look like an omission,
        because for `live_task_ids` an omission is an instruction to delete."""

        class _Broken:
            async def get_task(self, request, /):  # noqa: ANN001, ANN202
                raise GRPCError(GRPCStatus.UNAVAILABLE, "state-service down")

        handler = make_filter_live_tasks_handler(state_client=_Broken())

        with pytest.raises(GRPCError):
            await handler(FilterLiveTasksRequest(task_ids=[_A]), "vm-1")

    async def test_an_unknown_status_is_treated_as_working(self) -> None:
        """A status this code has never heard of must not be guessed terminal:
        the conservative reading keeps a stack alive, the reckless one kills a
        running verification."""
        handler = make_filter_live_tasks_handler(
            state_client=_State({_A: "some_future_status"}),
        )

        resp = await handler(FilterLiveTasksRequest(task_ids=[_A]), "vm-1")

        assert list(resp.finished_task_ids) == []
        assert list(resp.live_task_ids) == [_A]
