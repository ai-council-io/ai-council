"""Drop the stored addresses the identifier rule now refuses (KR-53).

Before KR-53 `safe_identifier` kept any `<pid>::<kind>/…` address, so a code entity whose project prefix
reached a tool answer was stored with a hashed tail: 17 such addresses on the reference stand on
2026-11-18, in the aggregate and in the raw tool calls it is rebuilt from (defect
`knowledge/note/dbc057a0abc14e76b60f49450b9d98a5`). The work is
`ai_council_telemetry.storage.address_purge`: one function, condition taken from the address grammar,
counts logged — zero included.

A migration rather than a pass on start: this service keeps its own migrations, and the purge is a
one-time change of stored data that a later start must not repeat. Downgrade restores nothing — what was
removed is what the store must not hold.
"""

from __future__ import annotations

import logging

from ai_council_telemetry.storage.address_purge import purge_unrecordable_addresses
from alembic import op

revision = "025"
down_revision = "024"
branch_labels = None
depends_on = None

logger = logging.getLogger(__name__)


def upgrade() -> None:
    purged = purge_unrecordable_addresses(op.get_bind())
    logger.info(
        "telemetry migration 025: dropped addresses the identifier rule refuses — aggregate rows %d, "
        "tool calls rewritten %d, hook payload values rewritten %d, day fingerprints cleared %d",
        purged.aggregate_rows, purged.tool_calls, purged.hook_values, purged.day_fingerprints_cleared,
    )


def downgrade() -> None:
    """Nothing to put back: the rows removed are rows the store must not hold."""
