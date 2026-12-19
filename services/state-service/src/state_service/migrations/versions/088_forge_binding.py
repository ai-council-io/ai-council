"""Bind a forge token to its destination and invalidate stale exchanges on disconnect.

An old Bitbucket record cannot attest to the Cloud API base or even to which
edition was configured. GitLab has one edition with an instance-relative API.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "088"
down_revision = "087"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("forge_credential", sa.Column(
        "forge_revision", sa.UUID(), nullable=False, server_default=sa.text("gen_random_uuid()"),
    ))
    op.add_column("user_oauth_token", sa.Column("forge_binding", sa.String(64)))
    # Require evidence of the original application before issuance and no change of
    # identity. A refresh also updates updated_at, so only created_at can witness issuance.
    op.execute("""
        UPDATE user_oauth_token t SET forge_binding = 'legacy-audited'
        FROM forge_credential c
        WHERE (t.user_id, t.provider) = (c.user_id, c.provider)
          AND c.provider = 'gitlab' AND c.auth_method = 'oauth_app' AND c.base_url <> ''
          AND c.created_at <= t.created_at
          AND EXISTS (
              SELECT 1 FROM audit_log a
              WHERE a.entity_type = 'forge_credential' AND a.entity_id = c.user_id::text || ':' || c.provider
                AND a.action = 'create' AND a.at = c.created_at
                AND a.payload_after->>'client_id' = c.client_id AND a.payload_after->>'base_url' = c.base_url
          )
          AND NOT EXISTS (
              SELECT 1 FROM audit_log a
              WHERE a.entity_type = 'forge_credential' AND a.entity_id = c.user_id::text || ':' || c.provider
                AND a.at >= c.created_at AND (
                    a.action = 'delete' OR a.payload_after->>'client_id' IS DISTINCT FROM c.client_id
                    OR a.payload_after->>'base_url' IS DISTINCT FROM c.base_url
                    OR a.payload_after->>'auth_method' IS DISTINCT FROM 'oauth_app'
                )
          )
    """)


def downgrade() -> None:
    op.drop_column("user_oauth_token", "forge_binding")
    op.drop_column("forge_credential", "forge_revision")
