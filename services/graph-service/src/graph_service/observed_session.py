"""A write-access Neo4j session that tells an observer which projects the store says it wrote.

What it does NOT do, first. It does not judge a statement by its text: a statement is a write
when the store's own summary says so (`counters.contains_updates`), and only then. It does not see
a session opened past :meth:`graph_service.repository.Neo4jRepository._get_session` — a READ
session cannot write, and nothing else opens one (`test_every_write_session_is_observed.py`). And
it knows a write's projects only by its parameters (`project_read_cache.write_scopes`).

When it tells: an auto-commit run is committed by the time its summary arrives, so the session
reads every run's summary as it closes and reports once; a transaction reports after its commit
returns, and a transaction closed without one reports nothing. Never before the commit — a reader
that came between the report and the commit would keep the old graph under the new generation.

A run whose summary cannot be read on the way out of a session that is already failing is taken
as a write: overstating costs a recomputation, understating keeps a stale number.
"""

from __future__ import annotations

import logging
from types import TracebackType
from typing import Any, LiteralString, Protocol

from neo4j import AsyncResult, AsyncSession, AsyncTransaction

from graph_service.domain.project_read_cache import write_scopes

logger = logging.getLogger(__name__)


class WriteObserver(Protocol):
    """Told after each confirmed write, with the projects it named (``None``: it named none)."""

    def note_write(self, scopes: frozenset[str] | None) -> None: ...


class _Runs:
    """The results of one session or transaction, and what each statement's parameters named."""

    def __init__(self) -> None:
        self._runs: list[tuple[AsyncResult, frozenset[str] | None]] = []

    def add(self, result: AsyncResult, params: dict[str, Any]) -> AsyncResult:
        self._runs.append((result, write_scopes(params)))
        return result

    async def written(self, *, failing: bool) -> tuple[bool, frozenset[str] | None]:
        """Whether any run wrote, and the projects the writing runs named (``None``: some named none)."""
        wrote, named_none, scopes = False, False, frozenset[str]()
        for result, named in self._runs:
            if not await _wrote(result, failing=failing):
                continue
            wrote = True
            if named is None:
                named_none = True
            else:
                scopes |= named
        self._runs.clear()
        return wrote, (None if named_none else scopes)


async def _wrote(result: AsyncResult, *, failing: bool) -> bool:
    if not failing:
        return (await result.consume()).counters.contains_updates
    try:
        return (await result.consume()).counters.contains_updates
    except Exception:
        # The session is already leaving on the caller's exception, which is what reaches the
        # caller; this one is that statement's own failure, read only to decide the report.
        logger.debug("a run's summary could not be read; counting it as a write", exc_info=True)
        return True


def _params(parameters: dict[str, Any] | None, kwargs: dict[str, Any]) -> dict[str, Any]:
    return {**(parameters or {}), **kwargs}


class ObservedTransaction:
    """The driver's transaction; reports its writes once the commit has returned."""

    def __init__(self, tx: AsyncTransaction, observer: WriteObserver) -> None:
        self._tx = tx
        self._observer = observer
        self._runs = _Runs()

    async def run(
        self, query: LiteralString, parameters: dict[str, Any] | None = None, **kwargs: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> AsyncResult:
        result = await self._tx.run(query, parameters, **kwargs)
        return self._runs.add(result, _params(parameters, kwargs))

    async def commit(self) -> None:
        # Summaries first: the driver refuses them once the transaction is closed.
        wrote, scopes = await self._runs.written(failing=False)
        await self._tx.commit()
        if wrote:
            self._observer.note_write(scopes)

    async def close(self) -> None:
        await self._tx.close()


class ObservedSession:
    """The driver's write-access session; reports the auto-commit writes it ran as it closes."""

    def __init__(self, session: AsyncSession, observer: WriteObserver) -> None:
        self._session = session
        # What entering the session handed back — the driver's session hands back itself.
        self._open: AsyncSession = session
        self._observer = observer
        self._runs = _Runs()

    async def __aenter__(self) -> ObservedSession:
        self._open = await self._session.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        try:
            wrote, scopes = await self._runs.written(failing=exc is not None)
            if wrote:
                self._observer.note_write(scopes)
        finally:
            await self._session.__aexit__(exc_type, exc, tb)

    async def run(
        self, query: LiteralString, parameters: dict[str, Any] | None = None, **kwargs: Any,  # noqa: ANN401 — Cypher params are dynamic
    ) -> AsyncResult:
        result = await self._open.run(query, parameters, **kwargs)
        return self._runs.add(result, _params(parameters, kwargs))

    async def begin_transaction(self) -> ObservedTransaction:
        return ObservedTransaction(await self._open.begin_transaction(), self._observer)
