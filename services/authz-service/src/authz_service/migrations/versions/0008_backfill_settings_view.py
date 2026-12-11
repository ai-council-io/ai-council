"""Backfill ``project_feature:settings:view`` so nobody silently loses the page

``settings`` became a ``project_feature`` (ADR-041) to gate
``/projects/:id/settings``. Before it existed, the settings page was reachable
by anyone who could SEE the project — and project visibility is exactly "the
role holds at least one ``project_feature`` allow grant on it"
(``project_visible_from_grants``). Deploying the gate without this migration
therefore takes the page away from every non-owner, non-admin, non-manager who
had it: a silent capability regression on upgrade.

So: for every (role, scope) that already holds a ``project_feature`` ALLOW
grant, add ``project_feature:settings:view`` at the same scope. Prior
reachability is preserved exactly — no more, no less.

Deliberately NOT backfilled:
  * ``settings:edit`` — nobody had the right to CHANGE another's project
    configuration before (that was owner-or-admin), so granting it would widen
    access rather than preserve it. It stays a decision an admin makes.
  * roles whose only ``project_feature`` rows are denies — they could not see
    the project, so they had no page to lose.
  * (role, scope) pairs that already carry ANY ``settings`` row — an explicit
    allow or deny someone set deliberately is never overwritten.

Idempotent by construction (``NOT EXISTS`` on the target row), so a re-run is a
no-op. The downgrade removes only the rows this migration could have created.

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


_PROJECT_FEATURE = "project_feature"
_SETTINGS_FEATURE = "settings"


def upgrade() -> None:
    op.execute(
        sa.text(
            """
            INSERT INTO permissions (id, role_id, resource_type, scope_id,
                                     feature, action, effect)
            SELECT gen_random_uuid(), src.role_id, :rt, src.scope_id,
                   :feature, 'view', 1
            FROM (
                SELECT DISTINCT role_id, scope_id
                FROM permissions
                WHERE resource_type = :rt
                  AND effect = 1
                  AND feature <> :feature
            ) AS src
            WHERE NOT EXISTS (
                SELECT 1 FROM permissions p
                WHERE p.role_id = src.role_id
                  AND p.resource_type = :rt
                  AND p.scope_id = src.scope_id
                  AND p.feature = :feature
            )
            """,
        ).bindparams(rt=_PROJECT_FEATURE, feature=_SETTINGS_FEATURE),
    )


def downgrade() -> None:
    # Only the shape this migration inserts: an allow-view on `settings`.
    # An `edit` row, or a deny, was set by a human and is left alone.
    op.execute(
        sa.text(
            """
            DELETE FROM permissions
            WHERE resource_type = :rt
              AND feature = :feature
              AND action = 'view'
              AND effect = 1
            """,
        ).bindparams(rt=_PROJECT_FEATURE, feature=_SETTINGS_FEATURE),
    )
