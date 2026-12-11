"""Council's answer to "which of my stands still have a task?"

The agent's orphan sweep condemns whatever this does NOT vouch for, which makes
the failure modes asymmetric: a wrong "alive" leaks disk, a wrong "dead" deletes
a user's work. Everything here is shaped by that asymmetry.

The signature test is not ceremony. The hub calls every agent-initiated handler
as ``handler(payload, vm_id)`` positionally, and a handler is only ever reached
through it — so a mismatch is invisible to types, lint and every unit test that
calls the handler directly. Shipped once (2026-08-06) and surfaced live as

    TypeError: handle() takes 1 positional argument but 2 were given

with the sweep dutifully failing closed and logging "could not ask Council"
every quarter hour.
"""
from __future__ import annotations

import inspect

import pytest
from agent_gateway.handlers.filter_live_tasks import (
    make_filter_live_tasks_handler,
)
from ai_council_proto.ai_council.agent.v1 import FilterLiveTasksRequest
from ai_council_proto.ai_council.state.v1 import GetTaskResponse, Task
from grpclib import GRPCError
from grpclib import Status as GRPCStatus


class _State:
    def __init__(
        self,
        alive: set[str],
        *,
        raises: set[str] | None = None,
        grpc_errors: dict[str, GRPCStatus] | None = None,
        silent_errors: dict[str, GRPCStatus] | None = None,
    ) -> None:
        self._alive = alive
        self._raises = raises or set()
        self._grpc_errors = grpc_errors or {}
        # An error whose MESSAGE says nothing — what a driver-level failure looks like when it
        # reaches the wire. `grpc_errors` above carries the id in its text, so a test using it
        # cannot tell the handler's own naming from the fixture's.
        self._silent_errors = silent_errors or {}
        self.asked: list[str] = []

    async def get_task(self, request: object) -> GetTaskResponse:
        task_id = request.task_id  # type: ignore[attr-defined]
        self.asked.append(task_id)
        silent = self._silent_errors.get(task_id)
        if silent is not None:
            raise GRPCError(silent)
        status = self._grpc_errors.get(task_id)
        if status is not None:
            raise GRPCError(status, f"Task not found: {task_id}")
        if task_id in self._raises:
            msg = "state-service unavailable"
            raise RuntimeError(msg)
        if task_id in self._alive:
            return GetTaskResponse(task=Task(id=task_id))
        return GetTaskResponse()


@pytest.mark.asyncio
class TestItAnswersWithWhatIsAlive:
    async def test_only_the_live_ids_come_back(self) -> None:
        state = _State(alive={"a", "c"})
        handler = make_filter_live_tasks_handler(state_client=state)

        response = await handler(
            FilterLiveTasksRequest(task_ids=["a", "b", "c"]), "vm-1",
        )

        assert sorted(response.live_task_ids) == ["a", "c"]

    async def test_a_task_council_never_had_is_simply_absent(self) -> None:
        state = _State(alive=set())
        handler = make_filter_live_tasks_handler(state_client=state)

        response = await handler(FilterLiveTasksRequest(task_ids=["gone"]), "vm-1")

        assert list(response.live_task_ids) == []

    async def test_an_empty_question_gets_an_empty_answer(self) -> None:
        state = _State(alive={"a"})
        handler = make_filter_live_tasks_handler(state_client=state)

        response = await handler(FilterLiveTasksRequest(task_ids=[]), "vm-1")

        assert list(response.live_task_ids) == []
        assert state.asked == []


@pytest.mark.asyncio
class TestAFailedLookupIsNeverAnOmission:
    """An omission means "delete its stand". So a lookup that could not answer
    must raise — the hub turns that into an error response and the agent's sweep
    reclaims nothing this pass — rather than quietly leaving the id out."""

    async def test_it_raises_instead_of_dropping_the_id(self) -> None:
        state = _State(alive={"a"}, raises={"b"})
        handler = make_filter_live_tasks_handler(state_client=state)

        with pytest.raises(RuntimeError):
            await handler(FilterLiveTasksRequest(task_ids=["a", "b"]), "vm-1")

    async def test_the_refusal_names_the_id_that_caused_it(self) -> None:
        """Production, 2026-09-14: this answer failed 586 times over three days on one VM while
        the gateway log said only `agent-initiated handler raised op=filter_live_tasks`. The id
        responsible — `<uuid>.claude`, a task's HOME read as a stand — had to be recovered from
        ANOTHER service's log. The sweep is fail-closed by design, so an unnamed failure is paid
        on every pass until someone correlates two logs.

        The error here carries **no message at all**, which is the shape that made the change
        necessary and the only shape that can prove it: the first version of this test used the
        fake's own `Task not found: <id>` text, so it passed with the wrapping REMOVED — the id
        was coming from the fixture, not from the handler."""
        state = _State(alive=set(), silent_errors={"04163f9c.claude": GRPCStatus.UNKNOWN})
        handler = make_filter_live_tasks_handler(state_client=state)

        with pytest.raises(GRPCError) as caught:
            await handler(
                FilterLiveTasksRequest(task_ids=["04163f9c.claude"]), "vm-1",
            )

        assert "04163f9c.claude" in str(caught.value.message), caught.value.message
        assert caught.value.status is GRPCStatus.UNKNOWN, "the status must survive the wrapping"

    async def test_an_unavailable_state_service_answers_nothing(self) -> None:
        """The distinction that matters: "I could not look it up" is not "it is
        gone". A degraded state-service must not read as a licence to delete."""
        state = _State(alive=set(), grpc_errors={"a": GRPCStatus.UNAVAILABLE})
        handler = make_filter_live_tasks_handler(state_client=state)

        with pytest.raises(GRPCError):
            await handler(FilterLiveTasksRequest(task_ids=["a"]), "vm-1")


@pytest.mark.asyncio
class TestNotFoundIsAnAnswer:
    """``GetTask`` reports an absent task by RAISING ``NOT_FOUND``, not by
    returning an empty response — so "any exception means we could not answer"
    made the one case this sweep exists for indistinguishable from an outage.

    Shipped that way and caught live 2026-08-06: every pass logged "could not
    ask Council" while state-service was answering perfectly well,
    ``NOT_FOUND: Task not found: 09fb7a88-…`` — the exact fact the sweep needed.
    """

    async def test_a_not_found_task_is_reported_dead(self) -> None:
        state = _State(alive={"b"}, grpc_errors={"a": GRPCStatus.NOT_FOUND})
        handler = make_filter_live_tasks_handler(state_client=state)

        response = await handler(
            FilterLiveTasksRequest(task_ids=["a", "b"]), "vm-1",
        )

        assert list(response.live_task_ids) == ["b"]

    async def test_all_not_found_is_a_valid_empty_answer(self) -> None:
        """A VM whose every stand is orphaned is the normal state of a machine
        that has been used for a while — it must not look like a failure."""
        state = _State(
            alive=set(),
            grpc_errors={"a": GRPCStatus.NOT_FOUND, "b": GRPCStatus.NOT_FOUND},
        )
        handler = make_filter_live_tasks_handler(state_client=state)

        response = await handler(
            FilterLiveTasksRequest(task_ids=["a", "b"]), "vm-1",
        )

        assert list(response.live_task_ids) == []

    async def test_one_outage_among_the_not_founds_still_fails_closed(
        self,
    ) -> None:
        """Partial credit is not on offer: if any id could not be resolved, the
        answer is unusable, because the agent deletes by omission."""
        state = _State(
            alive=set(),
            grpc_errors={
                "a": GRPCStatus.NOT_FOUND,
                "b": GRPCStatus.UNAVAILABLE,
            },
        )
        handler = make_filter_live_tasks_handler(state_client=state)

        with pytest.raises(GRPCError):
            await handler(FilterLiveTasksRequest(task_ids=["a", "b"]), "vm-1")


class TestItIsCallableTheWayTheHubCallsIt:
    @pytest.mark.asyncio
    async def test_two_positional_arguments(self) -> None:
        """``handler(payload, vm_id)`` — the hub's shape for every
        agent-initiated op. A keyword-only ``vm_id`` type-checks, lints and
        unit-tests fine, and fails at runtime on the only path that exists."""
        state = _State(alive=set())
        handler = make_filter_live_tasks_handler(state_client=state)

        await handler(FilterLiveTasksRequest(task_ids=["x"]), "vm-1")

    def test_the_signature_accepts_the_hub_s_call(self) -> None:
        handler = make_filter_live_tasks_handler(state_client=_State(alive=set()))

        # Raises TypeError if the hub's call would not bind.
        inspect.signature(handler).bind(
            FilterLiveTasksRequest(task_ids=[]), "vm-1",
        )


@pytest.mark.asyncio
class TestItDoesNotTurnOneSweepIntoHundredsOfLookups:
    async def test_the_batch_is_bounded(self) -> None:
        """A VM with a long backlog must not blow the agent's 15 s ask budget.
        The remainder is learned on the next pass — reclaiming late is fine."""
        state = _State(alive=set())
        handler = make_filter_live_tasks_handler(state_client=state)

        await handler(
            FilterLiveTasksRequest(task_ids=[f"t{i}" for i in range(500)]), "vm-1",
        )

        assert len(state.asked) <= 200
