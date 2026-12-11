"""graph-service's seeding switch stops its seeding, not the repair of what the store already holds (KR-61).

At start graph-service repairs, behind its gRPC server, stored records an earlier version wrote in a
form the current code does not read (`_repair_stored_records`): tag spelling, call markup in bodies,
the audience of a rule, an unaddressable rule identity, a binding half no scope reads, the removed
curator's records. The repairs stood inside the seeding's road, so
``seed_default_conventions_on_startup = False`` silently stopped them too, though none of them seeds
anything.

Driven through `_serve_grpc`, the start itself, as in
`test_the_seeding_switch_does_not_stop_the_completion_of_stored_records.py`: what is judged is what
the start hands to the background. Neo4j, the servicer, the gRPC server and every pass are stand-ins;
each pass answers what its domain function returns when it had nothing to change.

What this does not see: what each repair writes — that is each repair's own test — and which records
the hash pass, left under the switch, would have stamped.
"""

from __future__ import annotations

import logging
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import graph_service.main as main_mod
import pytest
from graph_service.domain import (
    call_markup_repair,
    conventions,
    curation_retirement,
    hash_backfill,
)
from graph_service.domain.knowledge import rows as knowledge_rows

#: The domain function behind each pass of `_repair_stored_records`.
_REPAIRS: tuple[tuple[ModuleType, str], ...] = (
    (knowledge_rows, "normalise_stored_tags"),
    (call_markup_repair, "repair_knowledge_call_markup"),
    (conventions, "backfill_convention_audience"),
    (conventions, "rekey_unaddressable_conventions"),
    (conventions, "reconcile_convention_bindings"),
    (curation_retirement, "retire_curation_records"),
)
_REPAIR_NAMES = [name for _, name in _REPAIRS]
_HASHES = "backfill_content_hashes"
_SEEDING = "seed_default_conventions"


def _nothing_to_change() -> dict[str, Any]:
    """What each pass answers on a store with nothing for it to change."""
    return {
        "normalise_stored_tags": 0,
        "repair_knowledge_call_markup": call_markup_repair.MarkupRepairOutcome(repaired=(), left=()),
        "backfill_convention_audience": 0,
        "rekey_unaddressable_conventions": [],
        "reconcile_convention_bindings": conventions.BindingReconciliationOutcome(
            reconciled=(), left_for_author=(), edges_dropped=0,
        ),
        "retire_curation_records": curation_retirement.CurationRetirement(),
        _HASHES: {"conventions": 0, "knowledge": 0, "seeded_proven": 0},
        _SEEDING: {"created": 0, "skipped": 0, "total": 0, "retired": []},
    }


class _Start:
    """graph-service's start with stand-ins for everything outside the process, and what it did in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, seeding: bool) -> None:
        self.did: list[str] = []
        self.repository = MagicMock(name="repository")
        answers = _nothing_to_change()
        self.repairs = {name: self._stand_in(monkeypatch, module, name, answers) for module, name in _REPAIRS}
        self.hashes = self._stand_in(monkeypatch, hash_backfill, _HASHES, answers)
        self.seeded = self._stand_in(monkeypatch, conventions, _SEEDING, answers)
        self.projects_asked_of_state_service = AsyncMock(side_effect=self._projects)
        monkeypatch.setattr(main_mod.settings, "seed_default_conventions_on_startup", seeding)
        monkeypatch.setattr(main_mod, "_connected_repository", AsyncMock(return_value=self.repository))
        monkeypatch.setattr(main_mod, "GraphServiceImpl", MagicMock())
        for build in ("_build_audit_emitter", "_build_apoc_export_trigger", "_build_diagram_validator"):
            monkeypatch.setattr(main_mod, build, MagicMock())
        monkeypatch.setattr(main_mod, "watch_knowledge_review_health", AsyncMock())
        monkeypatch.setattr(main_mod, "serve_grpc", AsyncMock(side_effect=self._serve))
        monkeypatch.setattr(main_mod, "_complete_stored_records", AsyncMock())
        monkeypatch.setattr(main_mod, "_list_all_project_ids", self.projects_asked_of_state_service)
        monkeypatch.setattr(main_mod, "_keep_default_conventions_seeded", AsyncMock())
        # Both are set by the start; registered here so that they are put back after the test.
        monkeypatch.setattr(main_mod, "_backfill_task", None)
        monkeypatch.setattr(main_mod, "_review_health_task", None)

    def _stand_in(
        self, monkeypatch: pytest.MonkeyPatch, module: ModuleType, name: str, answers: dict[str, Any],
    ) -> AsyncMock:
        def _ran(*_args: object, **_kwargs: object) -> Any:  # noqa: ANN401 — each pass's own answer
            self.did.append(name)
            return answers[name]

        stand_in = AsyncMock(side_effect=_ran)
        monkeypatch.setattr(module, name, stand_in)
        return stand_in

    def _serve(self, *_args: object, **_kwargs: object) -> None:
        self.did.append("serving")

    def _projects(self) -> list[str]:
        self.did.append("asked state-service")
        return ["p1"]

    async def run(self) -> None:
        """The start, then its background work to its end."""
        await main_mod._serve_grpc()  # noqa: SLF001 — the start itself
        for task in (main_mod._backfill_task, main_mod._review_health_task):  # noqa: SLF001
            assert task is not None, "the start left no background task"
            await task


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", _REPAIR_NAMES)
async def test_with_seeding_switched_off_the_start_still_runs_the_repair(
    monkeypatch: pytest.MonkeyPatch, repair: str,
) -> None:
    start = _Start(monkeypatch, seeding=False)

    await start.run()

    start.repairs[repair].assert_awaited_once_with(start.repository)


@pytest.mark.asyncio
async def test_with_seeding_switched_off_the_start_seeds_nothing_and_asks_state_service_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hash pass stays with the seeding it prepares: one statement of it stamps both what any
    stored rule lacks and what only a shipped default carries."""
    start = _Start(monkeypatch, seeding=False)

    await start.run()

    start.projects_asked_of_state_service.assert_not_awaited()
    start.seeded.assert_not_awaited()
    start.hashes.assert_not_awaited()


@pytest.mark.asyncio
async def test_with_seeding_switched_on_every_repair_runs_once_and_before_the_seeding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once: a call left in the seeding's road would run the repair twice per start. And before the
    seeding: switched on, the seeding runs for as long as the service does, so nothing after it runs."""
    start = _Start(monkeypatch, seeding=True)

    await start.run()

    for name, repair in start.repairs.items():
        assert repair.await_count == 1, f"{name} ran {repair.await_count} time(s)"
        assert start.did.index(name) < start.did.index("asked state-service"), f"{name} ran after the seeding began"
    assert [call.args[1] for call in start.seeded.await_args_list] == ["p1"]


@pytest.mark.asyncio
async def test_the_hash_pass_runs_once_and_before_the_first_rule_is_seeded(monkeypatch: pytest.MonkeyPatch) -> None:
    """The seeding decides what it may refresh by the hashes that pass stamps: seeded first, a default
    nobody edited reads as not the product's and keeps its old text."""
    start = _Start(monkeypatch, seeding=True)

    await start.run()

    start.hashes.assert_awaited_once_with(start.repository)
    assert start.did.index(_HASHES) < start.did.index(_SEEDING)


@pytest.mark.asyncio
async def test_the_grpc_server_is_started_before_the_repairs_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repair reads every stored record of a kind; awaited by the start itself, it would hold every
    RPC back until it ends."""
    start = _Start(monkeypatch, seeding=False)

    await start.run()

    assert start.did[0] == "serving"
    assert set(start.did[1:]) == set(_REPAIR_NAMES)


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", _REPAIR_NAMES)
async def test_a_repair_that_fails_stops_neither_the_other_repairs_nor_the_seeding(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failing: str,
) -> None:
    start = _Start(monkeypatch, seeding=True)
    start.repairs[failing].side_effect = RuntimeError("neo4j went away")

    with caplog.at_level(logging.WARNING, logger=main_mod.logger.name):
        await start.run()

    for name, repair in start.repairs.items():
        assert repair.await_count == 1, f"{name} ran {repair.await_count} time(s)"
    assert [call.args[1] for call in start.seeded.await_args_list] == ["p1"]
    assert any(
        r.levelname == "WARNING" and r.exc_info is not None and "neo4j went away" in str(r.exc_info[1])
        for r in caplog.records
    ), "the failed repair's cause is not in the log"
