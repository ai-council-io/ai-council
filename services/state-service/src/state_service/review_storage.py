"""Merge-request review on the store: the review watermarks, the sweep's last look, the review requests (ADR-184)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import and_, delete, func, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from state_service.models import (
    REVIEW_REQUEST_CLOSURES,
    REVIEW_REQUEST_DISPATCHED,
    REVIEW_REQUEST_EXPIRED,
    Project,
    ProjectMrReviewWatermark,
    ProjectMrSweep,
    ProjectMrSweepMergeRequest,
    ProjectMrSweepRepository,
    Repository,
    ReviewRequest,
)


@dataclass(frozen=True)
class SweptRepository:
    """One repository as the MR sweep's look left it (ADR-147).

    ``state`` is a lower-cased ``MrSweepRepositoryState`` name; ``open_merge_requests``
    is None unless the forge was read, because the other states have no count.
    """

    repo_id: str
    state: str
    cause: str = ""
    open_merge_requests: int | None = None
    capped: bool = False


@dataclass(frozen=True)
class SweptMergeRequest:
    """One open merge request as the MR sweep's look left it (ADR-147).

    ``outcome`` is a lower-cased ``MrSweepOutcome`` name.
    """

    repo_id: str
    provider_mr_id: str
    outcome: str
    number: int = 0
    title: str = ""
    source_branch: str = ""
    head_sha: str = ""
    web_url: str = ""
    opened_at: datetime | None = None
    cause: str = ""


@dataclass(frozen=True)
class MrSweepSnapshot:
    """The MR sweep's last look at one project, with each merge request's watermark.

    The watermark rides beside each merge request rather than inside it: whether a
    review was EVER dispatched is the watermark's answer, and what the last look did is
    the sweep's — a look that refused a new head still shows the head reviewed before.
    """

    sweep: ProjectMrSweep
    repositories: list[ProjectMrSweepRepository]
    merge_requests: list[tuple[ProjectMrSweepMergeRequest, ProjectMrReviewWatermark | None]]


#: The ``MrSweepRepositoryState`` name of a repository whose forge answered — the only
#: state whose merge-request rows a look replaces.
SWEPT_REPOSITORY_READ = "read"


#: How long a CLOSED review request is still shown on its line (ADR-184): long enough for the
#: person who asked to come back and read why the review did or did not start.
REVIEW_REQUEST_SHOWN_FOR = timedelta(days=1)


@dataclass(frozen=True)
class SettledReviewRequest:
    """What a settle did: ``settled`` False when the line had no open request."""

    settled: bool
    request: ReviewRequest | None


@dataclass(frozen=True)
class OpenReviewRequests:
    """A bounded page of open review requests, oldest first, and how many are open in all."""

    requests: list[ReviewRequest]
    open_total: int


class ReviewStorage:
    """The review watermark, MR sweep and review request rows, over the repository's session factory."""

    _session_factory: async_sessionmaker[AsyncSession]

    async def list_mr_review_watermarks(
        self, project_id: str,
    ) -> list[ProjectMrReviewWatermark]:
        """Every head this project has already had a review dispatched for.

        Whole-project, because that is the question the sweep asks: it holds one
        tick's worth of open merge requests in memory and compares them all. A
        per-MR read would be one round trip per merge request for an answer the
        composite key's leading column already groups.

        An empty list means no review has been dispatched for this project — NOT
        that the sweep has never run. Those are different facts and this table
        answers only the first; a sweep that looked and found nothing writes
        nothing here, deliberately.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                select(ProjectMrReviewWatermark).where(
                    ProjectMrReviewWatermark.project_id == project_id,
                ),
            )
            return list(result.scalars().all())

    async def stamp_mr_review_dispatched(
        self,
        *,
        project_id: str,
        repo_id: str,
        provider_mr_id: str,
        reviewed_head_sha: str,
        review_run_id: str = "",
    ) -> ProjectMrReviewWatermark:
        """Record that a review WAS dispatched for this head. Never before it was.

        Named for the event rather than for the column (`set_watermark` would read
        as something a caller may do whenever it likes) because the order is the
        entire protection:

            dispatch, then stamp   a crash between them re-dispatches on the next
                                   tick — wasteful, self-correcting, safe
            stamp, then dispatch   this head is NEVER reviewed, silently, for as
                                   long as it stays the head

        The same asymmetry `RunReview` turns on when it reads the overlay
        watermark BEFORE the rules, and the task sweep when it signals before
        stamping `mr_state`.

        An empty `reviewed_head_sha` is refused: a dispatch names a head, so an
        empty one is a caller that lost the value rather than a review of nothing,
        and storing it would make the next tick believe this MR is up to date.
        """
        if not reviewed_head_sha.strip():
            msg = (
                "a review dispatch names the head it judged; an empty "
                "reviewed_head_sha would make the next sweep skip this merge "
                "request as already reviewed"
            )
            raise ValueError(msg)

        from sqlalchemy.dialects.postgresql import insert

        values = {
            "project_id": project_id,
            "repo_id": repo_id,
            "provider_mr_id": provider_mr_id,
            "reviewed_head_sha": reviewed_head_sha,
            "review_run_id": review_run_id,
            "dispatched_at": datetime.now(UTC),
        }
        async with self._session_factory() as session:
            stmt = (
                insert(ProjectMrReviewWatermark)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=["project_id", "repo_id", "provider_mr_id"],
                    set_={
                        "reviewed_head_sha": values["reviewed_head_sha"],
                        "review_run_id": values["review_run_id"],
                        "dispatched_at": values["dispatched_at"],
                    },
                )
                .returning(ProjectMrReviewWatermark)
            )
            result = await session.execute(stmt)
            await session.commit()
            return result.scalars().one()

    async def record_mr_sweep(
        self,
        *,
        project_id: str,
        interval_seconds: int,
        failure: str,
        repositories: Sequence[SweptRepository],
        merge_requests: Sequence[SweptMergeRequest],
    ) -> bool:
        """Replace what the MR sweep last saw of this project with what it sees now (ADR-147).

        **What it does NOT do: forget a repository it could not read.** Only repositories
        this look READ get their merge-request rows replaced; an unreadable one keeps the
        rows of the last look that could read it, with that look's time, because "we could
        not ask" is not "there are none". A repository this look did not reach at all — the
        pass stopped first — keeps its row too; ``failure`` on the project row says why.

        One transaction, so a reader never sees a project row from this look beside
        repository rows from the last. Idempotent by construction: every write REPLACES,
        so the sweep's retry after a lost acknowledgement lands the same state again
        rather than a second copy — the answer the retry rule accepts without a key.

        A repository id the project no longer holds (removed mid-tick) is skipped rather
        than refused: the look was right when it was taken, and failing the whole record
        over one vanished repository would lose everything else it saw. Returns False when
        the project itself is gone, following ``set_project_mr_watch``.
        """
        async with self._session_factory() as session:
            present = await session.execute(select(Project.id).where(Project.id == project_id))
            if present.scalar_one_or_none() is None:
                return False
            held = set(
                (
                    await session.execute(
                        select(Repository.id).where(Repository.project_id == project_id),
                    )
                ).scalars(),
            )
            now = datetime.now(UTC)
            await session.execute(
                pg_insert(ProjectMrSweep)
                .values(
                    project_id=project_id, swept_at=now,
                    interval_seconds=interval_seconds, failure=failure,
                )
                .on_conflict_do_update(
                    index_elements=["project_id"],
                    set_={
                        "swept_at": now,
                        "interval_seconds": interval_seconds,
                        "failure": failure,
                    },
                ),
            )
            reached = [r for r in repositories if r.repo_id in held]
            for repo in reached:
                values = {
                    "state": repo.state,
                    "cause": repo.cause,
                    "open_merge_requests": (
                        repo.open_merge_requests
                        if repo.state == SWEPT_REPOSITORY_READ else None
                    ),
                    "capped": repo.capped,
                    "observed_at": now,
                }
                await session.execute(
                    pg_insert(ProjectMrSweepRepository)
                    .values(project_id=project_id, repo_id=repo.repo_id, **values)
                    .on_conflict_do_update(
                        index_elements=["project_id", "repo_id"], set_=values,
                    ),
                )
            read = {r.repo_id for r in reached if r.state == SWEPT_REPOSITORY_READ}
            if read:
                await session.execute(
                    delete(ProjectMrSweepMergeRequest).where(
                        ProjectMrSweepMergeRequest.project_id == project_id,
                        ProjectMrSweepMergeRequest.repo_id.in_(read),
                    ),
                )
                # Keyed, so a merge request listed twice lands once instead of
                # failing the whole look on the primary key.
                rows = {
                    (mr.repo_id, mr.provider_mr_id): mr
                    for mr in merge_requests if mr.repo_id in read
                }
                session.add_all(
                    ProjectMrSweepMergeRequest(
                        project_id=project_id,
                        repo_id=mr.repo_id,
                        provider_mr_id=mr.provider_mr_id,
                        number=mr.number,
                        title=mr.title,
                        source_branch=mr.source_branch,
                        head_sha=mr.head_sha,
                        web_url=mr.web_url,
                        opened_at=mr.opened_at,
                        outcome=mr.outcome,
                        cause=mr.cause,
                        observed_at=now,
                    )
                    for mr in rows.values()
                )
            await session.commit()
        return True

    async def get_mr_sweep(self, project_id: str) -> MrSweepSnapshot | None:
        """The MR sweep's last look at this project, or None when it never looked.

        None and "a look that found nothing open" are different answers, and the review
        page has to tell them apart — hence no zeroed snapshot for a project nobody swept.
        Each merge request comes with its watermark row (or None), read in the same
        session so the two describe one moment.
        """
        async with self._session_factory() as session:
            sweep = await session.get(ProjectMrSweep, project_id)
            if sweep is None:
                return None
            repositories = list(
                (
                    await session.execute(
                        select(ProjectMrSweepRepository)
                        .where(ProjectMrSweepRepository.project_id == project_id)
                        .order_by(ProjectMrSweepRepository.repo_id),
                    )
                ).scalars(),
            )
            watermark = ProjectMrReviewWatermark
            joined = await session.execute(
                select(ProjectMrSweepMergeRequest, watermark)
                .outerjoin(
                    watermark,
                    and_(
                        watermark.project_id == ProjectMrSweepMergeRequest.project_id,
                        watermark.repo_id == ProjectMrSweepMergeRequest.repo_id,
                        watermark.provider_mr_id == ProjectMrSweepMergeRequest.provider_mr_id,
                    ),
                )
                .where(ProjectMrSweepMergeRequest.project_id == project_id)
                .order_by(
                    ProjectMrSweepMergeRequest.repo_id,
                    ProjectMrSweepMergeRequest.number.desc(),
                ),
            )
            return MrSweepSnapshot(
                sweep=sweep,
                repositories=repositories,
                merge_requests=[(mr, mark) for mr, mark in joined.all()],
            )

    async def record_review_request(
        self,
        *,
        project_id: str,
        repo_id: str,
        branch: str,
        requested_by: str,
        last_answer: str = "",
        last_reason: str = "",
    ) -> ReviewRequest:
        """Open a person's request to review this line, or refresh the one already open (ADR-184).

        One statement against the partial unique index, so two presses at once cannot open two
        requests: the second one refreshes the first. A press after the line's request closed
        opens a new row — the closed ones are the record of what happened to each ask.

        An empty ``requested_by`` is refused: an ask nobody made is not a request, and the sweep,
        which asks for itself, has its own record (the watermark).
        """
        if not requested_by.strip():
            msg = "a review request names the person who asked; requested_by is empty"
            raise ValueError(msg)
        if not branch.strip():
            msg = "a review request names the line to review; branch is empty"
            raise ValueError(msg)
        now = datetime.now(UTC)
        async with self._session_factory() as session:
            stmt = (
                pg_insert(ReviewRequest)
                .values(
                    id=str(uuid4()), project_id=project_id, repo_id=repo_id, branch=branch,
                    requested_by=requested_by, requested_at=now,
                    last_answer=last_answer, last_reason=last_reason,
                )
                .on_conflict_do_update(
                    index_elements=["project_id", "repo_id", "branch"],
                    index_where=text("closed_at IS NULL"),
                    set_={
                        "requested_by": requested_by,
                        "requested_at": now,
                        "last_answer": last_answer,
                        "last_reason": last_reason,
                    },
                )
                .returning(ReviewRequest)
            )
            row = (await session.execute(stmt)).scalars().one()
            await session.commit()
            return row

    async def settle_review_request(
        self,
        *,
        project_id: str,
        repo_id: str,
        branch: str,
        close_as: str | None,
        run_id: str = "",
        last_answer: str = "",
        last_reason: str = "",
        tried_at: int = 0,
    ) -> SettledReviewRequest:
        """Close this line's OPEN request, or note an attempt and keep it open.

        ``close_as`` ``None``: an ask that did not start a run yet — the attempt is counted, the
        refusal kept. ``dispatched`` needs the run it started; ``refused`` and ``expired`` carry
        their reason. An ``expired`` close is not an attempt: nobody was asked.

        ``tried_at`` (unix seconds, 0 = now) is the attempt's key. The sweep's settle is retried
        by Temporal; one retried after its acknowledgement was lost arrives with the same key and
        finds the attempt already counted, so ``attempts`` says how often the line was asked, not
        how often a write was repeated.

        A line with no open request settles nothing and says so (``settled`` False): the sweep
        and a person's press can both reach one request, and the second one to arrive finds it
        closed — which is the answer, not an error.
        """
        if close_as is not None and close_as not in REVIEW_REQUEST_CLOSURES:
            msg = f"a review request closes as one of {REVIEW_REQUEST_CLOSURES}, not {close_as!r}"
            raise ValueError(msg)
        if close_as == REVIEW_REQUEST_DISPATCHED and not run_id.strip():
            msg = "a review request closed as dispatched names the run it started; run_id is empty"
            raise ValueError(msg)
        now = datetime.now(UTC)
        tried = datetime.fromtimestamp(tried_at, UTC) if tried_at > 0 else now
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(ReviewRequest)
                    .where(
                        ReviewRequest.project_id == project_id,
                        ReviewRequest.repo_id == repo_id,
                        ReviewRequest.branch == branch,
                        ReviewRequest.closed_at.is_(None),
                    )
                    .with_for_update(),
                )
            ).scalar_one_or_none()
            if row is None:
                return SettledReviewRequest(settled=False, request=None)
            if close_as != REVIEW_REQUEST_EXPIRED and row.last_tried_at != tried:
                row.attempts += 1
                row.last_tried_at = tried
            if last_answer or last_reason:
                row.last_answer = last_answer
                row.last_reason = last_reason
            if close_as is not None:
                row.closed_at = now
                row.closed_because = close_as
                row.run_id = run_id
            await session.commit()
            return SettledReviewRequest(settled=True, request=row)

    async def list_open_review_requests(
        self, *, project_id: str, limit: int,
    ) -> OpenReviewRequests:
        """The open requests, oldest first, at most ``limit`` — and how many are open in all.

        Empty ``project_id`` is every project: the sweep's question, one tick for the whole
        install. The total rides beside the page so a tick that took ``limit`` of them can say
        how many wait for the next one.
        """
        if limit <= 0:
            msg = f"the open review requests are listed in bounded pages; limit is {limit}"
            raise ValueError(msg)
        open_ones: list[ColumnElement[bool]] = [ReviewRequest.closed_at.is_(None)]
        if project_id:
            open_ones.append(ReviewRequest.project_id == project_id)
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(ReviewRequest)
                    .where(*open_ones)
                    .order_by(ReviewRequest.requested_at.asc(), ReviewRequest.id.asc())
                    .limit(limit),
                )
            ).scalars().all()
            total = (
                await session.execute(
                    select(func.count()).select_from(ReviewRequest).where(*open_ones),
                )
            ).scalar_one()
            return OpenReviewRequests(requests=list(rows), open_total=int(total))

    async def get_review_request(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> ReviewRequest | None:
        """This line's open request, else the one closed most recently within a day, else None.

        None means nobody asked for this line lately — the page then shows nothing about an ask.
        A closed one is shown for a day so that "your review did not start, and here is why"
        reaches the person who asked even after the page that asked is gone.
        """
        line = (
            ReviewRequest.project_id == project_id,
            ReviewRequest.repo_id == repo_id,
            ReviewRequest.branch == branch,
        )
        async with self._session_factory() as session:
            open_row = (
                await session.execute(
                    select(ReviewRequest).where(*line, ReviewRequest.closed_at.is_(None)),
                )
            ).scalar_one_or_none()
            if open_row is not None:
                return open_row
            return (
                await session.execute(
                    select(ReviewRequest)
                    .where(
                        *line,
                        ReviewRequest.closed_at >= datetime.now(UTC) - REVIEW_REQUEST_SHOWN_FOR,
                    )
                    .order_by(ReviewRequest.closed_at.desc())
                    .limit(1),
                )
            ).scalar_one_or_none()
