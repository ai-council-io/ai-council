"""Council-side handler for the agent-initiated ``filter_live_tasks`` op.

The agent's orphan sweep holds a list of task ids it has stands for and needs to
know which of them still exist. Council is the only authority on that, and it
keeps no inventory of stands — so the question can only travel agent → Council,
and this answers it.

Why the answer is the LIVE subset and never the dead one: the agent condemns
whatever is not in the reply, so an empty or partial answer must mean "reclaim
nothing". Returning the dead set would turn every Council-side hiccup — a
degraded state-service, a truncated read — into "delete all of them".

For the same reason a lookup that FAILS raises rather than omitting the id: an
omission is an instruction to delete, so it must never be the way an error is
reported. The hub turns the exception into an ``AgentRpcResponse.error`` and the
agent's sweep treats that as "reclaim nothing this pass".
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Protocol

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    FilterLiveTasksRequest,
    FilterLiveTasksResponse,
)
from ai_council_proto.ai_council.state.v1 import GetTaskRequest, GetTaskResponse
from ai_council_shared.task_status import FINISHED_TASK_STATUSES
from grpclib import GRPCError
from grpclib import Status as GRPCStatus

logger = structlog.get_logger(__name__)

# A sweep asks about everything on the disk; a VM that has accumulated hundreds
# of stands must not turn one sweep into hundreds of state-service round trips
# inside the agent's 15 s budget. Beyond this the sweep simply learns about the
# rest on its next pass — reclaiming late is fine, reclaiming wrongly is not.
_MAX_IDS_PER_CALL = 200

# Statuses after which the stand's compose stack has no purpose — the shared answer
# (``ai_council_shared.task_status``), the same one a task token ends on. The stand and
# its worktree stay either way — the user may come back to read the diff — but a
# finished task left 25 containers running for hours on 2026-08-10.
#
# Anything NOT in that set is treated as still working, deliberately: the
# conservative reading of an unrecognised status keeps a stack alive, while the
# reckless one kills a verification the worker is running against.
_TERMINAL_STATUSES: frozenset[str] = FINISHED_TASK_STATUSES


class _StateClientLike(Protocol):
    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse: ...


def make_filter_live_tasks_handler(
    *, state_client: _StateClientLike,
) -> Callable[..., Awaitable[FilterLiveTasksResponse]]:
    """Build the handler bound to a state-service client."""

    async def handle(
        request: FilterLiveTasksRequest, vm_id: str = "",
    ) -> FilterLiveTasksResponse:
        # ``(payload, vm_id)`` positionally — the shape the hub calls every
        # agent-initiated handler with, same as ``task_diff_changed``.
        asked = list(request.task_ids)[:_MAX_IDS_PER_CALL]
        live: list[str] = []
        finished: list[str] = []
        for task_id in asked:
            if not task_id:
                continue
            try:
                response = await state_client.get_task(
                    GetTaskRequest(task_id=task_id),
                )
            except GRPCError as exc:
                # NOT_FOUND is the ANSWER, not a failure: ``GetTask`` reports an
                # absent task by raising it rather than returning an empty
                # response. Treating every exception as "could not answer" made
                # the one case this sweep exists for look like an outage — every
                # pass logged "could not ask Council" while state-service was
                # replying perfectly well (live, 2026-08-06).
                if exc.status is GRPCStatus.NOT_FOUND:
                    continue
                # Anything else means we do not KNOW. Propagate: an omission is
                # an instruction to delete, so it must never be how an error is
                # reported. The hub answers with an error and the agent's sweep
                # reclaims nothing this pass.
                #
                # Carrying the ID into the refusal is the part production paid for. The answer
                # failed 586 times over three days on one VM while the log said only
                # "agent-initiated handler raised op=filter_live_tasks": the id responsible
                # (`<uuid>.claude`, the task's home read as a stand) appeared only in
                # state-service's log, so learning which id it was meant correlating two
                # services. Fail-closed means this is paid on every pass until someone reads it.
                raise GRPCError(
                    exc.status,
                    f"could not resolve task {task_id!r}: {exc.message}",
                ) from exc
            if response.task is not None and response.task.id:
                live.append(task_id)
                # A finished task stays LIVE — deletion is the user's explicit
                # signal, not a consequence of finishing. It is only named
                # separately so the agent can stop its stack, which is reversible.
                if (response.task.status or "") in _TERMINAL_STATUSES:
                    finished.append(task_id)
        logger.info(
            "filter_live_tasks: answered",
            vm_id=vm_id, asked=len(asked), live=len(live), finished=len(finished),
        )
        return FilterLiveTasksResponse(
            live_task_ids=live, finished_task_ids=finished,
        )

    return handle


__all__ = ["make_filter_live_tasks_handler"]
