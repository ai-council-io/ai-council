"""The ``repositories`` rows (ADR-046), and the pure row builder shared with ``create_project``."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import joinedload

from state_service.models import (
    Project,
    Repository,
)
from state_service.poll_backoff import next_poll_delay
from state_service.repo_slug import dedupe_repo_name, slugify_repo_name

logger = logging.getLogger(__name__)


#: The project's repository settings render this verbatim; a forge answering a
#: refusal with a whole HTML page would otherwise put it in a column a human reads.
_POLL_ERROR_MAX_CHARS = 2000


def _build_repository(
    *,
    project_id: str,
    project_name: str,
    existing_names: set[str],
    name: str = "",
    description: str = "",
    provider: str = "",
    canonical_url: str = "",
    provider_repo_id: str = "",
    default_branch: str = "",
    local_path: str = "",
) -> Repository:
    """Construct an unsaved :class:`Repository` from a caller's spec (ADR-046).

    Pure — no session, no IO — so the two insertion paths (``create_project``
    materialising a project's repositories inside its transaction, and
    ``add_repository`` appending to a live project) share one set of rules
    for slug derivation, in-project name dedupe, and ``local://`` URL
    synthesis. ``existing_names`` is the set of names already taken in the
    project; the caller extends it between calls when adding several at once.
    """
    repo_id = str(uuid4())
    effective_provider = provider or "local"
    slug_source = name or canonical_url or local_path
    slug = dedupe_repo_name(
        slugify_repo_name(slug_source, fallback=project_name),
        existing_names,
    )
    return Repository(
        id=repo_id,
        project_id=project_id,
        name=slug,
        description=description or "",
        provider=effective_provider,
        canonical_url=canonical_url or f"local://{repo_id}",
        provider_repo_id=provider_repo_id or None,
        default_branch=default_branch or "main",
        local_path=(local_path or None) if effective_provider == "local" else None,
    )


class CodeRepositoryStorage:
    """The ``repositories`` rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def upsert_first_repo_forge_identity(
        self,
        project_id: str,
        *,
        provider: str,
        canonical_url: str,
        provider_repo_id: str,
        default_branch: str,
    ) -> None:
        """Stamp a forge identity onto the project's first repository (M8.1).

        The forge-link flow historically wrote the identity onto the
        PROJECT columns; the repository row is the source of truth now.
        Updates the first repo when one exists (its name is immutable),
        otherwise creates one with a slug derived from the URL.
        """
        async with self._session_factory() as session:
            first = (
                await session.execute(
                    select(Repository)
                    .where(Repository.project_id == project_id)
                    .order_by(Repository.created_at.asc(), Repository.id.asc())
                    .limit(1)
                    .with_for_update(),
                )
            ).scalar_one_or_none()
            if first is not None:
                first.provider = provider
                first.canonical_url = canonical_url
                first.provider_repo_id = provider_repo_id or None
                if default_branch:
                    first.default_branch = default_branch
                first.local_path = None
                await session.commit()
                return
            name = slugify_repo_name(
                canonical_url.rstrip("/").rsplit("/", 1)[-1]
                .removesuffix(".git"),
            )
            session.add(Repository(
                id=str(uuid4()),
                project_id=project_id,
                name=name or "repo",
                provider=provider,
                canonical_url=canonical_url,
                provider_repo_id=provider_repo_id or None,
                default_branch=default_branch or None,
            ))
            await session.commit()

    async def add_repository(
        self,
        project_id: str,
        *,
        name: str = "",
        description: str = "",
        provider: str = "",
        canonical_url: str = "",
        provider_repo_id: str = "",
        default_branch: str = "",
        local_path: str = "",
    ) -> Repository | None:
        """Add a repository to a project (ADR-046).

        Derives the directory-name slug when ``name`` is empty and dedupes
        it within the project (``-2``/``-3``…). Synthesises a
        ``local://<repo_id>`` canonical URL for local repos created without
        one. Mirrors the first repository into the legacy project columns.

        Returns:
            The created Repository, or None when the project does not exist.
            Raises IntegrityError on a globally duplicate ``canonical_url``
            (servicer maps it to ALREADY_EXISTS).
        """
        async with self._session_factory() as session:
            project = (
                await session.execute(
                    select(Project).where(Project.id == project_id),
                )
            ).scalar_one_or_none()
            if project is None:
                return None
            existing_names = set(
                (
                    await session.execute(
                        select(Repository.name).where(
                            Repository.project_id == project_id,
                        ),
                    )
                ).scalars(),
            )
            repo = _build_repository(
                project_id=project_id,
                project_name=project.name or "",
                existing_names=existing_names,
                name=name,
                description=description,
                provider=provider,
                canonical_url=canonical_url,
                provider_repo_id=provider_repo_id,
                default_branch=default_branch,
                local_path=local_path,
            )
            session.add(repo)
            await session.flush()
            await session.commit()
            await session.refresh(repo)
            logger.info(
                "Repository added: project=%s name=%s url=%s",
                project_id, repo.name, repo.canonical_url,
            )
            return repo

    async def get_repository_by_canonical_url(
        self, canonical_url: str,
    ) -> Repository | None:
        """Find the repository holding ``canonical_url`` (globally unique).

        Exists so a rejected add/create can name the project that already
        owns the URL instead of stopping at "already exists" — the constraint
        is global, so the blocking project is frequently one the caller
        cannot see from where they are standing.
        """
        if not canonical_url:
            return None
        async with self._session_factory() as session:
            return (
                await session.execute(
                    select(Repository)
                    .options(joinedload(Repository.project))
                    .where(Repository.canonical_url == canonical_url),
                )
            ).scalar_one_or_none()

    async def update_repository(
        self,
        repository_id: str,
        *,
        description: str | None = None,
        default_branch: str | None = None,
    ) -> Repository | None:
        """Update mutable repository fields (``None`` = leave unchanged).

        ``name``/``canonical_url`` are immutable by design (ADR-046):
        renaming re-keys every path-bearing FQN; the flow is remove + add.
        """
        async with self._session_factory() as session:
            repo = (
                await session.execute(
                    select(Repository).where(Repository.id == repository_id),
                )
            ).scalar_one_or_none()
            if repo is None:
                return None
            if description is not None:
                repo.description = description
            if default_branch is not None:
                repo.default_branch = default_branch
            await session.flush()
            await session.commit()
            await session.refresh(repo)
            return repo

    async def remove_repository(self, repository_id: str) -> bool:
        """Delete a repository; returns False when it did not exist."""
        async with self._session_factory() as session:
            repo = (
                await session.execute(
                    select(Repository).where(Repository.id == repository_id),
                )
            ).scalar_one_or_none()
            if repo is None:
                return False
            project_id = repo.project_id
            await session.delete(repo)
            await session.flush()
            await session.commit()
            logger.info(
                "Repository removed: project=%s name=%s", project_id, repo.name,
            )
            return True

    async def list_repositories(self, project_id: str) -> Sequence[Repository]:
        """List a project's repositories ordered by creation time."""
        async with self._session_factory() as session:
            result = await session.execute(
                select(Repository)
                .where(Repository.project_id == project_id)
                .order_by(Repository.created_at.asc(), Repository.id.asc()),
            )
            return result.scalars().all()

    async def set_repository_last_polled_sha(
        self, repository_id: str, sha: str,
    ) -> bool:
        """Advance the per-repo commit-poll watermark (ADR-046).

        Returns True when a row was updated; False when the repository was
        not found (benign race with removal, mirrors the project-level RPC).
        """
        async with self._session_factory() as session:
            result = await session.execute(
                update(Repository)
                .where(Repository.id == repository_id)
                .values(last_polled_sha=sha),
            )
            await session.commit()
            # Same ignore as the other rowcount usages in this file (see line ~268).
        return bool(result.rowcount)  # type: ignore[attr-defined]

    async def record_repository_poll_outcome(
        self, repository_id: str, *, reached: bool, reason: str = "",
    ) -> tuple[bool, int, datetime | None]:
        """Advance or clear a repository's commit-poll backoff.

        Returns ``(updated, consecutive_failures, next_poll_at)``. ``updated`` is
        False when the repository was not found — the benign race with removal
        that every other per-repo write here reports the same way.

        ``reached`` is about the FORGE ANSWERING, not about it having news: a poll
        that learned there are no new commits succeeded, and resetting on it is
        the whole point. Conflating the two would leave a healthy but quiet
        repository backing off to a daily poll.

        Read-modify-write under ``FOR UPDATE`` rather than one arithmetic UPDATE:
        the delay is a function of the new counter
        (:func:`state_service.poll_backoff.next_poll_delay`), and expressing that
        curve in SQL would be a second implementation of the policy — the one
        thing this design exists to prevent.
        """
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(Repository)
                    .where(Repository.id == repository_id)
                    .with_for_update(),
                )
            ).scalar_one_or_none()
            if row is None:
                return False, 0, None

            if reached:
                failures, next_at, last_error = 0, None, ""
            else:
                failures = (row.poll_consecutive_failures or 0) + 1
                next_at = datetime.now(UTC) + next_poll_delay(failures)
                # The fallback text for the same reason `unreachable_reason` has
                # one: `str(TimeoutError())` is empty, and an empty error reads
                # as "no error" on the settings page this is written for.
                last_error = (reason or "poll failed")[:_POLL_ERROR_MAX_CHARS]

            row.poll_consecutive_failures = failures
            row.poll_next_at = next_at
            row.poll_last_error = last_error
            await session.commit()
        return True, failures, next_at

    async def set_repository_last_batch_sha(
        self, repository_id: str, sha: str,
    ) -> bool:
        """Advance the per-repo nightly-batch watermark (ADR-046)."""
        async with self._session_factory() as session:
            result = await session.execute(
                update(Repository)
                .where(Repository.id == repository_id)
                .values(last_batch_sha=sha),
            )
            await session.commit()
            return bool(result.rowcount)  # type: ignore[attr-defined]

    async def set_project_last_polled_sha(
        self, project_id: str, sha: str,
    ) -> bool:
        """Advance the commit-poll watermark for a project (T1.8.a).

        Args:
            project_id: project UUID
            sha: new watermark (caller is responsible for non-empty + length)

        Returns:
            True when a row was updated; False when the project was not
            found (the caller — orchestrator sweep workflow — treats this
            as a benign race with project deletion rather than an error).
        """
        # M8.1.b: the project-level watermark column is gone — the
        # project-scoped RPC advances the FIRST repository's watermark so
        # legacy single-repo callers keep their semantics.
        async with self._session_factory() as session:
            first = (
                await session.execute(
                    select(Repository.id)
                    .where(Repository.project_id == project_id)
                    .order_by(Repository.created_at.asc(), Repository.id.asc())
                    .limit(1),
                )
            ).scalar_one_or_none()
            if first is None:
                return False
            result = await session.execute(
                update(Repository)
                .where(Repository.id == first)
                .values(last_polled_sha=sha),
            )
            await session.commit()
            # UPDATE returns CursorResult; pyright narrows to base Result.
            return result.rowcount > 0  # type: ignore[attr-defined]
