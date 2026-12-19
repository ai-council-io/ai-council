"""Per-label ``fqn`` indexes are created for EVERY label that is written.

Regression guard for the 2026-07-24 incident: ``:Measure`` and ``:Finding``
were written by the external-findings ETL but were missing from the
hand-maintained bootstrap label list, so ``MERGE (n:Measure {fqn: …})``
planned a ``NodeByLabelScan`` over every ``:Measure`` in the database — per
UNWIND row. A 2000-node batch took ~60 s and the pull could never finish
inside its activity timeout.

The fix removes the hand-maintained list as a source of correctness: the
index is ensured lazily by the write path itself, so a label invented
tomorrow is indexed the first time anything writes it.
"""

from __future__ import annotations

import re
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service.repository import Neo4jRepository


def _repo(*, single: Any = None) -> tuple[Neo4jRepository, AsyncMock]:
    """A repository over a fake driver; returns (repo, session) for assertions."""
    result = AsyncMock()
    result.single = AsyncMock(return_value=single)
    result.data = AsyncMock(return_value=[])

    session = AsyncMock()
    session.run = AsyncMock(return_value=result)

    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=None)

    driver = MagicMock()
    driver.session = MagicMock(return_value=ctx)
    return Neo4jRepository(driver=driver), session


#: What a start's reads get off this store: no node migrated to `:Entity`, and none carrying `:BaseEntity`
#: (the label counter, KR-63) — so the start runs the BaseEntity pass before any server, as Neo4j would say.
_START_ANSWER = {"migrated": 0, "held": 0}


def _index_statements(session: AsyncMock) -> list[str]:
    return [
        str(call.args[0])
        for call in session.run.call_args_list
        if call.args and "CREATE INDEX" in str(call.args[0])
    ]


class TestLazyLabelIndex:
    @pytest.mark.asyncio
    async def test_batch_upsert_creates_index_for_unknown_label(self) -> None:
        repo, session = _repo(single={"upserted": 1})

        await repo.batch_upsert("Measure", [{"fqn": "p::m/1", "properties": {}}])

        stmts = _index_statements(session)
        assert any("(n:Measure) ON (n.fqn)" in s for s in stmts), stmts

    @pytest.mark.asyncio
    async def test_upsert_node_creates_index_for_unknown_label(self) -> None:
        repo, session = _repo(single={"n": {"fqn": "p::f/1"}})

        await repo.upsert_node("Finding", "p::f/1", {})

        stmts = _index_statements(session)
        assert any("(n:Finding) ON (n.fqn)" in s for s in stmts), stmts

    @pytest.mark.asyncio
    async def test_index_is_created_once_per_label(self) -> None:
        """The DDL is memoised — the hot write path pays one extra round-trip
        per label per process, not one per batch."""
        repo, session = _repo(single={"upserted": 1})

        for _ in range(3):
            await repo.batch_upsert("Measure", [{"fqn": "p::m/1", "properties": {}}])

        stmts = [s for s in _index_statements(session) if "n:Measure" in s]
        assert len(stmts) == 1, stmts

    @pytest.mark.asyncio
    async def test_ddl_failure_does_not_fail_the_write(self) -> None:
        """A user without index privileges still gets their data stored —
        slowly, but stored."""
        repo, session = _repo(single={"upserted": 1})

        async def run(cypher: str, *_a: Any, **_: Any) -> Any:
            if "CREATE INDEX" in str(cypher):
                raise RuntimeError("no schema privileges")
            result = AsyncMock()
            result.single = AsyncMock(return_value={"upserted": 1})
            return result

        session.run = AsyncMock(side_effect=run)
        # The write itself is a transaction of short statements (ADR-190).
        written = AsyncMock()
        written.data = AsyncMock(return_value=[{"upserted": 1}])
        tx = AsyncMock()
        tx.run = AsyncMock(return_value=written)
        session.begin_transaction = AsyncMock(return_value=tx)

        assert await repo.batch_upsert(
            "Measure", [{"fqn": "p::m/1", "properties": {}}],
        ) == 1
        tx.commit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_rejects_a_label_that_is_not_an_identifier(self) -> None:
        """The label is interpolated into Cypher, so it must be an identifier —
        anything else is a bug at the call site (or an injection attempt)."""
        repo, session = _repo(single={"upserted": 1})

        with pytest.raises(ValueError, match="label"):
            await repo.batch_upsert(
                "Measure) DETACH DELETE n //", [{"fqn": "x", "properties": {}}],
            )
        assert not session.run.await_args_list

    @pytest.mark.asyncio
    async def test_rejects_an_empty_label(self) -> None:
        repo, _session = _repo(single={"upserted": 1})

        with pytest.raises(ValueError, match="label"):
            await repo.batch_upsert("", [{"fqn": "x", "properties": {}}])


class TestBootstrapIndexes:
    @pytest.mark.asyncio
    async def test_bootstrap_creates_the_non_fqn_indexes(self) -> None:
        """The composite/hot-read indexes cannot be derived from a write's
        label, so they stay explicit in the bootstrap."""
        repo, session = _repo(single=_START_ANSWER)

        await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        stmts = " | ".join(_index_statements(session))
        assert "(n:Entity) ON (n.fqn)" in stmts
        assert "(n:Entity) ON (n.project_id)" in stmts
        assert "(n:File) ON (n.project_id, n.path)" in stmts
        assert "(n:KnowledgeEntry) ON (n.project_id, n.content_hash)" in stmts

    @pytest.mark.asyncio
    async def test_bootstrap_creates_the_text_index_on_entity_fqn(self) -> None:
        """The RANGE index beside it cannot serve CONTAINS, and a regex predicate
        can use no index at all — which is why knowledge rebinding spent 26 minutes
        scanning. The literal prefilter that replaces it seeks through THIS index,
        so a rebuild of the bootstrap list that drops it silently restores the
        26 minutes with every match count still correct: nothing else would fail.
        """
        repo, session = _repo(single=_START_ANSWER)

        await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        text_stmts = [
            str(call.args[0])
            for call in session.run.call_args_list
            if call.args and "CREATE TEXT INDEX" in str(call.args[0])
        ]
        assert any("(n:Entity) ON (n.fqn)" in s for s in text_stmts), text_stmts

    @pytest.mark.asyncio
    async def test_a_failed_index_ddl_is_reported(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """It used to be ``except Exception: pass``, commented "index already exists".

        It never was that: every statement carries ``IF NOT EXISTS``, which succeeds
        silently when the index is there. So the handler only ever swallowed REAL
        failures — and an index that fails to appear costs performance without failing
        anything, which means nothing downstream can report it either.
        """
        repo, session = _repo(single=_START_ANSWER)

        async def run(cypher: str, *_a: Any, **_: Any) -> Any:
            if "TEXT INDEX" in str(cypher):
                raise RuntimeError("no schema privileges")
            result = AsyncMock()
            result.single = AsyncMock(return_value={"migrated": 0})
            result.data = AsyncMock(return_value=[])
            return result

        session.run = AsyncMock(side_effect=run)

        with caplog.at_level("WARNING"):
            await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        assert "idx_fqn_text_entity" in caplog.text

    @pytest.mark.asyncio
    async def test_an_index_that_is_not_online_is_named(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Reporting by attempt cannot distinguish "the statement returned" from "the
        index is serving queries" — a POPULATING index, or one an operator dropped after
        the last boot, counts as success. The boot check asks the database instead."""
        repo, session = _repo(single=_START_ANSWER)

        async def run(cypher: str, *_a: Any, **_: Any) -> Any:
            result = AsyncMock()
            result.single = AsyncMock(return_value={"migrated": 0})
            if "SHOW INDEXES" in str(cypher):
                # Everything present and online EXCEPT the text index.
                result.data = AsyncMock(
                    return_value=[
                        {"name": "idx_fqn_entity", "state": "ONLINE"},
                        {"name": "idx_project_id_entity", "state": "ONLINE"},
                        {"name": "idx_file_project_path", "state": "ONLINE"},
                        {"name": "idx_content_hash_knowledgeentry", "state": "ONLINE"},
                        {"name": "idx_knowledge_review_acquittal_project", "state": "ONLINE"},
                        {"name": "idx_versioned_edge_interval", "state": "ONLINE"},
                        {"name": "idx_fqn_text_entity", "state": "POPULATING"},
                    ]
                )
            else:
                result.data = AsyncMock(return_value=[])
            return result

        session.run = AsyncMock(side_effect=run)

        with caplog.at_level("WARNING"):
            await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        assert "NOT online" in caplog.text
        assert "idx_fqn_text_entity" in caplog.text

    @pytest.mark.asyncio
    async def test_a_lost_ddl_race_is_not_reported_as_a_failure(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """`IF NOT EXISTS` covers "it is already there", NOT "someone is creating it right
        now" — a concurrent creator makes the loser raise EquivalentSchemaRuleAlreadyExists.

        Reporting that is worse than saying nothing: it fires on every boot of every extra
        replica, and an operator who sees stack traces at each restart stops reading them —
        which is exactly where the real failure would then hide.
        """
        repo, session = _repo(single=_START_ANSWER)

        class _RacedError(Exception):
            code = "Neo.ClientError.Schema.EquivalentSchemaRuleAlreadyExists"

        async def run(cypher: str, *_a: Any, **_: Any) -> Any:
            if "TEXT INDEX" in str(cypher):
                raise _RacedError
            result = AsyncMock()
            result.single = AsyncMock(return_value={"migrated": 0})
            result.data = AsyncMock(return_value=[])
            return result

        session.run = AsyncMock(side_effect=run)

        with caplog.at_level("WARNING"):
            await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        assert "DDL failed" not in caplog.text

    @pytest.mark.asyncio
    async def test_a_deadlocked_ddl_is_retried_once(self) -> None:
        """Concurrent schema writes deadlock; the DDL is idempotent, so it just runs again.
        Surfacing a transient that resolves itself only teaches operators to ignore logs."""
        repo, session = _repo(single=_START_ANSWER)
        attempts: list[str] = []

        class _DeadlockError(Exception):
            code = "Neo.TransientError.Transaction.DeadlockDetected"

        async def run(cypher: str, *_a: Any, **_: Any) -> Any:
            text = str(cypher)
            # One index, named: the bootstrap now creates two TEXT indexes, and a substring over
            # both would count the second one's single attempt as this one's retry.
            if "TEXT INDEX idx_fqn_text_entity" in text:
                attempts.append(text)
                if len(attempts) == 1:
                    raise _DeadlockError
            result = AsyncMock()
            result.single = AsyncMock(return_value={"migrated": 0})
            result.data = AsyncMock(return_value=[])
            return result

        session.run = AsyncMock(side_effect=run)

        await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        assert len(attempts) == 2, attempts

    @pytest.mark.asyncio
    async def test_a_deadlock_that_does_not_settle_is_reported(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """One retry, not an infinite one — and if it still fails, it is a real failure."""
        repo, session = _repo(single=_START_ANSWER)

        class _DeadlockError(Exception):
            code = "Neo.TransientError.Transaction.DeadlockDetected"

        async def run(cypher: str, *_a: Any, **_: Any) -> Any:
            if "TEXT INDEX" in str(cypher):
                raise _DeadlockError
            result = AsyncMock()
            result.single = AsyncMock(return_value={"migrated": 0})
            result.data = AsyncMock(return_value=[])
            return result

        session.run = AsyncMock(side_effect=run)

        with caplog.at_level("WARNING"):
            await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        assert "idx_fqn_text_entity" in caplog.text

    @pytest.mark.asyncio
    async def test_all_indexes_online_says_nothing(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A warning that fires on the healthy path is a warning nobody reads.

        The indexes answered ONLINE are the ones the bootstrap CREATED, read off its
        own statements. A list typed here drifted the day an index was added (ADR-162
        added `idx_review_dismissal_line`) and failed on a healthy path for a reason
        that had nothing to do with health.
        """
        repo, session = _repo(single=_START_ANSWER)
        created: list[str] = []

        async def run(cypher: str, *_a: Any, **_: Any) -> Any:
            text = str(cypher)
            created.extend(re.findall(r"CREATE (?:(?:TEXT )?INDEX|CONSTRAINT) (\w+)", text))
            result = AsyncMock()
            result.single = AsyncMock(return_value=_START_ANSWER)
            result.data = AsyncMock(
                return_value=[{"name": n, "state": "ONLINE"} for n in created]
                if "SHOW INDEXES" in text
                else []
            )
            return result

        session.run = AsyncMock(side_effect=run)

        with caplog.at_level("WARNING"):
            await repo._ensure_indexes()  # noqa: SLF001 — the unit under test

        # The control: the derivation saw the bootstrap's statements at all.
        assert {"idx_fqn_entity", "idx_review_dismissal_line"} <= set(created)
        assert "NOT online" not in caplog.text
