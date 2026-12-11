"""graph-service's seeding switch stops its seeding, not the completion of stored records (KR-46, KR-51's tail).

At start graph-service completes, behind its gRPC server, what stored records lack since a later
change (`_complete_stored_records`), and seeds the default conventions. The completion stood inside
the seeding's road, so ``seed_default_conventions_on_startup = False`` — "must not touch
state-service from graph-service" — silently stopped it too, though it asks state-service nothing.

Driven through `_serve_grpc`, the start itself: what is judged is what the start hands to the
background, not a helper the start might no longer call. Neo4j, the servicer and the gRPC server are
stand-ins.

What this does not see: what each completion pass writes — that is each pass's own test.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import graph_service.main as main_mod
import pytest
from graph_service.domain import (
    claim_application,
    conventions,
    entry_length,
    entry_requirements,
    supersession_wording,
)

#: The domain function behind each pass of `_complete_stored_records`.
_PASSES = (
    (supersession_wording, "complete_supersession_wording"),
    (claim_application, "complete_unstated_answers"),
    (entry_length, "complete_content_chars"),
    (entry_requirements, "complete_requirements_named"),
)


class _Start:
    """graph-service's start with stand-ins for everything outside the process, and what it did in order."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, seeding: bool) -> None:
        self.did: list[str] = []
        self.repository = MagicMock(name="repository")
        self.projects_asked_of_state_service = AsyncMock(side_effect=self._projects)
        self.seeded = AsyncMock(return_value={"created": 0, "skipped": 0, "total": 0, "retired": []})
        monkeypatch.setattr(main_mod.settings, "seed_default_conventions_on_startup", seeding)
        monkeypatch.setattr(main_mod, "_connected_repository", AsyncMock(return_value=self.repository))
        monkeypatch.setattr(main_mod, "GraphServiceImpl", MagicMock())
        for build in ("_build_audit_emitter", "_build_apoc_export_trigger", "_build_diagram_validator"):
            monkeypatch.setattr(main_mod, build, MagicMock())
        monkeypatch.setattr(main_mod, "watch_knowledge_review_health", AsyncMock())
        monkeypatch.setattr(main_mod, "serve_grpc", AsyncMock(side_effect=self._serve))
        monkeypatch.setattr(main_mod, "_list_all_project_ids", self.projects_asked_of_state_service)
        monkeypatch.setattr(conventions, "seed_default_conventions", self.seeded)
        monkeypatch.setattr(main_mod, "_keep_default_conventions_seeded", AsyncMock())
        # Both are set by the start; registered here so that they are put back after the test.
        monkeypatch.setattr(main_mod, "_backfill_task", None)
        monkeypatch.setattr(main_mod, "_review_health_task", None)

    async def _serve(self, *_args: object, **_kwargs: object) -> None:
        self.did.append("serving")

    async def _projects(self) -> list[str]:
        self.did.append("asked state-service")
        return ["p1"]

    async def run(self) -> None:
        """The start, then its background work to its end."""
        await main_mod._serve_grpc()  # noqa: SLF001 — the start itself
        for task in (main_mod._backfill_task, main_mod._review_health_task):  # noqa: SLF001
            assert task is not None, "the start left no background task"
            await task


def _counted_completion(monkeypatch: pytest.MonkeyPatch, start: _Start) -> AsyncMock:
    async def _complete(_repo: object) -> None:
        start.did.append("completed")

    completion = AsyncMock(side_effect=_complete)
    monkeypatch.setattr(main_mod, "_complete_stored_records", completion)
    return completion


@pytest.mark.asyncio
async def test_with_seeding_switched_off_the_start_completes_stored_records_and_asks_state_service_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = _Start(monkeypatch, seeding=False)
    completion = _counted_completion(monkeypatch, start)

    await start.run()

    completion.assert_awaited_once_with(start.repository)
    start.projects_asked_of_state_service.assert_not_awaited()
    start.seeded.assert_not_awaited()


@pytest.mark.asyncio
async def test_with_seeding_switched_on_the_start_completes_stored_records_once_and_then_seeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once: a second call left in the seeding's road would run every pass twice per start. And before
    the seeding: switched on, the seeding runs for as long as the service does, so nothing after it runs."""
    start = _Start(monkeypatch, seeding=True)
    completion = _counted_completion(monkeypatch, start)

    await start.run()

    completion.assert_awaited_once_with(start.repository)
    assert [call.args[1] for call in start.seeded.await_args_list] == ["p1"]
    assert start.did.index("completed") < start.did.index("asked state-service")


@pytest.mark.asyncio
async def test_the_grpc_server_is_started_before_the_completion_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The completion reads every stored record of a kind; awaited by the start itself, it would hold
    every RPC back until it ends."""
    start = _Start(monkeypatch, seeding=False)
    _counted_completion(monkeypatch, start)

    await start.run()

    assert start.did == ["serving", "completed"]


@pytest.mark.asyncio
async def test_a_pass_that_fails_stops_neither_the_other_passes_nor_the_seeding(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    start = _Start(monkeypatch, seeding=True)
    passes = {name: AsyncMock() for _, name in _PASSES}
    passes["complete_unstated_answers"].side_effect = RuntimeError("neo4j went away")
    for module, name in _PASSES:
        monkeypatch.setattr(module, name, passes[name])

    with caplog.at_level(logging.WARNING, logger=main_mod.logger.name):
        await start.run()

    for name, completion in passes.items():
        assert completion.await_count == 1, f"{name} ran {completion.await_count} time(s)"
    assert [call.args[1] for call in start.seeded.await_args_list] == ["p1"]
    assert any(
        r.levelname == "WARNING" and r.exc_info is not None and "neo4j went away" in str(r.exc_info[1])
        for r in caplog.records
    ), "the failed pass's cause is not in the log"
