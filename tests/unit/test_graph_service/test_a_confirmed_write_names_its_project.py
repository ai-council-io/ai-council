"""A write session tells its observer what the STORE says it wrote, after the commit (`observed_session`).

The doubles answer the way the driver does — `result.consume()` returns the summary whose
`counters.contains_updates` the store set, a second `consume()` returns it again, and a result of a
closed transaction refuses — and `test_project_numbers_follow_the_graph_neo4j.py` asks the real
driver the same questions. What the broken versions answer differently: a session that notes every
run drops the cache on each read; one that notes before the commit lets a reader cache the old graph
under the new generation; one that never notes keeps a stale number forever.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from graph_service.observed_session import ObservedSession

A = "a1000000-0000-4000-8000-000000000001"
B = "12e860e7-5b33-4bdf-969b-978719d3c8af"


@dataclass
class _Counters:
    contains_updates: bool


@dataclass
class _Summary:
    counters: _Counters


class _ResultConsumedError(Exception):
    pass


@dataclass
class _Result:
    wrote: bool
    tx: _Tx | None = None
    fails: bool = False

    async def data(self) -> list[dict[str, Any]]:
        return []

    async def consume(self) -> _Summary:
        if self.fails:
            raise RuntimeError("the statement failed")
        if self.tx is not None and self.tx.closed:
            raise _ResultConsumedError("The result is out of scope.")
        return _Summary(_Counters(self.wrote))


@dataclass
class _Tx:
    events: list[str]
    writes: list[bool]
    closed: bool = False

    async def run(self, query: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> _Result:  # noqa: ANN401
        return _Result(self.writes.pop(0), tx=self)

    async def commit(self) -> None:
        self.events.append("commit")
        self.closed = True

    async def close(self) -> None:
        self.events.append("close")
        self.closed = True


@dataclass
class _Session:
    writes: list[bool]
    events: list[str] = field(default_factory=list)
    failing: bool = False

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.events.append("session closed")

    async def run(self, query: str, parameters: dict[str, Any] | None = None, **kwargs: Any) -> _Result:  # noqa: ANN401
        return _Result(self.writes.pop(0), fails=self.failing)

    async def begin_transaction(self) -> _Tx:
        return _Tx(self.events, self.writes)


@dataclass
class _Observer:
    events: list[str]
    noted: list[frozenset[str] | None] = field(default_factory=list)

    def note_write(self, scopes: frozenset[str] | None) -> None:
        self.events.append("noted")
        self.noted.append(scopes)


def _observed(*writes: bool) -> tuple[ObservedSession, _Session, _Observer]:
    session = _Session(list(writes))
    observer = _Observer(session.events)
    return ObservedSession(session, observer), session, observer  # type: ignore[arg-type]


class TestAnAutoCommitRun:
    async def test_a_write_is_noted_with_the_projects_its_parameters_name(self) -> None:
        observed, _, observer = _observed(True)
        async with observed as s:
            await (await s.run("MERGE (n:X {fqn: $fqn})", {"fqn": f"{A}::x"})).data()
        assert observer.noted == [frozenset({A})]

    async def test_keyword_parameters_name_projects_too(self) -> None:
        observed, _, observer = _observed(True)
        async with observed as s:
            await s.run("MATCH (n {project_id: $pid}) SET n.x = 1", pid=B)
        assert observer.noted == [frozenset({B})]

    async def test_a_read_is_not_noted(self) -> None:
        observed, _, observer = _observed(False, False)
        async with observed as s:
            await (await s.run("MATCH (n {project_id: $pid}) RETURN n", {"pid": A})).data()
            await s.run("RETURN 1")
        assert observer.noted == []

    async def test_a_write_naming_no_project_is_noted_as_every_project(self) -> None:
        observed, _, observer = _observed(True)
        async with observed as s:
            await s.run("MATCH (n) WHERE NOT n:Entity SET n:Entity")
        assert observer.noted == [None]

    async def test_two_writes_in_one_session_are_noted_once_with_both_projects(self) -> None:
        observed, _, observer = _observed(True, False, True)
        async with observed as s:
            await s.run("w", pid=A)
            await s.run("r", pid=A)
            await s.run("w", pid=B)
        assert observer.noted == [frozenset({A, B})]

    async def test_a_session_left_by_an_exception_still_notes_what_committed(self) -> None:
        observed, _, observer = _observed(True)
        with pytest.raises(ValueError, match="caller"):
            async with observed as s:
                await s.run("w", pid=A)
                raise ValueError("caller")
        assert observer.noted == [frozenset({A})]

    async def test_a_run_whose_outcome_cannot_be_read_is_taken_as_a_write(self) -> None:
        session = _Session([True], failing=True)
        observer = _Observer(session.events)
        with pytest.raises(ValueError, match="caller"):
            async with ObservedSession(session, observer) as s:  # type: ignore[arg-type]
                await s.run("w", pid=A)
                raise ValueError("caller")
        assert observer.noted == [frozenset({A})]


class TestATransaction:
    async def test_a_write_is_noted_after_the_commit_and_not_before(self) -> None:
        observed, session, observer = _observed(True)
        async with observed as s:
            tx = await s.begin_transaction()
            await (await tx.run("w", {"pid": A})).data()
            assert observer.noted == []
            await tx.commit()
        assert observer.noted == [frozenset({A})]
        assert session.events.index("commit") < session.events.index("noted")

    async def test_a_transaction_closed_without_commit_notes_nothing(self) -> None:
        observed, _, observer = _observed(True)
        async with observed as s:
            tx = await s.begin_transaction()
            await tx.run("w", {"pid": A})
            await tx.close()
        assert observer.noted == []

    async def test_a_transaction_that_only_read_notes_nothing(self) -> None:
        observed, _, observer = _observed(False)
        async with observed as s:
            tx = await s.begin_transaction()
            await tx.run("r", {"pid": A})
            await tx.commit()
        assert observer.noted == []
