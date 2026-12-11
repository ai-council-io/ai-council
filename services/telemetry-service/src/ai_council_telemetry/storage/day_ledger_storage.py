"""The day ledger the two daily rollups share: the UTC day a raw row belongs to, and which ledger
days can no longer be recomputed.

Mixed into ``repository.TelemetryRepository``, which only assembles the storage areas.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import (
    Date,
    cast,
    literal,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ai_council_telemetry.storage.models import (
    KnowledgeAccessDay,
    SearchQualityDay,
)
from ai_council_telemetry.storage.rollup import (
    DueDays,
)

#: Why a ledger day is frozen. One value, and that is a conclusion: retention's window
#: is floored above the reconcile horizon, so it can never take a day the aggregate
#: might still recompute — which leaves erasure as the only way a day inside the
#: horizon can lose its raw rows. A column rather than a boolean so a future reason
#: can be added without a schema change, if one ever becomes reachable.
_FROZEN_RAW_GONE = "raw_gone"


def _utc_day(column: Any) -> Any:  # noqa: ANN401 — SQLAlchemy column expression
    """The UTC calendar day of a ``timestamptz``, independent of the session.

    ``date(timestamptz)`` resolves through the ``TimeZone`` GUC, while the reconcile
    reads a day between explicit UTC bounds. On an instance running anything but UTC
    the two would disagree and a delivery near midnight would be bucketed into a day
    that never reads it — AF-15's row loss with a new mechanism.
    """
    return cast(column.op("AT TIME ZONE")(literal("UTC")), Date)


class DayLedgerStorage:
    """Which ledger days are frozen, stamped for both daily rollups, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def _stamp_frozen_days(
        self,
        model: type[KnowledgeAccessDay] | type[SearchQualityDay],
        plan: DueDays,
    ) -> None:
        """Record on the ledger which days can no longer be recomputed, and WHY.

        The sweep has always known this and only ever wrote it to a log line, which a
        reader of the aggregate never sees (AF-89). Stamped on EVERY pass, in both
        directions, so a day whose raw events come back — a restored partition, a
        stand rebuilt from a dump — stops claiming to be frozen without anyone
        intervening.

        One reason, and that is a conclusion rather than a simplification: retention
        cannot reach a day inside the reconcile horizon (its window is floored above
        it in `archive_old_partitions`), so a day missing from raw within the horizon
        means its rows were ERASED. A second value for "retention took it" would be a
        category that never fires — the shape this whole audit exists to remove.
        """
        frozen = plan.frozen_no_raw
        async with self._session_factory() as session, session.begin():
            if frozen:
                await session.execute(
                    update(model)
                    .where(model.day.in_(frozen))
                    .values(frozen_reason=_FROZEN_RAW_GONE),
                )
            clear = update(model).where(model.frozen_reason.is_not(None))
            if frozen:
                clear = clear.where(model.day.not_in(frozen))
            await session.execute(clear.values(frozen_reason=None))
