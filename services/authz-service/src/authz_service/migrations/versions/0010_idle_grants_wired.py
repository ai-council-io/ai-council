"""Wire the idle grants; drop the four ``edit`` cells nothing can be given to change (ADR-120)

What this does NOT do: restore anything on downgrade. The code before this revision reads none of
the keys it inserts and none of the rows it deletes (that is what "idle" meant), so both leave the
older code's behaviour unchanged; deleting the inserted rows on the way down would also delete
identical rows an admin set by hand. The older code re-grants the removed cells to every Full
Access role on its own startup (``_backfill_full_access_grants``).

ADR-120. Measured 2026-09-21, 16 of the catalog's 46 grants were demanded by no check anywhere: a
tick in the role matrix that changed nothing. Four of them go, because their features have
nothing a role may be given to change — ``project_feature:compliance:edit`` (the page only
reads) and ``settings:{license,backends,analysis_sources}:edit`` (installation-wide, kept by the
platform admin) — and their stored rows go with them: the startup backfill only ever adds.

The others start being checked where nothing checked them. Each is backfilled to exactly the
people who could already do the thing it now gates, so the upgrade takes nothing from anybody:

* ``chat:edit`` <- ``chat:view`` (same role and scope). Writing in the AI Chat was open to
  whoever could read it.
* ``code:edit`` <- any ``project_feature`` allow (same role and scope). Starting an agent task
  needed only project visibility, and visibility is "holds at least one allow on the project".
* ``review:edit`` <- ``settings:edit`` (same role and scope). The merge-request watch it now
  gates was a project-settings write.
* ``settings:profile:{view,edit}`` and ``settings:license:view`` <- every live global role.
  Listing and managing one's own API keys, and the License page, were open to every member.
  A member with no global role — only project roles, or none — has nothing to carry them, and
  loses API-key management and the License page until an admin gives them a global role with
  those grants. Changing one's own password stays open to everybody.

Grants that start gating something and need no backfill: ``settings:view`` on the project (the
settings page already required it, and migration 0008 gave it to everyone who had the page),
``chat:view`` (the sidebar already hid the chat without it), and the settings areas whose new
check only WIDENS access — ``vms:view``, ``user_management``, ``analysis_sources:view`` — or
guards a page the menu already hid (``backends:view``).

Deleting a removed cell's rows changes project visibility only for a (role, scope) whose EVERY
allow is ``compliance:edit``. Measured on the dev stand before writing this, 2026-09-21::

    SELECT count(*) FROM (SELECT role_id, scope_id,
        bool_and(feature = 'compliance' AND action = 'edit') AS only_removed
      FROM permissions WHERE resource_type='project_feature' AND effect=1
      GROUP BY 1, 2) s WHERE only_removed                                    -> 0 of 31

with two controls on the same instrument: every allow within ``{code, knowledge, settings}`` -> 9
(narrow roles exist, so the query can find them), and no condition -> 31, the number of pairs.
The same stand holds 16 rows of each removed cell (every one on a Full Access role), 26 live
global roles and 3 live project roles.

Every insert skips a (role, scope) that already carries ANY row of the target key: an explicit
allow or deny somebody set is never overwritten, because a migration that widens access has made
a security decision nobody took. Idempotent: a second run finds nothing to delete and nothing
missing.

Revision ID: 0010
Revises: 0009
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


_PROJECT_FEATURE = "project_feature"
_SETTINGS = "settings"

# (resource_type, feature) whose ``edit`` left the catalog.
_REMOVED_EDIT = (
    (_PROJECT_FEATURE, "compliance"),
    (_SETTINGS, "license"),
    (_SETTINGS, "backends"),
    (_SETTINGS, "analysis_sources"),
)

_DROP_REMOVED = """
DELETE FROM permissions
WHERE resource_type = :rt AND feature = :feature AND action = 'edit'
"""

# One project key backfilled from a source: every (role, scope) holding an ALLOW that matches
# the source gets the target at the same scope, unless it already has any row of the target.
_BACKFILL_PROJECT_KEY = """
INSERT INTO permissions (id, role_id, resource_type, scope_id, feature, action, effect)
SELECT gen_random_uuid(), src.role_id, :rt, src.scope_id, :feature, :action, 1
FROM (
    SELECT DISTINCT role_id, scope_id
    FROM permissions
    WHERE resource_type = :rt
      AND effect = 1
      AND (:source_feature = '' OR feature = :source_feature)
      AND (:source_action = '' OR action = :source_action)
) AS src
WHERE NOT EXISTS (
    SELECT 1 FROM permissions p
    WHERE p.role_id = src.role_id
      AND p.resource_type = :rt
      AND p.scope_id = src.scope_id
      AND p.feature = :feature
      AND p.action = :action
)
"""

# One settings key for every live global role (settings grants carry scope ``''``).
_GRANT_EVERY_GLOBAL_ROLE = """
INSERT INTO permissions (id, role_id, resource_type, scope_id, feature, action, effect)
SELECT gen_random_uuid(), r.id, :rt, '', :feature, :action, 1
FROM roles r
WHERE r.deleted_at IS NULL
  AND r.project_id = ''
  AND NOT EXISTS (
      SELECT 1 FROM permissions p
      WHERE p.role_id = r.id
        AND p.resource_type = :rt
        AND p.scope_id = ''
        AND p.feature = :feature
        AND p.action = :action
  )
"""


def _backfill(feature: str, action: str, *, source_feature: str = "", source_action: str = "") -> sa.TextClause:
    """``source_*`` left empty matches any feature / action — "any allow on the project"."""
    return sa.text(_BACKFILL_PROJECT_KEY).bindparams(
        rt=_PROJECT_FEATURE, feature=feature, action=action,
        source_feature=source_feature, source_action=source_action,
    )


def upgrade_statements() -> list[sa.TextClause]:
    """The upgrade as data — one statement per call, since asyncpg runs one at a time.

    The deletes run first, so a removed cell never counts as the "any allow" a backfill copies.
    Exposed so the integration test executes exactly what the migration executes.
    """
    return [
        *(
            sa.text(_DROP_REMOVED).bindparams(rt=rt, feature=feature)
            for rt, feature in _REMOVED_EDIT
        ),
        _backfill("chat", "edit", source_feature="chat", source_action="view"),
        _backfill("code", "edit"),
        _backfill("review", "edit", source_feature="settings", source_action="edit"),
        *(
            sa.text(_GRANT_EVERY_GLOBAL_ROLE).bindparams(rt=_SETTINGS, feature=feature, action=action)
            for feature, action in (("profile", "view"), ("profile", "edit"), ("license", "view"))
        ),
    ]


def upgrade() -> None:
    for statement in upgrade_statements():
        op.execute(statement)


def downgrade() -> None:
    """Nothing to undo that the older code would notice — see the module docstring."""
