"""The ``hook_machines`` row: what one computer last told Council about its hooks install.

Its own module because ``models.py`` stands past the size limit and no file past it grows (HK-7.50,
ADR-212); it is imported back there, so ``models.HookMachine`` and the metadata stay whole.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from state_service.models import Base


class HookMachine(Base):
    """What one computer last told Council about its hooks install (HK-7.4, HK-D11).

    Keyed by the person whose key installed Council AND the computer's random id: a report writes
    only its sender's row, so an id copied from someone else's computer makes a second row of the
    sender's. Council never learns the computer's name. A report replaces every fact; only
    ``first_seen_at`` survives it.
    """

    __tablename__ = "hook_machines"

    user_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True,
    )
    machine_id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    #: The company of the key the report came under (ADR-041 phase 4.3); NULL for a legacy key.
    company_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False), nullable=True)
    platform: Mapped[str] = mapped_column(String(128), nullable=False, server_default="")
    os_name: Mapped[str] = mapped_column(String(256), nullable=False, server_default="")
    #: The installer's verdict on the hook program: its platform, or ``unavailable: <why>``.
    program: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    #: The last ``.self-update-status`` line, as the self-update wrote it.
    self_update: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    #: What does not fully work, one sentence each, as the computer's own hook says it to a person.
    #: Empty means the computer reported nothing wrong.
    problems: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default="[]")
    agents: Mapped[list[dict]] = mapped_column(JSONB, nullable=False, server_default="[]")
    council_version: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    #: When the build of the hook program that computed the report was made, ISO-8601 UTC; empty
    #: in a report from an install older than the field (HK-7.50).
    built_at: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    #: The checkout the hooks are linked to — the short commit, marked when it has uncommitted
    #: changes — or empty when the install came from an archive, which has none.
    working_copy: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    #: That checkout holds a source newer than the build: the numbers are an older program's.
    program_stale: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    reported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
