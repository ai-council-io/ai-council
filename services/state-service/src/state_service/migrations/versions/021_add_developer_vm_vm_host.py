"""Add ``vm_host`` column to ``developer_vm`` for P10 Dev server preview (T10.4.c.0).

Foundation for T10.4.c orchestrator activities + Caddy admin API
integration.  Caddy reverse-proxy on Council host needs to forward
``<task-id>.preview.<domain>:<port>`` traffic to the dev-server
subprocess running on the developer's VM.  The agent reverse-connects
to Council via gRPC — Council never knows the VM's outbound-reachable
network address.

Schema choice — operator-managed ``vm_host`` (NOT auto-discovered)
================================================================

Decision matches Coder.com's "Direct Connections" workspace networking
pattern for trusted-network deployments (corporate VPN, LAN, direct
public-IP VMs).  Operator enters the VM's reachable host during VM
enrollment OR install-script auto-detects + reports via heartbeat
(T10.4.followup-b — deferred wiring).

Future expansion (internet-traversal, behind-NAT VMs) would layer on
Tailscale / WireGuard mesh as a deployment-mode follow-up (ADR-028
candidate, documented in T10.4.followup-b).  The ``vm_host`` column
remains correct for the trusted-network case and is the right
primitive for the mesh case too (mesh-internal IP goes in the column).

Why nullable
============

Existing rows backfill to NULL — no DML needed.  T10.4.c.2 orchestrator
activity surfaces a clean ``"VM has no host configured"`` error when an
operator tries to start a dev server on a VM with vm_host=NULL.  The
``StartDevServer`` flow fails fast at activity entry rather than
landing a half-registered route.

Why VARCHAR(255), not INET
==========================

Operator may enter either an IP literal (``192.168.1.50``) or a
hostname (``vm-laptop.lan``, ``dev1.preview.example.com``).  INET would
reject hostnames; TEXT would lose the cap.  255 matches DNS hostname
upper bound (RFC 1035 §2.3.4) + accommodates IPv6 literals (max 45
chars).  Caddy upstream string ships as ``<vm_host>:<port>`` so length
is not load-bearing on the proxy side.

Why index on vm_host
====================

Two foreseeable query patterns:
  1. Reverse lookup ``which VM has this host?`` for ops debugging.
  2. ``find all VMs reachable on this subnet`` for bulk-route migration
     (e.g. operator changes Council's local subnet).
Index size is negligible (one row per registered VM).

Revision ID: 021
Revises: 020
Create Date: 2026-05-25
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "021"
down_revision: str | None = "020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "developer_vm",
        sa.Column("vm_host", sa.String(255), nullable=True),
    )
    op.create_index(
        "ix_developer_vm_vm_host", "developer_vm", ["vm_host"],
    )


def downgrade() -> None:
    op.drop_index("ix_developer_vm_vm_host", table_name="developer_vm")
    op.drop_column("developer_vm", "vm_host")
