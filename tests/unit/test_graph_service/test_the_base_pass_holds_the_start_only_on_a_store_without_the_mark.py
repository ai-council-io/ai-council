"""The BaseEntity pass holds graph-service's start only on a store where no node carries the mark (KR-63).

`Neo4jRepository._ensure_indexes` runs before the gRPC server starts. It used to run
`migrate_base_entity_label` on every start: on the stand that pass read `project_id` of 5.96 million
overlay nodes, marked none, and kept every RPC waiting for ~47 s. Now the start asks the label counter
first (`repository._BASE_MARKS_HELD`):

- the counter says 0 — nobody has ever set the mark on this store (an upgrade from a version before it,
  or an empty store): the pass runs here, before any server, so the readers of the mark never answer
  over a store with no marked base node;
- the counter says more than 0 — the pass is not issued here, nor anywhere in the start (an operator runs it);
- the counter could not be read — the pass runs here, as before, and a WARNING names the cause.

What is judged is what the start SENDS — the pass's own statement among the statements. The store below
answers the counter the way Neo4j does: one row, the count. What a real Neo4j answers, and the plan of
the counter, are pinned in
`tests/integration/test_the_base_pass_holds_the_start_only_on_a_store_without_the_mark_neo4j.py`.
"""

from __future__ import annotations

import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service import repository
from graph_service.repository import Neo4jRepository

#: The pass's own write: the one statement that sets the mark on a node.
_SETS_THE_MARK = "SET n:BaseEntity"


class _Store:
    """Every index of the start's list there and ONLINE, and a label counter that answers ``held``."""

    def __init__(self, *, held: int | None, marks_on_the_pass: int = 0) -> None:
        self.held = held
        self.marks_on_the_pass = marks_on_the_pass
        self.sent: list[str] = []

    async def run(self, cypher: object, *_args: Any, **_kwargs: Any) -> Any:  # noqa: ANN401 — the driver's own result
        text = str(cypher)
        self.sent.append(text)
        result = AsyncMock()
        result.single = AsyncMock(return_value={"migrated": 0})
        result.data = AsyncMock(return_value=[])
        if "SHOW INDEXES" in text:
            names = [repository._index_name(s) for s in repository._BOOTSTRAP_INDEXES]  # noqa: SLF001 — the list's own names
            result.data = AsyncMock(return_value=[{"name": name, "state": "ONLINE"} for name in names if name])
        elif text == repository._BASE_MARKS_HELD:  # noqa: SLF001 — the start's own question
            if self.held is None:
                raise RuntimeError("the counter is not readable")
            result.single = AsyncMock(return_value={"held": self.held})
        elif _SETS_THE_MARK in text:
            result.data = AsyncMock(return_value=[{"marked": self.marks_on_the_pass}])
        return result

    def passes_sent(self) -> int:
        return sum(_SETS_THE_MARK in statement for statement in self.sent)


def _repo(store: _Store) -> Neo4jRepository:
    """A repository of its own over ``store`` — one process start."""
    session = AsyncMock()
    session.run = AsyncMock(side_effect=store.run)
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=None)
    driver = MagicMock()
    driver.session = MagicMock(return_value=ctx)
    return Neo4jRepository(driver=driver)


async def _started(store: _Store) -> Neo4jRepository:
    repo = _repo(store)
    await repo._ensure_indexes()  # noqa: SLF001 — the unit under test
    return repo


@pytest.mark.asyncio
async def test_on_a_store_where_nothing_carries_the_mark_the_pass_runs_before_any_server() -> None:
    store = _Store(held=0)

    await _started(store)

    assert store.passes_sent() == 1


@pytest.mark.asyncio
async def test_on_a_store_that_carries_the_mark_the_start_issues_no_pass() -> None:
    store = _Store(held=5)

    await _started(store)

    assert repository._BASE_MARKS_HELD in store.sent, "the control: the start asked the counter"  # noqa: SLF001
    assert store.passes_sent() == 0


@pytest.mark.asyncio
async def test_a_counter_that_cannot_be_read_runs_the_pass_before_any_server_and_says_why(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _Store(held=None)

    with caplog.at_level(logging.WARNING, logger=repository.logger.name):
        await _started(store)

    assert store.passes_sent() == 1
    assert any(
        r.levelname == "WARNING" and r.exc_info is not None and "the counter is not readable" in str(r.exc_info[1])
        for r in caplog.records
    ), "the counter's failure is not in the log with its cause"


@pytest.mark.asyncio
async def test_the_question_comes_after_the_entity_migration_it_may_follow() -> None:
    """A node the `:Entity` migration has just labelled may be a base node the pass must then mark."""
    store = _Store(held=0)

    await _started(store)

    entity_migration = next(i for i, s in enumerate(store.sent) if "WHERE NOT n:Entity SET n:Entity" in s)
    assert entity_migration < store.sent.index(repository._BASE_MARKS_HELD)  # noqa: SLF001


@pytest.mark.asyncio
async def test_what_the_pass_before_any_server_marked_is_said_in_the_log(caplog: pytest.LogCaptureFixture) -> None:
    store = _Store(held=0, marks_on_the_pass=7)

    with caplog.at_level(logging.INFO, logger=repository.logger.name):
        await _started(store)

    assert any(r.levelname == "INFO" and "Marked 7 " in r.getMessage() for r in caplog.records), caplog.text

