"""Tests for graph-service's own seeding of the default conventions (ADR-048).

Two passes. The startup backfill is the "reach prod" mechanism: on startup graph-service seeds the
default conventions into every existing project. The reconcile pass (amendment 2026-10-15) runs every
minute after it and seeds a project whose create-time seed never arrived. These pin their contract —
pagination, per-project isolation, best-effort on failure, the disable toggle, and that a failed
reconcile pass does not end the next — without a live Neo4j or state-service. The check the
reconcile pass asks is pinned against a real Neo4j in
``tests/integration/test_a_project_its_create_seed_missed_gets_its_defaults_neo4j.py``.
"""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import graph_service.main as main_mod
import pytest
from graph_service.domain import conventions


@pytest.mark.asyncio
class TestBackfill:
    async def test_seeds_each_enumerated_project(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            main_mod.settings, "seed_default_conventions_on_startup", True,
        )
        monkeypatch.setattr(
            main_mod, "_list_all_project_ids",
            AsyncMock(return_value=["p1", "p2"]),
        )
        seed = AsyncMock(return_value={
            "created": 9, "skipped": 0, "total": 9, "retired": [],
        })
        monkeypatch.setattr(conventions, "seed_default_conventions", seed)

        repo = MagicMock()
        await main_mod._backfill_default_conventions(repo)

        assert seed.await_count == 2
        seeded_ids = [call.args[1] for call in seed.await_args_list]
        assert seeded_ids == ["p1", "p2"]

    async def test_retirements_are_audited_on_the_backfill_path(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The backfill calls the domain directly, bypassing the servicer — without
        # its own emitter, every prod retirement would land unaudited.
        monkeypatch.setattr(
            main_mod.settings, "seed_default_conventions_on_startup", True,
        )
        monkeypatch.setattr(
            main_mod, "_list_all_project_ids", AsyncMock(return_value=["p1"]),
        )
        retired = [{
            "fqn": "p1::convention/old",
            "name": "Old rule",
            "superseded_by_fqn": "p1::convention/new",
        }]
        monkeypatch.setattr(
            conventions, "seed_default_conventions",
            AsyncMock(return_value={
                "created": 1, "skipped": 9, "total": 10, "retired": retired,
            }),
        )
        emit = AsyncMock()
        monkeypatch.setattr(main_mod, "emit_retirements", emit)

        await main_mod._backfill_default_conventions(MagicMock())

        emit.assert_awaited_once()
        call = emit.await_args_list[0]
        assert call.args[1] == "p1"
        assert call.args[2] == retired

    async def test_the_call_markup_repair_runs_is_audited_and_names_what_it_left(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """ADR-144: the pass reaches installs nobody can log in to only through this start, and
        its repairs are reversible only through the audit rows it hands the emitter."""
        from graph_service.domain import call_markup_repair

        repair = call_markup_repair.KnowledgeRepair(
            "p1::knowledge/note/a", "p1", was="body</content>\n", content="body", removed="</content>\n",
            discarded=(("type", "decision"),),
        )
        left = call_markup_repair.LeftAlone("p1::knowledge/note/b", "p1", "nothing but markup would remain")
        monkeypatch.setattr(
            call_markup_repair, "repair_knowledge_call_markup",
            AsyncMock(return_value=call_markup_repair.MarkupRepairOutcome((repair,), (left,))),
        )
        emit = AsyncMock()
        monkeypatch.setattr(main_mod, "emit_knowledge_repairs", emit)

        with caplog.at_level("INFO", logger=main_mod.__name__):
            await main_mod._repair_stored_records(MagicMock())

        emit.assert_awaited_once()
        assert emit.await_args_list[0].args[1] == (repair,)
        # A decision taken is said at INFO, with what the entry's own field won over; only what no
        # decision could keep is a WARNING.
        assert any(
            r.levelname == "INFO" and "p1::knowledge/note/a" in r.getMessage() and "type" in r.getMessage()
            for r in caplog.records
        )
        assert any(
            r.levelname == "WARNING" and "p1::knowledge/note/b" in r.getMessage()
            and "nothing but markup would remain" in r.getMessage()
            for r in caplog.records
        )
        assert not any("a person decides" in r.getMessage() for r in caplog.records)

    async def test_enumeration_failure_is_swallowed(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            main_mod.settings, "seed_default_conventions_on_startup", True,
        )
        monkeypatch.setattr(
            main_mod, "_list_all_project_ids",
            AsyncMock(side_effect=RuntimeError("state-service down")),
        )
        seed = AsyncMock()
        monkeypatch.setattr(conventions, "seed_default_conventions", seed)
        # Must not raise — the create-trigger still covers new projects.
        await main_mod._backfill_default_conventions(MagicMock())
        seed.assert_not_awaited()

    async def test_per_project_failure_continues(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            main_mod.settings, "seed_default_conventions_on_startup", True,
        )
        monkeypatch.setattr(
            main_mod, "_list_all_project_ids",
            AsyncMock(return_value=["p1", "p2", "p3"]),
        )
        seed = AsyncMock(side_effect=[
            {"created": 9, "skipped": 0, "total": 9, "retired": []},
            RuntimeError("neo4j hiccup on p2"),
            {"created": 9, "skipped": 0, "total": 9, "retired": []},
        ])
        monkeypatch.setattr(conventions, "seed_default_conventions", seed)

        await main_mod._backfill_default_conventions(MagicMock())
        # p2's failure did not abort the loop — p3 was still seeded.
        assert seed.await_count == 3


@pytest.mark.asyncio
class TestListAllProjectIds:
    async def test_paginates_until_short_page(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ai_council_proto.ai_council.state.v1 as statev1
        import ai_council_shared.grpc_client as grpc_client

        fake_channel = MagicMock()
        monkeypatch.setattr(grpc_client, "create_channel", lambda _host, *, peer_wait_s: fake_channel)

        page_size = main_mod._BACKFILL_PAGE_SIZE

        def _page(count: int, start: int) -> SimpleNamespace:
            return SimpleNamespace(
                projects=[SimpleNamespace(id=f"p{start + i}") for i in range(count)],
            )

        # One full page (triggers a second fetch) then a short page (stops).
        pages = [_page(page_size, 0), _page(3, page_size)]
        stub = MagicMock()
        stub.list_projects = AsyncMock(side_effect=pages)
        # `**_kw` because the stub is built through `create_stub` now, which passes
        # the deadline at construction — that is the whole point of AF-152, and a
        # double that refuses the argument is a double of the old contract.
        monkeypatch.setattr(statev1, "StateServiceStub", lambda _ch, **_kw: stub)

        ids = await main_mod._list_all_project_ids()

        assert len(ids) == page_size + 3
        assert stub.list_projects.await_count == 2
        # Channel is always closed, even on the happy path.
        fake_channel.close.assert_called_once()


@pytest.mark.asyncio
class TestReconcile:
    async def test_a_pass_seeds_only_the_projects_missing_a_default_and_audits_them(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(
            main_mod, "_list_all_project_ids", AsyncMock(return_value=["p1", "p2", "p3"]),
        )
        missing = AsyncMock(return_value=["p2"])
        monkeypatch.setattr(conventions, "projects_missing_defaults", missing)
        updated = [{"fqn": "p2::convention/a", "name": "A"}]
        retired = [{"fqn": "p2::convention/old", "name": "Old", "superseded_by_fqn": "p2::convention/a"}]
        seed = AsyncMock(return_value={
            "created": 11, "updated": updated, "skipped": 0, "user_edited": 0, "total": 12,
            "retired": retired,
        })
        monkeypatch.setattr(conventions, "seed_default_conventions", seed)
        emit_updates, emit_retired = AsyncMock(), AsyncMock()
        monkeypatch.setattr(main_mod, "emit_seed_updates", emit_updates)
        monkeypatch.setattr(main_mod, "emit_retirements", emit_retired)

        repo = MagicMock()
        with caplog.at_level(logging.INFO, logger=main_mod.__name__):
            seeded = await main_mod._reconcile_default_conventions(repo)

        assert seeded == ["p2"]
        missing.assert_awaited_once_with(repo, ["p1", "p2", "p3"])
        assert [call.args[1] for call in seed.await_args_list] == ["p2"]
        assert [call.args[1:] for call in emit_updates.await_args_list] == [("p2", updated)]
        assert [call.args[1:] for call in emit_retired.await_args_list] == [("p2", retired)]
        # Seeding a project is the one outcome of this pass, and it is said with the project.
        assert any(
            r.levelname == "INFO" and "p2" in r.getMessage() and "11" in r.getMessage()
            for r in caplog.records
        )

    async def test_a_pass_that_finds_nothing_missing_seeds_nothing_and_says_nothing(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        monkeypatch.setattr(main_mod, "_list_all_project_ids", AsyncMock(return_value=["p1"]))
        monkeypatch.setattr(conventions, "projects_missing_defaults", AsyncMock(return_value=[]))
        seed = AsyncMock()
        monkeypatch.setattr(conventions, "seed_default_conventions", seed)

        with caplog.at_level(logging.INFO, logger=main_mod.__name__):
            assert await main_mod._reconcile_default_conventions(MagicMock()) == []

        seed.assert_not_awaited()
        assert not caplog.records

    async def test_one_project_failing_does_not_stop_the_others(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(main_mod, "_list_all_project_ids", AsyncMock(return_value=["p1", "p2"]))
        monkeypatch.setattr(
            conventions, "projects_missing_defaults", AsyncMock(return_value=["p1", "p2"]),
        )
        seed = AsyncMock(side_effect=[
            RuntimeError("neo4j hiccup on p1"),
            {"created": 12, "updated": [], "skipped": 0, "user_edited": 0, "total": 12, "retired": []},
        ])
        monkeypatch.setattr(conventions, "seed_default_conventions", seed)

        assert await main_mod._reconcile_default_conventions(MagicMock()) == ["p2"]
        assert seed.await_count == 2

    async def test_a_failed_pass_does_not_end_the_next(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    ) -> None:
        passes = AsyncMock(side_effect=[RuntimeError("state-service down"), [], asyncio.CancelledError()])
        monkeypatch.setattr(main_mod, "_reconcile_default_conventions", passes)

        with caplog.at_level(logging.WARNING, logger=main_mod.__name__), pytest.raises(
            asyncio.CancelledError,
        ):
            await main_mod._keep_default_conventions_seeded(MagicMock(), interval_s=0)

        assert passes.await_count == 3
        assert any(
            r.levelname == "WARNING" and r.exc_info is not None for r in caplog.records
        ), "the failed pass's cause is not in the log"

    async def test_the_start_seeds_every_project_then_keeps_them_seeded(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(main_mod.settings, "seed_default_conventions_on_startup", True)
        order: list[str] = []
        monkeypatch.setattr(
            main_mod, "_backfill_default_conventions",
            AsyncMock(side_effect=lambda _repo: order.append("backfill")),
        )
        monkeypatch.setattr(
            main_mod, "_keep_default_conventions_seeded",
            AsyncMock(side_effect=lambda _repo, **_kw: order.append("keep")),
        )

        await main_mod._seed_default_conventions(MagicMock())

        assert order == ["backfill", "keep"]

    async def test_switched_off_seeding_runs_neither_pass(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(main_mod.settings, "seed_default_conventions_on_startup", False)
        backfill, keep = AsyncMock(), AsyncMock()
        monkeypatch.setattr(main_mod, "_backfill_default_conventions", backfill)
        monkeypatch.setattr(main_mod, "_keep_default_conventions_seeded", keep)

        await main_mod._seed_default_conventions(MagicMock())

        backfill.assert_not_awaited()
        keep.assert_not_awaited()
