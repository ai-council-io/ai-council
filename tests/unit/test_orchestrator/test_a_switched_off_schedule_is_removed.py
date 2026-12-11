"""A schedule whose switch reads ``false`` is REMOVED, not merely left uncreated (ADR-145).

Every env-gated ``ensure_*_schedule`` in ``main.py`` used to return early when its switch was
off. That prevents CREATION and nothing else: on an install where the schedule already existed —
every install that ever ran with the switch on, which for these four is every install, since all
four default on — ``false`` changed nothing and the sweep kept firing. Each advertised itself as
the way to stop its sweep ("Kill-switch", "Set … =false to stop it") and could not stop one. The
tests that pinned the switch asserted ``created == []`` against a client that had no schedule,
which is the one input on which a switch that cannot kill and one that can look the same.

Nothing is listed here. The population is read off ``main.py`` — a registration whose body tests
``settings.<switch>`` — and the expected schedule id is not written down either: switched ON, a
registration creates some id; switched OFF, it must remove exactly that id.
"""

from __future__ import annotations

import ast
import inspect
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from orchestrator_service import main as orchestrator_main
from orchestrator_service.config import settings
from orchestrator_service.schedule_registration import remove_switched_off_schedule
from temporalio.service import RPCError, RPCStatusCode


def _gated_registrations() -> list[tuple[str, str]]:
    """(registration, switch) for every ``ensure_*_schedule`` that tests ``not settings.<switch>``."""
    tree = ast.parse(inspect.getsource(orchestrator_main))
    found: list[tuple[str, str]] = []
    for node in tree.body:
        if not (
            isinstance(node, ast.AsyncFunctionDef)
            and node.name.startswith("ensure_")
            and node.name.endswith("_schedule")
        ):
            continue
        for sub in ast.walk(node):
            test = sub.test if isinstance(sub, ast.If) else None
            if (
                isinstance(test, ast.UnaryOp)
                and isinstance(test.op, ast.Not)
                and isinstance(test.operand, ast.Attribute)
                and isinstance(test.operand.value, ast.Name)
                and test.operand.value.id == "settings"
            ):
                found.append((node.name, test.operand.attr))
    return sorted(found)


class _Temporal:
    """A client whose schedules EXIST — the state every install is in after its first start."""

    def __init__(self, *, delete_error: Exception | None = None) -> None:
        self.created: list[str] = []
        self.deleted: list[str] = []
        self._delete_error = delete_error

    async def create_schedule(self, schedule_id: str, schedule: object) -> None:
        self.created.append(schedule_id)

    def get_schedule_handle(self, schedule_id: str) -> MagicMock:
        handle = MagicMock()

        async def _delete() -> None:
            if self._delete_error is not None:
                raise self._delete_error
            self.deleted.append(schedule_id)

        handle.delete = AsyncMock(side_effect=_delete)
        return handle


def test_the_roster_is_read_and_is_not_empty() -> None:
    """A parametrised gate over an empty roster is a green test that checks nothing."""
    names = [name for name, _ in _gated_registrations()]
    assert "ensure_task_lifecycle_reconciliation_schedule" in names, names
    assert len(names) >= 4, names


@pytest.mark.asyncio
@pytest.mark.parametrize(("registration", "switch"), _gated_registrations())
async def test_switching_off_removes_what_switching_on_creates(
    registration: str, switch: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensure = getattr(orchestrator_main, registration)

    monkeypatch.setattr(settings, switch, True)
    on = _Temporal()
    await ensure(on)
    assert len(on.created) == 1, f"{registration} switched on created {on.created}"

    monkeypatch.setattr(settings, switch, False)
    off = _Temporal()
    await ensure(off)
    assert off.created == [], f"{registration} created a schedule with {switch}=false"
    assert off.deleted == on.created, (
        f"{registration} with {switch}=false left {on.created[0]!r} in place — the switch "
        "only stops a NEW install from getting the schedule, never an existing one"
    )


@pytest.mark.asyncio
async def test_an_absent_schedule_is_the_steady_state(caplog: pytest.LogCaptureFixture) -> None:
    """After the first start with the switch off there is nothing to remove, every time."""
    temporal = _Temporal(
        delete_error=RPCError("schedule not found", RPCStatusCode.NOT_FOUND, b""),
    )
    with caplog.at_level(logging.INFO, logger=orchestrator_main.__name__):
        await remove_switched_off_schedule(temporal, "some-sweep", "AI_COUNCIL_SOME_SWEEP_ENABLED")  # type: ignore[arg-type]
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.asyncio
async def test_a_removal_that_failed_says_the_sweep_may_still_run(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Boot must not hinge on it, and the operator who flipped the switch must learn it did not take."""
    temporal = _Temporal(delete_error=RuntimeError("temporal hiccup"))
    with caplog.at_level(logging.INFO, logger=orchestrator_main.__name__):
        await remove_switched_off_schedule(temporal, "some-sweep", "AI_COUNCIL_SOME_SWEEP_ENABLED")  # type: ignore[arg-type]
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(
        "some-sweep" in m and "AI_COUNCIL_SOME_SWEEP_ENABLED" in m and "still" in m for m in warnings
    ), warnings
