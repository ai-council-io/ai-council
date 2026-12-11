"""The ``scan_worker_keys`` rows — the off-host scan workers an administrator trusts — and the
``scan_council_key`` row the gateway signs its answers to them with (ADR-237).

Shared data (ADR-230, rule 5): the table, its migration and this storage are open; what reads and
writes them over gRPC is a build's own service. Each change writes its ``audit_log`` row in the same
transaction. A key belongs to the installation, so the audit row names no company (ADR-121).

What it does not do: parse a key line, compute a fingerprint, make a key or encrypt one — the caller
hands each in, and the tables' checks refuse a key of the wrong size.
"""

from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from state_service.models import AuditLog, User
from state_service.scan_worker_key_model import ScanCouncilKey, ScanWorkerKey

_AUDITED_AS = "scan_worker_key"


class ScanWorkerKeyExistsError(Exception):
    """A live key with this fingerprint is already trusted."""

    def __init__(self, fingerprint: str) -> None:
        super().__init__(f"a scan worker key with fingerprint {fingerprint} is already trusted")
        self.fingerprint = fingerprint


def _audit(key: ScanWorkerKey, *, action: str, actor_id: str) -> AuditLog:
    return AuditLog(
        entity_type=_AUDITED_AS, entity_id=key.id, action=action, actor_id=actor_id or None,
        project_id=None, company_id=None,
        payload_before=None, payload_after={"fingerprint": key.fingerprint, "label": key.label},
    )


class ScanWorkerKeyStorage:
    """The ``scan_worker_keys`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def add_scan_worker_key(
        self, *, fingerprint: str, signing_key: bytes, sealing_key: bytes, label: str, actor_id: str,
    ) -> ScanWorkerKey:
        """Trust a key; raise :class:`ScanWorkerKeyExistsError` when its fingerprint is already live.

        One statement decides it (``ON CONFLICT DO NOTHING`` on the live-fingerprint index), so two
        administrators pasting the same line at once get one row and one refusal.
        """
        statement = (
            insert(ScanWorkerKey)
            .values(
                fingerprint=fingerprint, signing_key=signing_key, sealing_key=sealing_key,
                label=label, added_by=actor_id or None,
            )
            .on_conflict_do_nothing(
                index_elements=[ScanWorkerKey.fingerprint], index_where=ScanWorkerKey.revoked_at.is_(None),
            )
            .returning(ScanWorkerKey)
        )
        async with self._session_factory() as session:
            key = (await session.execute(statement)).scalar_one_or_none()
            if key is None:
                raise ScanWorkerKeyExistsError(fingerprint)
            session.add(_audit(key, action="add", actor_id=actor_id))
            await session.commit()
            return key

    async def list_scan_worker_keys(
        self, *, include_revoked: bool,
    ) -> list[tuple[ScanWorkerKey, User | None, User | None]]:
        """Every key, newest first, with who added it and who revoked it (None when that user is gone)."""
        adder, revoker = aliased(User), aliased(User)
        query = (
            select(ScanWorkerKey, adder, revoker)
            .outerjoin(adder, adder.id == ScanWorkerKey.added_by)
            .outerjoin(revoker, revoker.id == ScanWorkerKey.revoked_by)
            .order_by(ScanWorkerKey.added_at.desc(), ScanWorkerKey.id)
        )
        if not include_revoked:
            query = query.where(ScanWorkerKey.revoked_at.is_(None))
        async with self._session_factory() as session:
            return [(key, added, revoked) for key, added, revoked in (await session.execute(query)).all()]

    async def find_scan_worker_key(self, fingerprint: str) -> ScanWorkerKey | None:
        """The live key with this fingerprint; else the one revoked last; else None."""
        query = (
            select(ScanWorkerKey)
            .where(ScanWorkerKey.fingerprint == fingerprint)
            .order_by(ScanWorkerKey.revoked_at.desc().nulls_first())
            .limit(1)
        )
        async with self._session_factory() as session:
            return (await session.execute(query)).scalar_one_or_none()

    async def revoke_scan_worker_key(self, *, key_id: str, actor_id: str) -> tuple[ScanWorkerKey | None, bool]:
        """Stop trusting a key: ``(key, True)`` when this call revoked it, ``(key, False)`` when it was
        already revoked, ``(None, False)`` when there is no such key."""
        statement = (
            update(ScanWorkerKey)
            .where(ScanWorkerKey.id == key_id, ScanWorkerKey.revoked_at.is_(None))
            .values(revoked_at=func.now(), revoked_by=actor_id or None)
            .returning(ScanWorkerKey)
        )
        async with self._session_factory() as session:
            key = (await session.execute(statement)).scalar_one_or_none()
            if key is None:
                return await session.get(ScanWorkerKey, key_id), False
            session.add(_audit(key, action="revoke", actor_id=actor_id))
            await session.commit()
            return key, True

    async def get_council_key(self) -> ScanCouncilKey | None:
        """The installation's Council key, or None while none has been made."""
        async with self._session_factory() as session:
            return await session.get(ScanCouncilKey, 1)

    async def create_council_key(
        self, *, public_key: bytes, private_key_enc: bytes, fingerprint: str,
    ) -> tuple[ScanCouncilKey, bool]:
        """Store the Council key unless there is one: ``(key, True)`` when this call stored it,
        ``(the stored key, False)`` when another caller was first.

        One statement decides it (``ON CONFLICT DO NOTHING`` on the single row), so two callers making a
        key at once both end up with the one that was stored, and the other key is never used.
        """
        statement = (
            insert(ScanCouncilKey)
            .values(id=1, public_key=public_key, private_key_enc=private_key_enc)
            .on_conflict_do_nothing(index_elements=[ScanCouncilKey.id])
            .returning(ScanCouncilKey)
        )
        async with self._session_factory() as session:
            key = (await session.execute(statement)).scalar_one_or_none()
            if key is None:
                stored = await session.get(ScanCouncilKey, 1)
                if stored is None:  # pragma: no cover — the conflict that refused the insert is that row
                    msg = "the Council key conflicted on insert and then could not be read"
                    raise RuntimeError(msg)
                return stored, False
            session.add(AuditLog(
                entity_type="scan_council_key", entity_id="1", action="create", actor_id=None,
                project_id=None, company_id=None, payload_before=None, payload_after={"fingerprint": fingerprint},
            ))
            await session.commit()
            return key, True
