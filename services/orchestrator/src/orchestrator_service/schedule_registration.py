"""Creating a Temporal schedule or bringing it up to its definition in code, and removing a switched-off one.

Every schedule the orchestrator owns goes through `ensure_schedule`, and every one whose switch
is off through `remove_switched_off_schedule` — the open ones from `main.ensure_open_schedules`,
an extension's from its `ensure_schedules`. It lives apart from
`main` because the process runs `main` as `__main__`: importing `orchestrator_service.main`
from anywhere else would execute it a second time.
"""

from __future__ import annotations

import dataclasses
import logging

from temporalio.client import (
    Client,
    Schedule,
    ScheduleAlreadyRunningError,
    ScheduleUpdate,
    ScheduleUpdateInput,
)
from temporalio.service import RPCError, RPCStatusCode

logger = logging.getLogger(__name__)


async def ensure_schedule(
    client: Client,
    schedule_id: str,
    schedule: Schedule,
    *,
    detail: str = "",
) -> None:
    """Create the schedule, or bring an existing one up to the definition above.

    Every registration here used to be `create_schedule` with
    ``ScheduleAlreadyRunningError`` swallowed, on the reasoning that a restart must
    not wipe an operator's edits. The cost of that was invisible and total: on any
    install where the schedule already exists — which is all of them after the first
    run — a changed cron, a changed interval or a changed workflow ARGUMENT never
    arrived. The code said one thing and the deployment did another, with a green
    "already exists" line in between.

    The argument case is the sharp one: a schedule stores its workflow input as a
    payload in Temporal's own database, so renaming a field of that input leaves the
    next fire decoding yesterday's payload into today's dataclass.

    So the definition in code wins, and the operator's ``state`` — paused, notes,
    remaining actions — is carried over untouched, which is the part they actually
    own. The update runs on every startup rather than only on a detected difference:
    the server hands the action back with its arguments as opaque payloads, so
    comparing it to the dataclass we just built would report "changed" almost always
    and "unchanged" by accident.
    """
    try:
        await client.create_schedule(schedule_id, schedule)
        logger.info(
            "Created Temporal schedule: %s%s", schedule_id, f" ({detail})" if detail else "",
        )
        return
    except ScheduleAlreadyRunningError:
        pass

    async def _apply(update_input: ScheduleUpdateInput) -> ScheduleUpdate:
        current = update_input.description.schedule
        return ScheduleUpdate(
            schedule=dataclasses.replace(
                current,
                action=schedule.action,
                spec=schedule.spec,
                policy=schedule.policy,
            ),
        )

    await client.get_schedule_handle(schedule_id).update(_apply)
    logger.debug(
        "Temporal schedule reconciled with its definition: %s%s",
        schedule_id, f" ({detail})" if detail else "",
    )


async def remove_switched_off_schedule(client: Client, schedule_id: str, switch: str) -> None:
    """A schedule whose switch reads ``false`` is REMOVED, not merely left uncreated.

    Every env-gated registration below used to return early when its switch was off. That
    prevents CREATION and nothing else: on an install where the schedule already existed —
    every install that ever started with the switch on, and all four switches default on —
    ``false`` changed nothing and the sweep kept firing. Each switch was documented as the way
    to stop its sweep and could not stop one (ADR-145).

    Switching back on recreates the schedule from its definition, so nothing an operator owns
    is lost except a pause on a schedule they have just asked to be gone. NOT_FOUND is the
    steady state. Any other failure is logged and swallowed — boot must never hinge on it —
    and the log says the sweep may still be running, because the operator who flipped the
    switch believes it is not.
    """
    try:
        await client.get_schedule_handle(schedule_id).delete()
    except RPCError as err:
        if err.status == RPCStatusCode.NOT_FOUND:
            logger.info("Schedule %s is off (%s=false)", schedule_id, switch)
            return
        logger.warning(
            "Could not remove schedule %s although %s=false — it may still be firing: %s",
            schedule_id, switch, err,
        )
        return
    except Exception as exc:  # noqa: BLE001 — orchestrator boot must not hinge on this
        logger.warning(
            "Could not remove schedule %s although %s=false — it may still be firing: %s",
            schedule_id, switch, exc,
        )
        return
    logger.warning("Removed schedule %s: %s=false", schedule_id, switch)
