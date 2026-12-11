"""The start of state-service does not wait for the pass that wraps the older password hashes.

The pass costs a scrypt hash per account — minutes on an installation of thousands — so it runs
beside the server rather than ahead of it (OC-6.10). Its outcome, and its failure, reach the log.
"""

from __future__ import annotations

import asyncio
from typing import cast
from unittest.mock import create_autospec

import pytest
from state_service import main
from state_service.impediment_markup_repair import ImpedimentRepairOutcome
from state_service.password_rewrap import WrapPass
from state_service.repository import StateRepository


def _repo() -> StateRepository:
    repo = create_autospec(StateRepository, instance=True)
    repo.has_any_users.return_value = True
    repo.backfill_company_id.return_value = 0
    repo.repair_impediment_markup.return_value = ImpedimentRepairOutcome(repaired=())
    return cast("StateRepository", repo)


async def test_the_start_goes_on_while_the_pass_is_still_running(monkeypatch: pytest.MonkeyPatch) -> None:
    release = asyncio.Event()
    started = asyncio.Event()

    async def _held_pass(repo: StateRepository) -> WrapPass:
        started.set()
        await release.wait()
        return WrapPass(wrapped=3, not_as_read=1)

    monkeypatch.setattr(main, "wrap_older_password_hashes", _held_pass)

    await asyncio.wait_for(main._prepare_stored_data(_repo()), timeout=5)
    task = main._password_wrap_task
    assert task is not None
    await asyncio.wait_for(started.wait(), timeout=5)

    assert not task.done()
    release.set()
    await asyncio.wait_for(task, timeout=5)


async def test_the_pass_says_what_it_did(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    async def _done(repo: StateRepository) -> WrapPass:
        return WrapPass(wrapped=3, not_as_read=1)

    monkeypatch.setattr(main, "wrap_older_password_hashes", _done)

    with caplog.at_level("INFO", logger=main.__name__):
        await main._wrap_older_password_hashes(_repo())

    assert "wrapped in scrypt: 3" in caplog.text
    assert "changed since it was read: 1" in caplog.text


async def test_a_pass_that_fails_is_logged_and_the_service_goes_on(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    async def _fails(repo: StateRepository) -> WrapPass:
        raise ConnectionError("postgres went away")

    monkeypatch.setattr(main, "wrap_older_password_hashes", _fails)

    await main._wrap_older_password_hashes(_repo())

    assert "Wrapping the password hashes of the older scheme failed" in caplog.text
    assert "postgres went away" in caplog.text
