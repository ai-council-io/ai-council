"""Rename ``project_feature:c4`` to ``graph``; drop the grants of the retired pages (ADR-114)

What this does NOT do: restore anything on downgrade that the upgrade deleted. The
``dependencies`` and ``expert_review`` rows are gone for good; a downgrade renames ``graph``
back to ``c4`` and nothing more. The older code re-grants both retired features to every
Full Access role on its own startup (``_backfill_full_access_grants``), so only grants an
admin set by hand on a custom role are lost — and those authorised pages that no longer
exist.

ADR-114 removed the C4 Architecture, Dependencies and Expert Review pages, together with
every route and RPC that only they used. Two consequences for stored grants:

* ``c4`` is RENAMED, not dropped. It always governed more than the C4 page: the entity
  graph (``/projects/:id/graph``), the branch list and sync, and the agent's
  ``get_dependency_graph``. A role keeps exactly the access it had, under the name that
  says what it is.
* ``dependencies`` and ``expert_review`` are DELETED. Nothing checks them any more, and a
  stale row is not harmless: project visibility is "the role holds at least one
  ``project_feature`` allow on it" (``project_visible_from_grants``), so a leftover allow
  would keep a project listed for a role that can open nothing in it.

Deleting those rows changes visibility only for a (role, scope) whose EVERY allow is on a
retired feature. Measured on the dev stand before writing this, 2026-09-21::

    SELECT count(*) FROM (SELECT role_id, scope_id,
        bool_and(feature IN ('dependencies','expert_review')) AS only_retired
      FROM permissions WHERE resource_type='project_feature' AND effect=1
      GROUP BY 1, 2) s WHERE only_retired                                    -> 0 of 31

with two controls on the same instrument: the set ``{code, knowledge, settings}`` in
place of the retired pair -> 9 (narrow roles exist, so the query can find them), and a
set matching every feature -> 31, equal to the number of (role, scope) pairs.

A role that already holds a ``graph`` row for the same (scope, action) cannot keep both
rows through the rename (``uq_permissions_role_resource_action``). The two merge into
the ``graph`` row with the STRICTER effect: a deny on either side wins, because a
migration that widens access has made a security decision nobody took. Nothing in the
product can mint such a pair today — the rename is the only writer of ``graph`` before
this revision — so the merge is what keeps the statement correct if it ever runs twice or
after a partial manual fix, not a case expected on a real install.

Idempotent: a second run finds no ``c4`` rows and no retired rows, and changes nothing.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


_PROJECT_FEATURE = "project_feature"
_OLD_NAME = "c4"
_NEW_NAME = "graph"
# The features whose pages, routes and RPCs ADR-114 removed.
_RETIRED = ("dependencies", "expert_review")

# 1. Fold the effect of a row about to be renamed into a row that already carries the
#    target name: the stricter one wins (0 = deny < 1 = allow).
_MERGE_INTO_EXISTING = """
UPDATE permissions AS target
SET effect = LEAST(target.effect, source.effect)
FROM permissions AS source
WHERE source.resource_type = :rt AND source.feature = :source
  AND target.resource_type = :rt AND target.feature = :target
  AND target.role_id = source.role_id
  AND target.scope_id = source.scope_id
  AND target.action = source.action
"""

# 2. The merged source rows are now redundant.
_DROP_MERGED = """
DELETE FROM permissions AS source
WHERE source.resource_type = :rt AND source.feature = :source
  AND EXISTS (
    SELECT 1 FROM permissions AS target
    WHERE target.resource_type = :rt AND target.feature = :target
      AND target.role_id = source.role_id
      AND target.scope_id = source.scope_id
      AND target.action = source.action
  )
"""

# 3. Everything left carries over one to one: scope, action and effect unchanged.
_RENAME = """
UPDATE permissions SET feature = :target
WHERE resource_type = :rt AND feature = :source
"""

_DROP_RETIRED = """
DELETE FROM permissions WHERE resource_type = :rt AND feature = :feature
"""


def _rename(source: str, target: str) -> list[sa.TextClause]:
    return [
        sa.text(sql).bindparams(rt=_PROJECT_FEATURE, source=source, target=target)
        for sql in (_MERGE_INTO_EXISTING, _DROP_MERGED, _RENAME)
    ]


def upgrade_statements() -> list[sa.TextClause]:
    """The upgrade as data — one statement per call, since asyncpg runs one at a time.

    Exposed so the integration test executes exactly what the migration executes.
    """
    return [
        *_rename(_OLD_NAME, _NEW_NAME),
        *(
            sa.text(_DROP_RETIRED).bindparams(rt=_PROJECT_FEATURE, feature=feature)
            for feature in _RETIRED
        ),
    ]


def downgrade_statements() -> list[sa.TextClause]:
    """Only the rename is reversible; see the module docstring for what is not."""
    return _rename(_NEW_NAME, _OLD_NAME)


def upgrade() -> None:
    for statement in upgrade_statements():
        op.execute(statement)


def downgrade() -> None:
    for statement in downgrade_statements():
        op.execute(statement)
