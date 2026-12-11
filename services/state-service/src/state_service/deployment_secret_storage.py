"""A project's deployment secrets, each delete written with its audit row."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from state_service.audit_storage import AuditStorage
from state_service.models import (
    ProjectDeploymentSecret,
)


class DeploymentSecretStorage(AuditStorage):
    """The ``project_deployment_secret`` rows; a delete goes through ``AuditStorage._delete_audited``."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def list_project_deployment_secrets(
        self, project_id: str,
    ) -> Sequence[ProjectDeploymentSecret]:
        """Every deployment secret registered for a project, ciphertext included.

        Ordered so the caller renders a stable list: files first (they have
        paths and are what people usually forget), then variables, each
        alphabetically.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ProjectDeploymentSecret)
                .where(ProjectDeploymentSecret.project_id == project_id)
                .order_by(
                    ProjectDeploymentSecret.kind.desc(),
                    ProjectDeploymentSecret.name.asc(),
                ),
            )
            return list(result.scalars().all())

    async def upsert_project_deployment_secret(
        self,
        *,
        project_id: str,
        kind: str,
        name: str,
        target_path: str,
        description: str,
        value_enc: bytes | None,
    ) -> ProjectDeploymentSecret | None:
        """Insert or update one deployment secret.

        ``value_enc=None`` updates the metadata (path / description) WITHOUT
        touching the ciphertext — that is how the agent records a path it has
        proved without ever holding the value. Returns ``None`` when a
        metadata-only update targets a row that does not exist.
        """
        async with self._session_factory() as session:
            if value_enc is None:
                result = await session.execute(
                    update(ProjectDeploymentSecret)
                    .where(
                        ProjectDeploymentSecret.project_id == project_id,
                        ProjectDeploymentSecret.kind == kind,
                        ProjectDeploymentSecret.name == name,
                    )
                    .values(target_path=target_path, description=description)
                    .returning(ProjectDeploymentSecret),
                )
                row = result.scalar_one_or_none()
                await session.commit()
                return row
            stmt = (
                pg_insert(ProjectDeploymentSecret)
                .values(
                    project_id=project_id,
                    kind=kind,
                    name=name,
                    target_path=target_path,
                    description=description,
                    value_enc=value_enc,
                )
                .on_conflict_do_update(
                    index_elements=[
                        ProjectDeploymentSecret.project_id,
                        ProjectDeploymentSecret.kind,
                        ProjectDeploymentSecret.name,
                    ],
                    set_={
                        "target_path": target_path,
                        "description": description,
                        "value_enc": value_enc,
                    },
                )
                .returning(ProjectDeploymentSecret)
            )
            result = await session.execute(stmt)
            row = result.scalar_one()
            await session.commit()
            return row

    async def delete_project_deployment_secret(
        self, *, project_id: str, kind: str, name: str,
    ) -> bool:
        """Remove one deployment secret. True when a row was actually deleted. Audited."""
        return await self._delete_audited(
            stmt=select(ProjectDeploymentSecret).where(
                ProjectDeploymentSecret.project_id == project_id,
                ProjectDeploymentSecret.kind == kind,
                ProjectDeploymentSecret.name == name,
            ),
            entity_type="deployment_secret",
            entity_id=f"{project_id}:{kind}:{name}",
            actor_id=None,
            project_id=project_id,
            redact=lambda row: {
                "kind": row.kind,
                "name": row.name,
                "target_path": row.target_path,
                "has_value": bool(row.value_enc),
            },
        )
