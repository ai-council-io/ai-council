"""A turn an agent would run as the wrong person never reaches it (RN-3.1c).

Since RN-3.1 an agent asks Council whom each task acts as (``request_task_identity``) and runs the
task as its owner, and says so in its hello (``AgentHello.capabilities``). An agent whose toolkit
predates that runs every task with its machine's credential, which Council reads as the machine's
owner. For the owner's own task nothing changes. For anyone else's task it would show that person
the machine owner's projects and record their work as the machine owner's — so such a turn is ended in words
instead, telling the person what fixes it: updating the toolkit.

What it does not judge:

* An agent that has the capability: it asks per task, and Council answers for the task's owner or
  refuses — that refusal is the agent's to word (``council_agent.task_identity``).
* Operations other than a worker turn and a toolkit update. A commit is signed with the machine's
  git identity on such an agent, and a push uses the machine owner's forge connection — both as
  before RN-3.1.

A toolkit update is the other thing such an agent cannot do: see ``old_updater_refusal``.
"""

from __future__ import annotations

from typing import Protocol

from ai_council_proto.ai_council.state.v1 import (
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
    GetTaskRequest,
    GetTaskResponse,
)

#: Spelled alike in ``council_agent.capabilities`` — the two packages share no code, a test holds them.
TASK_IDENTITY_CAPABILITY = "task_identity"

#: The chat's error code for a turn refused because the machine's agent is too old to act as its owner.
TOOLKIT_OUTDATED_CODE = "toolkit_outdated"

TOOLKIT_OUTDATED_MESSAGE = (
    "This machine's agent toolkit is too old to act as a task's owner, so this task would reach "
    "Council as the machine's owner instead of you. The turn did not start. Ask the machine's owner "
    "to update the toolkit on the Machines page, then send the message again."
)


#: Names the guide's section in words, not a file: the open build's VM guide and the offline
#: bundle's guide each carry it, and a reader has only one of the two.
OLD_UPDATER_MESSAGE = (
    "This machine's agent was installed before Council shipped it as one runtime archive, and its "
    "updater cannot read what Council serves now. Nothing was changed on the machine. Run the agent "
    "installer on it once more with the token it already has, not a new one from Enrol VM, which "
    "would register a second machine: the install guide's section on updating the agent on a VM "
    "gives the command."
)


def old_updater_refusal(capabilities: frozenset[str]) -> str:
    """Why this machine's updater cannot take an update, or "" when it may be asked.

    An updater from the wheels era fails on the current manifest and does not restart the agent, so
    its answer never reaches Council: the page would wait out the whole deadline for nothing (measured
    2026-11-02, release 10-25). Capabilities came with RN-3.1, before the runtime archive and its updater
    (RN-7.1), so an agent naming none cannot be on the archive. The reverse does not hold: an agent
    built between the two names one and still has the old updater; that road ends at the deadline.
    """
    return "" if TASK_IDENTITY_CAPABILITY in capabilities else OLD_UPDATER_MESSAGE


class StateClientLike(Protocol):
    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse: ...
    async def get_developer_vm(self, request: GetDeveloperVmRequest, /) -> GetDeveloperVmResponse: ...


async def old_toolkit_refusal(
    state_client: StateClientLike, *, capabilities: frozenset[str], vm_id: str, task_id: str,
) -> str:
    """The sentence ending a turn the agent would run as someone else, or "" when it may run.

    A failed lookup raises: the caller has armed nothing yet, so the dispatch is retried rather than
    a turn being refused for a reason that was never established.
    """
    if TASK_IDENTITY_CAPABILITY in capabilities:
        return ""
    task = (await state_client.get_task(GetTaskRequest(task_id=task_id))).task
    machine = (await state_client.get_developer_vm(GetDeveloperVmRequest(vm_id=vm_id))).vm
    if task.user_id == machine.user_id:
        return ""
    return TOOLKIT_OUTDATED_MESSAGE


__all__ = [
    "OLD_UPDATER_MESSAGE",
    "TASK_IDENTITY_CAPABILITY",
    "TOOLKIT_OUTDATED_CODE",
    "TOOLKIT_OUTDATED_MESSAGE",
    "StateClientLike",
    "old_toolkit_refusal",
    "old_updater_refusal",
]
