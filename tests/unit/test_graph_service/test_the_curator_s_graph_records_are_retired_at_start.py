"""The removed curator's and judge's graph records are settled at graph-service start (KC-2.21).

The pass itself is pinned against a real Neo4j in
`tests/integration/test_the_curator_s_graph_records_are_retired_neo4j.py`. Here: that the start runs
it, says what it cleared only when it cleared something, survives its failure, and that the one
transaction keeps the acquittals BEFORE it deletes the verdicts they are made from.
"""

from __future__ import annotations

import logging
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import graph_service.main as main_mod
import pytest
from graph_service.domain import conventions, curation_retirement
from graph_service.domain.claim_review_calibration import ACQUITTAL_LABEL
from graph_service.domain.conventions import BindingReconciliationOutcome
from graph_service.domain.curation_retirement import CurationRetirement


@pytest.fixture
def quiet_start(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """A start whose other passes do nothing; returns the project listing the start reaches last."""
    monkeypatch.setattr(main_mod.settings, "seed_default_conventions_on_startup", True)
    listing = AsyncMock(return_value=[])
    monkeypatch.setattr(main_mod, "_list_all_project_ids", listing)
    monkeypatch.setattr(main_mod, "_complete_stored_records", AsyncMock())
    monkeypatch.setattr(main_mod, "_keep_default_conventions_seeded", AsyncMock())
    monkeypatch.setattr(
        conventions, "reconcile_convention_bindings",
        AsyncMock(return_value=BindingReconciliationOutcome(reconciled=(), left_for_author=(), edges_dropped=0)),
    )
    return listing


@pytest.mark.asyncio
async def test_the_start_runs_the_retirement_and_says_what_it_cleared(
    quiet_start: AsyncMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    retire = AsyncMock(return_value=CurationRetirement(
        acquittals_kept=698, verdicts_deleted=194, curator_actions_deleted=2260, links_deleted=1,
        freshness_stamps_removed=397,
    ))
    monkeypatch.setattr(curation_retirement, "retire_curation_records", retire)

    with caplog.at_level(logging.INFO, logger=main_mod.__name__):
        await main_mod._background_start_work(MagicMock())  # noqa: SLF001 — the start's own work

    retire.assert_awaited_once()
    said = [r.getMessage() for r in caplog.records if "KC-2.21" in r.getMessage()]
    assert len(said) == 1, said
    assert all(str(n) in said[0] for n in (698, 194, 2260, 1, 397)), said[0]
    quiet_start.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_steady_start_says_nothing(
    quiet_start: AsyncMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        curation_retirement, "retire_curation_records", AsyncMock(return_value=CurationRetirement()),
    )

    with caplog.at_level(logging.INFO, logger=main_mod.__name__):
        await main_mod._background_start_work(MagicMock())  # noqa: SLF001 — the start's own work

    assert not [r for r in caplog.records if "KC-2.21" in r.getMessage()]
    quiet_start.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_failed_retirement_is_named_and_the_start_goes_on(
    quiet_start: AsyncMock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        curation_retirement, "retire_curation_records", AsyncMock(side_effect=RuntimeError("neo4j away")),
    )

    with caplog.at_level(logging.WARNING, logger=main_mod.__name__):
        await main_mod._background_start_work(MagicMock())  # noqa: SLF001 — the start's own work

    assert [r for r in caplog.records if r.levelname == "WARNING" and "KC-2.21" in r.getMessage()]
    quiet_start.assert_awaited_once()


class _Transaction:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        self.statements.append(cypher)
        return [{"kept": 2, "deleted": 3, "stripped": 5}]


class _Repo:
    def __init__(self) -> None:
        self.tx = _Transaction()
        self.opened: list[tuple[str, ...]] = []

    def write_transaction(self, *labels: str) -> Any:
        self.opened.append(labels)
        tx = self.tx

        class _Block:
            async def __aenter__(self) -> _Transaction:
                return tx

            async def __aexit__(self, *_exc: object) -> None:
                return None

        return _Block()


@pytest.mark.asyncio
async def test_the_acquittals_are_kept_before_their_verdicts_are_deleted_in_one_transaction() -> None:
    repo = _Repo()

    retired = await curation_retirement.retire_curation_records(cast("Any", repo))

    assert repo.opened == [(ACQUITTAL_LABEL,)], (
        "one transaction, and the acquittal label is indexed before its first node is written"
    )
    tags = ("keep-acquittals", "verdicts", "curator-actions", "undeclared-links", "freshness-stamps")
    order = [next(tag for tag in tags if f"curation-retirement:{tag}" in cypher)
             for cypher in repo.tx.statements]
    assert order == list(tags), (
        "a verdict deleted before it is relabelled is an acquittal lost for good"
    )
    assert retired == CurationRetirement(
        acquittals_kept=2, verdicts_deleted=3, curator_actions_deleted=3, links_deleted=3,
        freshness_stamps_removed=5,
    )
    assert retired.changed
    assert not CurationRetirement().changed


def test_the_stamp_removal_names_every_stamped_property_and_touches_nothing_else() -> None:
    """The stamp is removed whole, and the removal never reaches what identifies or dates an entry.

    A property left behind keeps reading as a verdict to anything that still projects it; a
    REMOVE of `updated_at` would make the retirement look like an edit to every reader that sorts
    by recency, and of `content_hash` would break the compare-and-set on the write path.
    """
    cypher = curation_retirement.REMOVE_FRESHNESS_STAMPS_CYPHER
    removed = cypher.split(" REMOVE ", 1)[1].split(" RETURN ", 1)[0]
    assert sorted(part.strip() for part in removed.split(",")) == sorted(
        f"k.{prop}" for prop in curation_retirement.RETIRED_FRESHNESS_PROPERTIES
    )
    assert "updated_at" not in cypher and "content_hash" not in cypher
