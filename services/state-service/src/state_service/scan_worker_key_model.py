"""The ``scan_worker_keys`` and ``scan_council_key`` tables (ADR-237), in a module of their own:
``models.py`` stands past the size
limits and may not grow (RF-D3). It shares ``models.Base``, so it is part of the same metadata
wherever the repository is imported.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, LargeBinary, SmallInteger, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from state_service.models import Base


class ScanWorkerKey(Base):
    """The public half of an off-host scan worker's key pair, trusted by an administrator (ADR-237).

    The worker makes the pair itself and prints one line carrying both public keys: ``signing_key``
    (Ed25519) checks its requests, ``sealing_key`` (X25519) is what the gateway seals secrets to.
    Belongs to the installation, not to a company: the workers serve the installation's scans.
    Revoking keeps the row; only one row per ``fingerprint`` may be live (``revoked_at`` NULL).
    """

    __tablename__ = "scan_worker_keys"
    __table_args__ = (
        CheckConstraint("octet_length(signing_key) = 32", name="ck_scan_worker_keys_signing_key_size"),
        CheckConstraint("octet_length(sealing_key) = 32", name="ck_scan_worker_keys_sealing_key_size"),
        Index(
            "uq_scan_worker_keys_live_fingerprint", "fingerprint",
            unique=True, postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True, default=lambda: str(uuid4()))
    #: ``SHA256:<base64>`` of the two keys, the form the worker prints beside its line.
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    signing_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    sealing_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    added_by: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    added_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    revoked_by: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="SET NULL"), nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScanCouncilKey(Base):
    """The key api-gateway signs its answers to scan workers with (ADR-237): one per installation.

    Made once, by the first caller that finds none; never replaced, because every worker remembers
    its public half on first contact and refuses answers signed by any other. ``private_key_enc`` is
    the private seed under the ``system_config`` cipher.
    """

    __tablename__ = "scan_council_key"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_scan_council_key_single_row"),
        CheckConstraint("octet_length(public_key) = 32", name="ck_scan_council_key_public_key_size"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1)
    public_key: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    private_key_enc: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
