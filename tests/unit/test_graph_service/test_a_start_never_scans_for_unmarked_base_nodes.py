"""A start of graph-service never scans the store for unmarked base nodes (amends KR-63, 2026-12-03).

KR-63 ran `migrate_base_entity_label` behind the gRPC server on every start where `connect()` had not run
it: a full read of every unmarked `:Entity` — every overlay node, 8.7 million on the stand, ~55 s and
hundreds of MB of garbage a second in Neo4j's heap — to mark, on a steady store, nothing. The owner chose
(2026-12-03) to run it only when an operator asks: `python -m graph_service.mark_base`. A writer that forgets
the mark is held where it is written (`test_every_entity_writer_marks_the_base.py`), and `connect()` still
runs the pass before any server on a store where no node carries the mark yet
(`test_the_base_pass_holds_the_start_only_on_a_store_without_the_mark.py`).

Driven through `_serve_grpc`, the start itself, as in
`test_the_seeding_switch_does_not_stop_the_repair_of_stored_records.py`. Neo4j, the servicer, the gRPC
server and the rest of the background work are stand-ins.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock

import graph_service.main as main_mod
import pytest
from graph_service import mark_base

#: The rest of the start's background work, in the order it runs.
_REST = ("_complete_stored_records", "_repair_stored_records", "_seed_default_conventions")
_PASS = "base pass"


class _Start:
    """graph-service's start with stand-ins for everything outside the process, and what it did in order."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *, seeding: bool = True, marked: int = 0,
    ) -> None:
        self.did: list[str] = []
        self.marked = marked
        self.repository = MagicMock(name="repository")
        self.repository.migrate_base_entity_label = AsyncMock(side_effect=self._pass)
        self.rest = {step: AsyncMock(side_effect=self._recorded(step)) for step in _REST}
        monkeypatch.setattr(main_mod.settings, "seed_default_conventions_on_startup", seeding)
        monkeypatch.setattr(main_mod, "_connected_repository", AsyncMock(return_value=self.repository))
        monkeypatch.setattr(main_mod, "GraphServiceImpl", MagicMock())
        for build in ("_build_audit_emitter", "_build_apoc_export_trigger", "_build_diagram_validator"):
            monkeypatch.setattr(main_mod, build, MagicMock())
        monkeypatch.setattr(main_mod, "watch_knowledge_review_health", AsyncMock())
        monkeypatch.setattr(main_mod, "serve_grpc", AsyncMock(side_effect=self._recorded("serving")))
        for step, stand_in in self.rest.items():
            monkeypatch.setattr(main_mod, step, stand_in)
        # Set by the start; registered here so that they are put back after the test.
        for task in ("_backfill_task", "_review_health_task"):
            monkeypatch.setattr(main_mod, task, None, raising=False)

    def _recorded(self, what: str):  # noqa: ANN202 — a stand-in's side effect
        def _ran(*_args: object, **_kwargs: object) -> None:
            self.did.append(what)

        return _ran

    async def _pass(self) -> int:
        self.did.append(_PASS)
        return self.marked

    @property
    def base_pass(self) -> AsyncMock:
        return self.repository.migrate_base_entity_label

    async def run(self) -> None:
        """The start, then every task it left behind to its end, whatever each ended with."""
        await main_mod._serve_grpc()  # noqa: SLF001 — the start itself
        current = asyncio.current_task()
        await asyncio.gather(*(t for t in asyncio.all_tasks() if t is not current), return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("seeding", [False, True], ids=["seeding off", "seeding on"])
async def test_a_start_runs_no_pass_whatever_the_seeding_switch(
    monkeypatch: pytest.MonkeyPatch, seeding: bool,
) -> None:
    start = _Start(monkeypatch, seeding=seeding)

    await start.run()

    start.base_pass.assert_not_awaited()
    assert "serving" in start.did, "the control: the start served"
    for step, stand_in in start.rest.items():
        assert stand_in.await_count == 1, f"the control: {step} ran {stand_in.await_count} time(s)"


class _Repo:
    """What the operator command needs of a store: the pass's one statement, and its answer."""

    def __init__(self, marked: int | Exception) -> None:
        self._marked = marked

    async def query(self, cypher: str, **_params: object) -> list[dict[str, object]]:
        assert "SET n:BaseEntity" in cypher
        if isinstance(self._marked, Exception):
            raise self._marked
        return [{"marked": self._marked}]


@pytest.mark.asyncio
async def test_the_command_says_once_that_it_marked_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=mark_base.logger.name):
        assert await mark_base.mark_unmarked_base(_Repo(0)) == 0

    said = [r for r in caplog.records if r.name == mark_base.logger.name]
    assert [r.levelname for r in said] == ["INFO"], caplog.text


@pytest.mark.asyncio
async def test_the_command_warns_with_the_number_and_where_to_look(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=mark_base.logger.name):
        assert await mark_base.mark_unmarked_base(_Repo(3)) == 3

    warned = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warned) == 1, caplog.text
    assert "Marked 3 " in warned[0]
    assert "test_every_entity_writer_marks_the_base.py" in warned[0], "the writer gate is not named"


@pytest.mark.asyncio
async def test_a_failed_command_raises_with_its_cause() -> None:
    """An operator asked; a pass that could not run is an answer they must see, not a 0."""
    with pytest.raises(RuntimeError, match="neo4j went away"):
        await mark_base.mark_unmarked_base(_Repo(RuntimeError("neo4j went away")))
