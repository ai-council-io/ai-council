"""Tests for the code-side Temporal schedule bootstrap in ``main.py``.

Covers the push-poll schedule (``ensure_project_main_poll_schedule`` — the
sweep is always-on since the temporal-init CLI stanza was removed), the
one-shot legacy-schedule cleanup (``delete_legacy_schedules`` — removes the
CLI-created ``task-mr-poll-sweep`` / ``project-main-poll-sweep`` ids that
would otherwise keep firing alongside their code-side replacements), and the
reconciliation contract every registration now shares.

That last one is the load-bearing part. Registration used to be
``create_schedule`` with ``ScheduleAlreadyRunningError`` swallowed, which meant a
changed cron, interval or workflow argument reached a clean install and nowhere
else — and said "Created Temporal schedule" or "already exists" either way. The
roster below is read off ``main.py`` rather than listed here, so a schedule added
later inherits the guarantee without anyone remembering this file.
"""

from __future__ import annotations

import inspect
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from orchestrator_service import main as orchestrator_main
from orchestrator_service.config import settings
from orchestrator_service.main import (
    LEGACY_SCHEDULE_IDS,
    PROJECT_MAIN_POLL_SCHEDULE_ID,
    delete_legacy_schedules,
    ensure_project_main_poll_schedule,
)
from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleSpec,
    ScheduleState,
    ScheduleUpdateInput,
)
from temporalio.service import RPCError, RPCStatusCode


def _not_found() -> RPCError:
    return RPCError("schedule not found", RPCStatusCode.NOT_FOUND, b"")


def _ensure_functions() -> list[str]:
    """Every schedule registration in ``main.py``, read off the module.

    Identified by shape, not by a list: a coroutine named ``ensure_*_schedule`` whose
    only parameter is the client. That last clause is what excludes the shared
    :func:`ensure_schedule` helper, which takes the schedule as an argument and is the
    thing being reconciled TO rather than one of the registrations.
    """
    return sorted(
        name
        for name, member in vars(orchestrator_main).items()
        if name.startswith("ensure_")
        and name.endswith("_schedule")
        and inspect.iscoroutinefunction(member)
        and list(inspect.signature(member).parameters) == ["client"]
    )


def _client_with_existing_schedule(
    *, paused: bool = False,
) -> tuple[MagicMock, MagicMock]:
    """A Temporal client whose schedule is already there, as every install's is.

    The stored schedule is deliberately WRONG — a yearly cron on some other workflow —
    so a reconciliation that quietly kept it would be visible.
    """
    description = MagicMock()
    description.schedule = Schedule(
        action=ScheduleActionStartWorkflow(
            "SomeOtherWorkflow", id="stale", task_queue="stale-queue",
        ),
        spec=ScheduleSpec(cron_expressions=["0 0 1 1 *"]),
        state=ScheduleState(paused=paused, note="operator paused this"),
    )

    handle = MagicMock()
    handle.update = AsyncMock()
    handle.description = description
    client = MagicMock()
    client.create_schedule = AsyncMock(side_effect=ScheduleAlreadyRunningError())
    client.get_schedule_handle = MagicMock(return_value=handle)
    return client, handle


async def _applied_schedule(handle: MagicMock) -> Schedule:
    """Run the updater the code handed to Temporal and return what it produced."""
    updater = handle.update.await_args[0][0]
    result = updater(ScheduleUpdateInput(description=handle.description))
    if inspect.isawaitable(result):
        result = await result
    return result.schedule


@pytest.mark.asyncio
class TestEnsureProjectMainPollSchedule:
    async def test_creates_interval_schedule(self) -> None:
        client = MagicMock()
        client.create_schedule = AsyncMock()

        await ensure_project_main_poll_schedule(client)

        client.create_schedule.assert_awaited_once()
        schedule_id, schedule = client.create_schedule.call_args[0]
        assert schedule_id == PROJECT_MAIN_POLL_SCHEDULE_ID
        assert schedule.spec.intervals[0].every == timedelta(
            seconds=settings.project_main_poll_interval_seconds,
        )
        assert schedule.action.task_queue == settings.task_queue

    async def test_an_existing_schedule_is_brought_up_to_the_definition(self) -> None:
        """The contract changed, and the old one was a silent no-op.

        `create_schedule` + swallow `ScheduleAlreadyRunningError` meant a changed
        cron, interval or workflow ARGUMENT never reached any install that already had
        the schedule — i.e. all of them after the first run. The startup log said
        "already exists" and everyone read that as "up to date".
        """
        client, handle = _client_with_existing_schedule()

        await ensure_project_main_poll_schedule(client)

        handle.update.assert_awaited_once()
        applied = await _applied_schedule(handle)
        assert applied.spec.intervals[0].every == timedelta(
            seconds=settings.project_main_poll_interval_seconds,
        )

    async def test_an_operators_paused_state_survives(self) -> None:
        """The half that is genuinely theirs. Reconciling the definition must not
        un-pause a schedule someone stopped on purpose."""
        client, handle = _client_with_existing_schedule(paused=True)

        await ensure_project_main_poll_schedule(client)

        assert (await _applied_schedule(handle)).state.paused is True


@pytest.mark.asyncio
class TestEveryScheduleReconciles:
    """Derived from `main.py`, not from a list here.

    A schedule registered next year gets this guarantee without anyone remembering
    that this file exists — which is the only reason the guarantee holds at all, since
    the defect it guards against produces a green log line.
    """

    async def test_the_roster_is_not_empty(self) -> None:
        """A parametrised gate over an empty roster is a green test that checks nothing."""
        assert len(_ensure_functions()) >= 10, (
            f"introspection found almost no schedule registrations: {_ensure_functions()}"
        )

    @pytest.mark.parametrize("name", sorted(_ensure_functions()))
    async def test_it_updates_an_existing_schedule(self, name: str) -> None:
        """Either it reconciled, or it never tried to register in the first place.

        The second half is not a loophole for the defect: a registration that swallowed
        the error would have CALLED `create_schedule` and then done nothing. The
        env-gated sweeps return before touching the client at all, and that is a
        different fact about a different decision.
        """
        client, handle = _client_with_existing_schedule()

        await getattr(orchestrator_main, name)(client)

        if client.create_schedule.await_count == 0:
            pytest.skip(f"{name} is gated off in this configuration")
        assert handle.update.await_count == 1, (
            f"{name} swallowed ScheduleAlreadyRunningError without reconciling — its "
            "definition can never reach an install that already has the schedule"
        )

    async def test_most_of_the_roster_is_actually_exercised(self) -> None:
        """The skip above must stay an exception, not become the rule.

        Without this, gating every schedule off by default would turn the whole gate
        green while covering nothing.
        """
        reached = 0
        for name in _ensure_functions():
            client, _ = _client_with_existing_schedule()
            await getattr(orchestrator_main, name)(client)
            reached += client.create_schedule.await_count > 0
        assert reached >= 10, (
            f"only {reached} of {len(_ensure_functions())} registrations reached the "
            "client, so the parametrised gate above is mostly skips"
        )


@pytest.mark.asyncio
class TestDeleteLegacySchedules:
    async def test_deletes_every_legacy_id(self) -> None:
        handles: dict[str, MagicMock] = {}

        def _get_handle(schedule_id: str) -> MagicMock:
            handle = MagicMock()
            handle.delete = AsyncMock()
            handles[schedule_id] = handle
            return handle

        client = MagicMock()
        client.get_schedule_handle = MagicMock(side_effect=_get_handle)

        await delete_legacy_schedules(client)

        assert set(handles) == set(LEGACY_SCHEDULE_IDS)
        for handle in handles.values():
            handle.delete.assert_awaited_once()

    async def test_not_found_is_ignored(self) -> None:
        handle = MagicMock()
        handle.delete = AsyncMock(side_effect=_not_found())
        client = MagicMock()
        client.get_schedule_handle = MagicMock(return_value=handle)

        # The usual case after the first cleanup — silently a no-op.
        await delete_legacy_schedules(client)

    async def test_other_errors_do_not_break_startup(self) -> None:
        handle = MagicMock()
        handle.delete = AsyncMock(side_effect=RuntimeError("temporal hiccup"))
        client = MagicMock()
        client.get_schedule_handle = MagicMock(return_value=handle)

        # Cleanup is best-effort: a failure must never abort orchestrator boot.
        await delete_legacy_schedules(client)
        assert handle.delete.await_count == len(LEGACY_SCHEDULE_IDS)
