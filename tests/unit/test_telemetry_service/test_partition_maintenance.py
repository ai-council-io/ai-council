"""Unit tests for the telemetry-service partition maintenance glue.

The heavy lifting (the actual ``CREATE TABLE ... PARTITION OF`` DDL) is
covered by an integration test against real PostgreSQL; here we only check
the thin main-loop glue that periodically invokes it.
"""
from __future__ import annotations

from unittest.mock import AsyncMock

import ai_council_telemetry.main as main_mod
import pytest


@pytest.mark.asyncio
async def test_partition_maintenance_once_calls_ensure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The maintenance tick delegates to ``ensure_monthly_partitions`` and
    returns how many partitions were ensured."""
    repo = AsyncMock()
    repo.ensure_monthly_partitions = AsyncMock(
        return_value=[
            "mcp_tool_call_y2026m06",
            "client_hook_event_y2026m06",
        ],
    )
    monkeypatch.setattr(main_mod, "_repository", repo)

    count = await main_mod._partition_maintenance_once()

    assert count == 2
    repo.ensure_monthly_partitions.assert_awaited_once()


@pytest.mark.asyncio
async def test_partition_maintenance_once_noop_without_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Before the repository is built the tick is a safe no-op."""
    monkeypatch.setattr(main_mod, "_repository", None)

    count = await main_mod._partition_maintenance_once()

    assert count == 0


pytest_plugins = ("pytest_asyncio",)


# ---------------------------------------------------------------------------
# Retention, and the floor it may never go under (AF-95)
# ---------------------------------------------------------------------------


def test_retention_outlives_the_reconcile_horizon() -> None:
    """The configured window must not take days the aggregates may still recompute.

    Two numbers in two files, and the failure mode if they drift is silent: a day
    whose partition retention removed can never be reconciled again, so it freezes
    holding whatever it last held — and nothing distinguishes that from a day that
    was simply quiet. This is the AF-96 shape (two independent literals that agree by
    coincidence) with data loss on the wrong side of it.
    """
    from ai_council_telemetry.config import Settings  # noqa: PLC0415
    from ai_council_telemetry.storage.rollup import (  # noqa: PLC0415
        RECONCILE_HORIZON_DAYS,
    )

    months_of_horizon = RECONCILE_HORIZON_DAYS / 30.0
    assert Settings().retention_months > months_of_horizon, (
        f"retention keeps {Settings().retention_months} month(s) but the aggregates "
        f"may reconcile {RECONCILE_HORIZON_DAYS} days "
        f"(~{months_of_horizon:.1f} months) back"
    )


@pytest.mark.asyncio
async def test_a_window_below_the_horizon_is_widened_not_obeyed() -> None:
    """Enforced in the repository too, because configuration is an input.

    The setting is the operator's dial and the floor is the product's rule; a dial
    turned too far must not be able to destroy data the aggregates still count on. So
    the repository widens the window and says so, rather than trusting whoever called
    it — the same direction ingest takes with a client's unknown payload key.
    """
    from ai_council_telemetry.storage.repository import (  # noqa: PLC0415
        TelemetryRepository,
    )
    from ai_council_telemetry.storage.rollup import (  # noqa: PLC0415
        RECONCILE_HORIZON_DAYS,
    )

    seen: dict[str, object] = {}

    class _Session:
        async def __aenter__(self) -> _Session:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        def begin(self) -> _Session:
            return self

        async def execute(self, *_: object, **__: object) -> object:
            msg = "no partitions in this probe"
            raise AssertionError(msg)

    class _Repo(TelemetryRepository):
        async def _partitions_of(  # type: ignore[override]
            self, session: object, parent: str,
        ) -> list[tuple[str, object]]:
            seen[parent] = True
            return []

    repo = _Repo(lambda: _Session())  # type: ignore[arg-type]
    summary = await repo.archive_old_partitions(retention_months=1)

    assert summary["retention_months"] > RECONCILE_HORIZON_DAYS / 30.0, (
        "a one-month window was applied verbatim; retention would take days the "
        "aggregates still had the right to recompute"
    )
    assert seen, "the probe never reached the partition scan"

