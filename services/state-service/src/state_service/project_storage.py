"""The writers and readers of ``projects`` rows: create (whole or not at all), read, list, settings."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from state_service.code_repository_storage import _build_repository
from state_service.models import (
    Project,
)
from state_service.project_purge_kinds import PURGE_DELETE

logger = logging.getLogger(__name__)


class ProjectStorage:
    """The ``projects`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def create_project(self, **kwargs: Any) -> Project:  # noqa: ANN401 — passthrough to SQLAlchemy model fields
        """Create a project together with its repositories, atomically.

        Args:
            **kwargs: project fields, plus either a ``repos`` list of
                repository specs or the legacy scalar identity fields
                (``repository_url`` / ``canonical_url`` / ``provider`` /
                ``provider_project_id`` / ``default_branch``) that a single
                repository is derived from. Neither → a code-less project.

        Returns:
            The created Project. With repositories, re-read so the
            ``repositories`` relationship is loaded and the row is
            response-ready.

        Raises:
            IntegrityError: a repository violates a constraint — most often
                ``uq_repositories_canonical_url``, which is global (ADR-046:
                a repository belongs to exactly one project). NOTHING is
                persisted in that case, project row included; the servicer
                classifies it into ALREADY_EXISTS.
        """
        repo_specs: list[dict[str, str]] | None = kwargs.pop("repos", None)
        # ADR-046 (M8.1.b): the repo-identity columns are GONE from the
        # projects table — pop the legacy scalar fields before the model
        # constructor; they only feed the single-repo derivation below.
        legacy_url = str(kwargs.pop("repository_url", "") or "")
        legacy_canonical = str(kwargs.pop("canonical_url", "") or "")
        legacy_provider = str(kwargs.pop("provider", "") or "local")
        legacy_repo_id = str(kwargs.pop("provider_project_id", "") or "")
        legacy_branch = str(kwargs.pop("default_branch", "") or "")
        # ADR-046: materialise repository rows. Explicit ``repos`` specs win;
        # otherwise a single repository is derived from the legacy scalar
        # fields so every pre-M1.4 caller (which always passes a path or a
        # canonical URL) keeps producing a 1-repo project. Neither present →
        # a code-less project (0 repositories) — valid by design.
        if not repo_specs and (legacy_url or legacy_canonical):
            repo_specs = [{
                "provider": legacy_provider,
                "canonical_url": (
                    legacy_canonical if legacy_provider != "local" else ""
                ),
                "provider_repo_id": legacy_repo_id,
                "default_branch": legacy_branch,
                "local_path": legacy_url if legacy_provider == "local" else "",
            }]
        # A project and its repositories are ONE unit of work. The repo rows
        # carry constraints the caller cannot pre-check (``canonical_url`` is
        # globally unique), so any of them may reject the whole create — and
        # a project that outlives its own failed creation is worse than no
        # project: it looks created, lists as created, and then analyses into
        # an instant "no_repositories" completion with nothing to show. One
        # session, one commit; the ``async with`` rolls everything back on the
        # way out if a constraint fires.
        async with self._session_factory() as session:
            if kwargs.get("id") is None:
                kwargs["id"] = str(uuid4())
            project = Project(**kwargs)
            session.add(project)
            # Land the project row so the repositories' FK resolves, without
            # ending the transaction.
            await session.flush()
            taken_names: set[str] = set()
            for spec in repo_specs or []:
                repo = _build_repository(
                    project_id=project.id,
                    project_name=project.name or "",
                    existing_names=taken_names,
                    name=spec.get("name", ""),
                    description=spec.get("description", ""),
                    provider=spec.get("provider", ""),
                    canonical_url=spec.get("canonical_url", ""),
                    provider_repo_id=spec.get("provider_repo_id", ""),
                    default_branch=spec.get("default_branch", ""),
                    local_path=spec.get("local_path", ""),
                )
                taken_names.add(repo.name)
                session.add(repo)
            # Flush BEFORE the commit so a constraint violation surfaces as a
            # plain IntegrityError the servicer can classify, rather than as a
            # commit-time failure.
            await session.flush()
            await session.commit()
            await session.refresh(project)
            logger.info(
                "Project created: id=%s, name=%s, repositories=%d",
                project.id, project.name, len(repo_specs or []),
            )
        if repo_specs:
            # Re-read with the repositories relationship eagerly loaded (and
            # the legacy columns freshly mirrored) so the returned row is
            # response-ready without a second caller-side query.
            reloaded = await self.get_project(project.id)
            if reloaded is not None:
                return reloaded
        return project

    async def get_project(self, project_id: str) -> Project | None:
        """Get a project by ID.

        Args:
            project_id: project UUID

        Returns:
            Project or None if not found
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(Project)
                .options(selectinload(Project.repositories))
                .where(Project.id == project_id)
            )
            return result.scalar_one_or_none()

    async def list_projects(
        self,
        owner_id: str | None = None,
        company_id: str | None = None,
        offset: int = 0,
        limit: int = 50,
        *,
        include_deleting: bool = False,
    ) -> Sequence[Project]:
        """Get a paginated list of projects.

        Args:
            owner_id: optional filter by owner
            company_id: tenant filter (ADR-041). ``None`` means no company
                scoping and, since ADR-065, can only come from a scope whose
                ``all_companies`` was set on purpose; a UUID restricts the
                result to that company's projects.
            offset: pagination offset
            limit: maximum number of records
            include_deleting: also return projects whose deletion is under way
                (ADR-180). Off, a project stops being listed the moment its
                deletion is asked for, so no sweep starts work on it.

        Returns:
            List of projects
        """
        async with self._session_factory() as session:
            stmt = (
                select(Project)
                .options(selectinload(Project.repositories))
                .order_by(Project.created_at.desc())
            )
            stmt = stmt.where(*self._project_filters(owner_id, company_id, include_deleting))
            stmt = stmt.offset(offset).limit(limit)
            result = await session.execute(stmt)
            return result.scalars().all()

    async def count_listed_projects(
        self,
        owner_id: str | None = None,
        company_id: str | None = None,
        *,
        include_deleting: bool = False,
    ) -> int:
        """How many projects `list_projects` would page through with the same filters.

        The listing used to report the length of the PAGE as its total, so a
        reader paging by `total` stopped after the first page.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(func.count())
                .select_from(Project)
                .where(*self._project_filters(owner_id, company_id, include_deleting)),
            )
            return int(result.scalar_one())

    @staticmethod
    def _project_filters(
        owner_id: str | None, company_id: str | None, include_deleting: bool,
    ) -> list[Any]:
        filters: list[Any] = []
        if owner_id:
            filters.append(Project.owner_id == owner_id)
        if company_id is not None:
            filters.append(Project.company_id == company_id)
        if not include_deleting:
            filters.append(
                or_(Project.purge_kind.is_(None), Project.purge_kind != PURGE_DELETE),
            )
        return filters

    async def update_project(self, project_id: str, **kwargs: Any) -> Project | None:  # noqa: ANN401 — passthrough to SQLAlchemy model fields
        """Update a project.

        Args:
            project_id: project UUID
            **kwargs: fields to update

        Returns:
            Updated project or None
        """
        async with self._session_factory() as session:
            await session.execute(
                update(Project).where(Project.id == project_id).values(**kwargs)
            )
            await session.commit()
            result = await session.execute(
                select(Project).where(Project.id == project_id)
            )
            return result.scalar_one_or_none()

    async def delete_project(self, project_id: str) -> bool:
        """Delete a project and its associated data.

        Args:
            project_id: project UUID

        Returns:
            True if the project was deleted
        """
        async with self._session_factory() as session:
            result = await session.execute(
                delete(Project).where(Project.id == project_id)
            )
            await session.commit()
            deleted = result.rowcount > 0  # type: ignore[attr-defined]
            if deleted:
                logger.info("Project deleted: id=%s", project_id)
            return deleted

    async def update_project_forge_identity(
        self, project_id: str, updates: dict[str, Any],
    ) -> Project | None:
        """Apply an atomic forge-identity migration (T2.4).

        Returns the refreshed Project row on success, ``None`` when no row
        matched. Integrity errors propagate so the servicer can translate
        UNIQUE-violation into ``ALREADY_EXISTS``.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Project).where(Project.id == project_id).values(**updates),
            )
            await session.commit()
            # UPDATE returns CursorResult, pyright narrows to base Result.
            if result.rowcount == 0:  # type: ignore[attr-defined]
                return None
            refreshed = await session.execute(
                select(Project).where(Project.id == project_id),
            )
            return refreshed.scalar_one_or_none()

    async def update_project_settings(
        self, project_id: str, patch: dict[str, Any],
    ) -> Project | None:
        """Top-level-merge ``patch`` into a project's ``settings`` JSONB (ADR-035).

        Read-modify-write under a row lock so a concurrent section edit can't
        clobber a sibling section: ``settings = {**existing, **patch}``. The
        merge is shallow by design (sub-keys are replaced wholesale per
        section) — see ADR-035. Returns the refreshed row, or ``None`` when no
        project matched.
        """
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(Project).where(Project.id == project_id).with_for_update(),
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            row.settings = {**(row.settings or {}), **patch}
            await session.commit()
            await session.refresh(row)
            return row

    async def set_project_mr_watch(
        self, project_id: str, *, enabled: bool,
    ) -> tuple[bool, datetime | None]:
        """Start or stop watching a project's merge requests (review Step 6).

        The MOMENT is stamped HERE, never accepted from the caller. A
        caller-supplied timestamp could be backdated, and backdating is exactly
        how enabling stops being cheap: the sweep's window would reopen over
        merge requests that were already there — the hundred-reviews case the
        watermark exists to prevent.

        Returns ``(updated, enabled_at)``. ``updated`` is False when no project
        matched, which is NOT an error, following `set_project_last_polled_sha`:
        a caller acting on a project deleted underneath it should move on.

        Re-enabling an already-watched project MOVES the watermark forward, and
        that is the honest reading of the action: the person asked to start
        watching now. Leaving the old moment would make a second click silently
        mean something different from the first.
        """
        stamp = datetime.now(UTC) if enabled else None
        async with self._session_factory() as session:
            result = await session.execute(
                update(Project)
                .where(Project.id == project_id)
                .values(mr_watch_enabled_at=stamp),
            )
            await session.commit()
            # Same ignore as the eight other rowcount sites in this file:
            # SQLAlchemy types `execute` as `Result[Any]`, and only the
            # `CursorResult` an UPDATE actually returns carries `rowcount`.
            return bool(result.rowcount), stamp  # type: ignore[attr-defined]

    async def list_projects_for_mr_watch(self) -> list[Project]:
        """Every project whose merge requests somebody asked to have reviewed.

        Cross-user by construction, which is why this is its own method rather
        than an argument on a user-scoped listing — the split `ListTasksForPoll`
        made against `ListTasks`, for the same reason: the user scope on the
        ordinary listing is a safety gate, and widening it so a sweep can read
        everything weakens that gate everywhere it is relied on.

        Repositories are loaded eagerly. The sweep asks the forge per repository
        and cannot lazy-load outside this session; a caller handed a project with
        an unloaded collection would raise where it is least expected.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(Project)
                .where(Project.mr_watch_enabled_at.is_not(None))
                .options(selectinload(Project.repositories))
                .order_by(Project.mr_watch_enabled_at.asc(), Project.id.asc()),
            )
            return list(result.scalars().all())

    async def set_project_last_batch_sha(
        self, project_id: str, sha: str,
    ) -> bool:
        """Advance the nightly-batch dedup watermark for a project (T11.3.b).

        Stamps ``last_batch_sha`` + ``last_batch_at = now()`` together so the
        sweep can both dedup (SHA compare) and surface "last batched at …".
        Called only after a successful batch run (write-after-success
        high-watermark — a failed batch leaves the old value so the next
        nightly retries).

        Args:
            project_id: project UUID
            sha: analysed head SHA (caller ensures non-empty + length)

        Returns:
            True when a row was updated; False when the project was not found
            (the caller's best-effort stamp treats this as a benign race with
            project deletion rather than an error).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Project)
                .where(Project.id == project_id)
                .values(last_batch_sha=sha, last_batch_at=func.now())
            )
            await session.commit()
            # See set_project_last_polled_sha for the rowcount type-ignore note.
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_project_languages(
        self, project_id: str, languages: list[str],
    ) -> bool:
        """Overwrite a project's detected languages (ADR-040).

        Forge-origin projects are created with an empty ``languages`` list — the
        creator does not yet know the languages. The analysis workflow detects
        them from the cloned tree and calls this so language-dependent routing
        (chiefly the scan-service flavor: ``cli`` vs ``dotnet``) and the UI see
        the project's real languages. Idempotent: re-writing the same set is a
        benign no-op.

        Args:
            project_id: project UUID
            languages: lower-case detected language names (caller ensures the
                list is non-empty so this never wipes a populated column)

        Returns:
            True when a row was updated; False when the project was not found
            (the caller's best-effort detection step treats this as a benign
            race with project deletion rather than an error).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Project)
                .where(Project.id == project_id)
                .values(languages=languages, updated_at=func.now())
            )
            await session.commit()
            # See set_project_last_polled_sha for the rowcount type-ignore note.
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def set_project_local_clone_path(
        self, project_id: str, local_clone_path: str,
    ) -> bool:
        """Persist the Council-side clone path for a project (T2.5.a).

        Args:
            project_id: project UUID
            local_clone_path: absolute filesystem path on the Council host
                (caller is responsible for non-empty + length validation)

        Returns:
            True when a row was updated; False when the project was not
            found (the caller — orchestrator clone activity — treats this
            as a benign race with project deletion rather than an error).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Project)
                .where(Project.id == project_id)
                .values(local_clone_path=local_clone_path),
            )
            await session.commit()
            return result.rowcount > 0  # type: ignore[attr-defined]

    async def count_projects(self, company_id: str) -> int:
        """Count a company's projects (ADR-042 project-limit enforcement).

        Keyed by ``company_id`` so one company's quota never affects another.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(func.count())
                .select_from(Project)
                .where(Project.company_id == company_id),
            )
            return int(result.scalar_one())
