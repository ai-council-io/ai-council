"""A bulk write reaches Neo4j as short statements of ONE transaction (ADR-190).

The driver packs each statement's parameters in pure Python on graph-service's event loop — 86 ms
for 2 000 rows — so one statement per batch held every other caller for that long. Cutting the
batch keeps each pack short; keeping it in one transaction keeps the write atomic, as it was.

The cut has one constraint that is easy to lose: both write queries count `DISTINCT` nodes and
edges, and that count is what reveals two rows carrying one address (the second SET overwrites
the first). The count sees a collision only inside one statement, so rows that share an address
must never land in two.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from graph_service.repository import WRITE_STATEMENT_ROWS, Neo4jRepository, statement_slices


def _rows(fqns: list[str]) -> list[dict[str, Any]]:
    return [{"fqn": fqn, "properties": {"i": str(i)}} for i, fqn in enumerate(fqns)]


def _key(row: dict[str, Any]) -> object:
    return row["fqn"]


def test_rows_are_cut_at_the_statement_size_in_their_order() -> None:
    rows = _rows([f"n{i}" for i in range(1_200)])

    slices = statement_slices(rows, key=_key, size=500)

    assert [len(s) for s in slices] == [500, 500, 200]
    assert [row for s in slices for row in s] == rows


def test_rows_sharing_an_address_stay_in_one_statement_and_keep_their_order() -> None:
    fqns = [f"n{i}" for i in range(499)] + ["dup", "x", "dup"]
    rows = _rows(fqns)

    slices = statement_slices(rows, key=_key, size=500)

    holding = [s for s in slices if any(r["fqn"] == "dup" for r in s)]
    assert len(holding) == 1, "a collision split across statements is counted twice and hidden"
    dups = [r for r in holding[0] if r["fqn"] == "dup"]
    assert [r["properties"]["i"] for r in dups] == ["499", "501"], "the later row must still win"
    assert all(len(s) <= 500 for s in slices)


def test_a_group_larger_than_a_statement_is_a_statement_of_its_own() -> None:
    rows = _rows(["a"] * 7 + ["b", "c"])

    slices = statement_slices(rows, key=_key, size=3)

    assert [[r["fqn"] for r in s] for s in slices] == [["a"] * 7, ["b", "c"]]


def _repository_with(counts: list[int]) -> tuple[Neo4jRepository, AsyncMock, AsyncMock]:
    tx = AsyncMock()
    results = []
    for count in counts:
        result = AsyncMock()
        result.data = AsyncMock(return_value=[{"upserted": count, "created": count}])
        results.append(result)
    tx.run = AsyncMock(side_effect=results)

    session = AsyncMock()
    session.run = AsyncMock()  # the label's index DDL
    session.begin_transaction = AsyncMock(return_value=tx)
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=None)
    driver = MagicMock()
    driver.session = MagicMock(return_value=ctx)
    return Neo4jRepository(driver=driver), session, tx


@pytest.mark.asyncio
async def test_a_node_batch_is_one_transaction_of_statements_and_counts_every_one() -> None:
    rows = _rows([f"n{i}" for i in range(2 * WRITE_STATEMENT_ROWS + 1)])
    repo, session, tx = _repository_with([WRITE_STATEMENT_ROWS, WRITE_STATEMENT_ROWS - 3, 1])

    with patch("graph_service.repository.settings") as settings:
        settings.neo4j_database = "neo4j"
        written = await repo.batch_upsert("Function", rows)

    assert written == 2 * WRITE_STATEMENT_ROWS - 2, "the counts of every statement are summed"
    session.begin_transaction.assert_awaited_once()
    assert tx.run.await_count == 3
    assert [len(call.args[1]["nodes"]) for call in tx.run.await_args_list] == [
        WRITE_STATEMENT_ROWS, WRITE_STATEMENT_ROWS, 1,
    ]
    tx.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_edge_batch_is_cut_the_same_way() -> None:
    edges = [
        {"source_fqn": f"a{i}", "target_fqn": f"b{i}", "properties": {}}
        for i in range(WRITE_STATEMENT_ROWS + 1)
    ]
    repo, session, tx = _repository_with([WRITE_STATEMENT_ROWS, 1])

    with patch("graph_service.repository.settings") as settings:
        settings.neo4j_database = "neo4j"
        written = await repo.batch_create_edges("CALLS", edges)

    assert written == WRITE_STATEMENT_ROWS + 1
    session.begin_transaction.assert_awaited_once()
    assert tx.run.await_count == 2
    tx.commit.assert_awaited_once()
