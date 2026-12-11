"""Add ``pricing_cache`` table for P9 cost tracking (T9.1.a, ADR-026).

Durable cache of per-(provider, model) LLM token rates. Populated two ways:

* **Seeded** from the vendored snapshot (``ai_council_shared/resources/
  pricing_snapshot.json``) on an empty table at state-service startup, so cost
  lookups work offline / on first boot (``source='vendored'``).
* **Refreshed** daily by the orchestrator ``refresh_pricing_table`` workflow
  (T9.1.b) which pulls LiteLLM's live ``model_prices_and_context_window.json``
  and overwrites rows with ``source='litellm'``.

Schema choices
==============

* **Composite PK (provider, model)** — the cost_calculator (T9.3) looks up an
  exact ``(model, provider)`` pair. One rate row per pair; the daily refresh
  UPSERTs by this key.

* **Token rates as DOUBLE PRECISION** — LiteLLM's native unit is cost *per
  token* as a float (e.g. ``3e-06`` = $3 / 1M tokens). Float matches the
  upstream source and is ample for the <5% cost-accuracy criterion (P9). The
  two cache rates are NULL-able — many models/providers don't bill a separate
  prompt-cache rate.

* **source** ``litellm`` | ``vendored`` — provenance so the UI/ops can tell a
  freshly-refreshed rate from the bundled fallback. ``CHECK`` over ENUM for the
  same evolvability reason migrations 010/012/020 cite.

* **updated_at** — when the row was last written (seed or refresh). TTL (48h
  per roadmap §9.1) is interpreted at the refresh layer, not enforced here: a
  stale row is still better than no rate, so reads never drop it.

Revision ID: 023
Revises: 022
Create Date: 2026-05-29
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "023"
down_revision: str | None = "022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_SOURCE_VALUES = ("'litellm'", "'vendored'")
_SOURCE_CHECK = f"source IN ({', '.join(_SOURCE_VALUES)})"


def upgrade() -> None:
    op.create_table(
        "pricing_cache",
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("model", sa.String(255), primary_key=True),
        sa.Column("input_cost_per_token", sa.Float, nullable=False),
        sa.Column("output_cost_per_token", sa.Float, nullable=False),
        sa.Column("cache_creation_input_token_cost", sa.Float, nullable=True),
        sa.Column("cache_read_input_token_cost", sa.Float, nullable=True),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(_SOURCE_CHECK, name="ck_pricing_cache_source"),
    )


def downgrade() -> None:
    op.drop_table("pricing_cache")
