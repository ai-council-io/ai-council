"""A start issues only the index statements whose index the store does not hold (KR-61).

`Neo4jRepository._ensure_indexes` reads the schema once (`SHOW INDEXES`) and issues the statements of
its list whose index name is not in the answer; `_ensure_label_index` issues nothing for a label whose
fqn index that answer already held. What is judged here is the COUNT of statements sent to the store:

- every index there → no `CREATE`, and the schema read once (the report is built from that answer);
- an empty store → every statement of the list, each once;
- k indexes missing → exactly those k, and the schema read again for the report;
- the store refuses the schema read → every statement, and a WARNING saying so;
- a statement no name can be read from → issued, whatever the store holds;
- an index that is there and not ONLINE → not issued again, named in the WARNING.

The store below keeps what `CREATE … INDEX` makes and answers `SHOW INDEXES` with it, so the names it
holds are the ones the product's own statements create — none is typed here. What a real Neo4j answers
is pinned in `tests/integration/test_a_second_start_issues_no_schema_statement_neo4j.py`.
"""

from __future__ import annotations

import logging
import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service import repository
from graph_service.repository import Neo4jRepository

#: Any statement that creates an index, read by this file's own rule — not by the product's.
_CREATES = re.compile(r"^CREATE\s+(?:(?:\w+\s+)*?INDEX|CONSTRAINT)\s+(\w+)")
_SUMMARY = re.compile(r"Neo4j indexes ensured \((\d+)/(\d+)\); index statements issued: (\d+)")


class _Store:
    """A schema: answers `SHOW INDEXES` with what it holds and keeps what `CREATE … INDEX` makes."""

    def __init__(self, *, refuses_schema_reads: bool = False) -> None:
        self.indexes: dict[str, str] = {}
        self.refuses_schema_reads = refuses_schema_reads
        self.created: list[str] = []
        self.schema_reads = 0

    async def run(self, cypher: object, *_args: Any, **_kwargs: Any) -> Any:
        text = str(cypher)
        result = AsyncMock()
        # `held`: the label counter of a store where no node carries `:BaseEntity` yet (KR-63).
        result.single = AsyncMock(return_value={"migrated": 0, "held": 0, "n": {"fqn": "p::probe/1"}})
        result.data = AsyncMock(return_value=[])
        if "SHOW INDEXES" in text:
            self.schema_reads += 1
            if self.refuses_schema_reads:
                raise RuntimeError("the schema is not readable")
            result.data = AsyncMock(
                return_value=[{"name": name, "state": state} for name, state in self.indexes.items()],
            )
        elif (made := _CREATES.match(text)) is not None:
            self.created.append(text)
            self.indexes.setdefault(made.group(1), "ONLINE")
        return result

    def created_names(self) -> list[str]:
        return [made.group(1) for made in map(_CREATES.match, self.created) if made is not None]

    def forget_the_count(self) -> None:
        self.created.clear()
        self.schema_reads = 0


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


async def _a_store_after_its_first_start() -> _Store:
    """A store holding every index the start creates, with the count of that first start forgotten."""
    store = _Store()
    await _started(store)
    assert len(store.created) > 30, "the control: the first start created the list at all"
    store.forget_the_count()
    return store


def _summary(caplog: pytest.LogCaptureFixture) -> tuple[int, int, int]:
    found = _SUMMARY.search(caplog.text)
    assert found is not None, caplog.text
    ensured, listed, issued = (int(part) for part in found.groups())
    return ensured, listed, issued


class TestAStartIssuesOnlyWhatIsMissing:
    @pytest.mark.asyncio
    async def test_with_every_index_there_no_statement_is_issued_and_the_schema_is_read_once(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        store = await _a_store_after_its_first_start()

        with caplog.at_level(logging.INFO, logger="graph_service.repository"):
            await _started(store)

        assert store.created == []
        assert store.schema_reads == 1
        ensured, listed, issued = _summary(caplog)
        assert (ensured, issued) == (listed, 0)
        assert "NOT online" not in caplog.text

    @pytest.mark.asyncio
    async def test_an_empty_store_gets_every_statement_of_the_list_once(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        store = _Store()

        with caplog.at_level(logging.INFO, logger="graph_service.repository"):
            await _started(store)

        names = store.created_names()
        assert len(names) == len(set(names)) == len(store.created)
        ensured, listed, issued = _summary(caplog)
        assert (ensured, listed, issued) == (len(names), len(names), len(names))

    @pytest.mark.asyncio
    async def test_only_the_missing_indexes_are_issued_and_the_schema_is_read_again(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        store = await _a_store_after_its_first_start()
        every = list(store.indexes)
        # The first, the last and a TEXT one: a rule that only ever looks at one end, or reads the
        # name of a plain `CREATE INDEX` alone, issues a different set.
        missing = {every[0], every[-1], "idx_fqn_text_entity"}
        for name in missing:
            del store.indexes[name]

        with caplog.at_level(logging.INFO, logger="graph_service.repository"):
            await _started(store)

        assert sorted(store.created_names()) == sorted(missing)
        assert store.schema_reads == 2
        ensured, listed, issued = _summary(caplog)
        assert (ensured, issued) == (listed, len(missing))

    @pytest.mark.asyncio
    async def test_a_refused_schema_read_issues_every_statement_and_says_so(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        listed = len((await _a_store_after_its_first_start()).indexes)
        store = _Store(refuses_schema_reads=True)

        with caplog.at_level(logging.WARNING, logger="graph_service.repository"):
            await _started(store)

        assert len(store.created) == listed
        assert "every index statement is issued" in caplog.text

    @pytest.mark.asyncio
    async def test_a_statement_no_name_can_be_read_from_is_issued(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = await _a_store_after_its_first_start()
        unnamed = "CREATE RANGE INDEX idx_probe_unread IF NOT EXISTS FOR (n:Probe) ON (n.at)"
        store.indexes["idx_probe_unread"] = "ONLINE"
        monkeypatch.setattr(repository, "_BOOTSTRAP_INDEXES", (*repository._BOOTSTRAP_INDEXES, unnamed))  # noqa: SLF001 — the list under test

        await _started(store)

        assert store.created == [unnamed]

    @pytest.mark.asyncio
    async def test_an_index_that_is_there_and_not_online_is_named_and_not_issued_again(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        store = await _a_store_after_its_first_start()
        store.indexes["idx_fqn_text_entity"] = "POPULATING"

        with caplog.at_level(logging.WARNING, logger="graph_service.repository"):
            await _started(store)

        assert store.created == []
        assert "NOT online: idx_fqn_text_entity —" in caplog.text

    @pytest.mark.asyncio
    async def test_a_name_is_read_from_every_statement_of_the_list(self) -> None:
        """The start skips a statement by the name read from it; one it cannot read is issued on every
        start, which is the cost this list must not regain one statement at a time."""
        store = _Store()
        await _started(store)

        unread = [stmt for stmt in store.created if repository._INDEX_NAME_PATTERN.match(stmt) is None]  # noqa: SLF001 — the rule under test

        assert unread == []


class TestAWrittenLabelAsksTheStartsAnswer:
    @pytest.mark.asyncio
    async def test_a_label_whose_index_the_start_saw_issues_nothing_at_its_first_write(self) -> None:
        store = await _a_store_after_its_first_start()
        store.indexes["idx_fqn_measure"] = "ONLINE"
        repo = await _started(store)

        await repo.upsert_node("Measure", "p::probe/1", {})
        # The control, on the same repository: a label the start did not see still gets its statement.
        await repo.upsert_node("Finding", "p::probe/1", {})

        assert store.created_names() == ["idx_fqn_finding"]
        assert {"Measure", "Finding"} <= repo._indexed_labels  # noqa: SLF001 — what the sweep's judge reads

    @pytest.mark.asyncio
    async def test_a_label_the_start_did_not_see_gets_its_statement_once(self) -> None:
        store = await _a_store_after_its_first_start()
        repo = await _started(store)

        for _ in range(3):
            await repo.upsert_node("Measure", "p::probe/1", {})

        assert store.created_names() == ["idx_fqn_measure"]

    @pytest.mark.asyncio
    async def test_with_no_answer_from_the_start_a_label_gets_its_statement(self) -> None:
        store = _Store(refuses_schema_reads=True)
        repo = await _started(store)
        store.forget_the_count()

        await repo.upsert_node("Measure", "p::probe/1", {})

        assert store.created_names() == ["idx_fqn_measure"]

    @pytest.mark.asyncio
    async def test_an_index_made_by_the_start_itself_is_in_the_answer_a_label_asks(self) -> None:
        """`:Entity` is both a label a writer may name and an index of the start's own list: the answer
        a label asks is the one read after the start created what was missing."""
        store = _Store()
        repo = await _started(store)
        store.forget_the_count()

        await repo.upsert_node("Entity", "p::probe/1", {})

        assert store.created == []
