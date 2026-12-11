"""GitHub issues as a :class:`~ticketing_service.adapter.TicketAdapter` (ADR-173).

A repository's issues are one ticket source. The binding's ``project_identifier`` is the
repository's ``owner/repo`` as GitHub spells it, and a ticket's ``external_id`` is its
issue number — unique only within that repository, which is why every read takes the
repository beside the number, and why a Council project reads at most one repository's
issues (state-service refuses a second; see ``ai_council_shared.ticket_providers``).

What it does NOT read, each by decision:

* **pull requests** — the issue listing carries them and they are dropped; a pull request
  is code under review, and the review road reads it through the forge. What a pull
  request DID to an issue — closed it, referenced it — is read, from the issue's
  timeline (:mod:`ticketing_service.github.timeline`, which states its own limits);
* **the rest of the timeline** (labels, assignments, project moves) — display noise for a
  distillation that reads what was decided and what code did it;
* **attachments** — GitHub keeps images and files as links inside the markdown, and the
  API offers no attachment list to fetch; ``fetch_attachment`` answers ``None``;
* **sub-issues and linked issues** — ``relations`` stays empty;
* **comments after the thousandth** — see ``client.MAX_COMMENT_PAGES``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, ClassVar

import httpx
from ai_council_shared.content_hash import ticket_content_hash
from ai_council_shared.forge import github_web_host
from ai_council_shared.repo_link import GITHUB_LINKS, parse_repo_link

from ticketing_service.adapter import (
    STATUS_FORBIDDEN,
    STATUS_INVALID_LINK,
    STATUS_NOT_FOUND,
    STATUS_OK,
    STATUS_OTHER_INSTANCE,
    STATUS_UNAUTHORIZED,
    STATUS_UNREACHABLE,
    AttachmentBytes,
    ResolvedProject,
    Ticket,
    TicketJournalEntry,
    TicketListing,
    TicketSourceError,
    TicketSourceStatus,
    TicketSummary,
    journal_digest,
)
from ticketing_service.github.client import (
    GITHUB_PAGE_SIZE,
    MAX_LISTING_PAGES,
    GitHubApiError,
    GitHubClient,
)
from ticketing_service.github.credential import credential_shape, rejected_token_sentence
from ticketing_service.github.standing import standing
from ticketing_service.github.timeline import (
    TIMELINE_QUERY,
    TimelineUnavailable,
    timeline_entries,
    timeline_variables,
    unread_entry,
)
from ticketing_service.listing import ListedItem, ListingShape, read_listing

logger = logging.getLogger(__name__)

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_LISTING = ListingShape(page_size=GITHUB_PAGE_SIZE, max_pages=MAX_LISTING_PAGES)


class GitHubIssuesAdapter:
    """TicketAdapter over one user's GitHub token."""

    provider: ClassVar[str] = "github"
    #: 0 — the issue and its comments (ADR-173). 1 — and what closed, reopened and
    #: referenced it: the timeline read by :mod:`ticketing_service.github.timeline`
    #: (impediment 385656f0: a distillation could not tell what fixed five closed issues).
    reading_version: ClassVar[int] = 1

    def __init__(
        self, *, http: httpx.AsyncClient, base_url: str, api_key: str, account: str = "",
    ) -> None:
        # The secret signs in alone here; the account is for a tracker that asks for one.
        del account
        self._base = base_url.rstrip("/")
        self._web_host = github_web_host(self._base)
        self._client = GitHubClient(http=http, base_url=self._base, token=api_key)
        # Only the shape is kept for the refusal sentence, so it cannot repeat the token.
        self._credential = credential_shape(api_key)

    async def probe(self, project_identifier: str) -> TicketSourceStatus:
        try:
            if project_identifier:
                # The poll's own listing, narrowed to one entry: the verdict is about
                # reading THIS repository's issues, not merely about the token.
                await self._client.list_issues_page(
                    project_identifier, since=None, page=1, per_page=1,
                )
            else:
                await self._client.get_user()
        except GitHubApiError as exc:
            subject = _listing_subject(project_identifier) if project_identifier else "the token"
            return _as_status(self._refusal(exc, subject, project_identifier))
        except httpx.HTTPError as exc:
            return _as_status(self._unreachable(exc, "the token"))
        return TicketSourceStatus(STATUS_OK, True, "")

    async def list_changed(
        self,
        project_identifier: str,
        since: datetime | None,
        *,
        limit: int = 0,
    ) -> TicketListing:
        async def read_page(window: datetime | None, page: int) -> list[ListedItem]:
            raw = await self._listing_page(project_identifier, window, page)
            return [self._listed(item) for item in raw]

        return await read_listing(read_page, since=since, limit=limit, shape=_LISTING)

    async def get_ticket(self, external_id: str, project_identifier: str = "") -> Ticket | None:
        if not project_identifier:
            raise TicketSourceError(
                STATUS_INVALID_LINK,
                f"GitHub numbers issues per repository, and this request names none — "
                f"issue #{external_id} cannot be read without the repository it belongs to.",
            )
        subject = f"issue #{external_id} of {project_identifier!r}"
        try:
            raw = await self._client.get_issue(project_identifier, external_id)
            if raw is None or "pull_request" in raw:
                return None
            comments = (
                await self._client.list_comments(project_identifier, external_id)
                if raw.get("comments") else []
            )
        except GitHubApiError as exc:
            raise self._refusal(exc, subject, project_identifier) from exc
        except httpx.HTTPError as exc:
            raise self._unreachable(exc, subject) from exc
        as_of = _parse_dt(raw.get("updated_at")) or _EPOCH
        timeline = await self._timeline(project_identifier, external_id, subject, as_of)
        return self._to_ticket(raw, comments, timeline)

    async def _timeline(
        self, repo: str, number: str, subject: str, as_of: datetime,
    ) -> tuple[TicketJournalEntry, ...]:
        """What closed, reopened and referenced the issue.

        What GitHub cannot answer NOW fails the ticket, so a later sweep reads it whole; what
        it will not answer THIS TOKEN becomes a journal line saying so, because failing on it
        would hold the source's cursor on this ticket for good.
        """
        timeline_subject = f"the timeline of {subject}"
        try:
            body = await self._client.graphql(TIMELINE_QUERY, timeline_variables(repo, number))
        except GitHubApiError as exc:
            if (
                exc.status_code == 401
                or exc.status_code >= 500
                or (exc.status_code in (403, 429) and _rate_limit_pause(exc.headers))
            ):
                raise self._refusal(exc, timeline_subject, repo) from exc
            logger.info("github: %s is unreadable for this token: %s", timeline_subject, exc)
            return (unread_entry(
                f"GitHub answered HTTP {exc.status_code} to Council's GraphQL question.", as_of,
            ),)
        except httpx.HTTPError as exc:
            raise self._unreachable(exc, timeline_subject) from exc
        try:
            return timeline_entries(body, repo, as_of=as_of)
        except TimelineUnavailable as exc:
            raise TicketSourceError(
                STATUS_UNREACHABLE,
                f"GitHub at {self._web_host} could not answer for {timeline_subject} now "
                f"({exc}) — nothing to fix; the next poll retries.",
            ) from exc

    async def resolve_project(self, project_url: str) -> ResolvedProject:
        try:
            link = parse_repo_link(GITHUB_LINKS, project_url)
        except ValueError as exc:
            raise TicketSourceError(STATUS_INVALID_LINK, str(exc)) from exc
        # Decided before any request: the poll always talks to the token's GitHub, so a
        # link to another one would bind whatever this GitHub calls that name.
        if link.host and link.host != self._web_host:
            raise TicketSourceError(
                STATUS_OTHER_INSTANCE,
                f"Your GitHub token is for {self._web_host}, but this link points to "
                f"{link.host}. Paste a repository link from {self._web_host}, or change the "
                "GitHub address and token in Settings → Ticket Sources.",
            )
        subject = f"repository {link.path!r}"
        try:
            repo = await self._client.get_repo(link.path)
        except GitHubApiError as exc:
            raise self._refusal(exc, subject, link.path) from exc
        except httpx.HTTPError as exc:
            raise self._unreachable(exc, subject) from exc
        full_name = str(repo.get("full_name") or "")
        if not full_name:
            raise TicketSourceError(
                STATUS_UNREACHABLE,
                f"{self._base} answered for {subject} without a repository name — the answer "
                "did not come from the GitHub API (a proxy in front of it?).",
            )
        if repo.get("has_issues") is False:
            raise TicketSourceError(
                STATUS_NOT_FOUND,
                f"{full_name} has its issues switched off on GitHub — there are no issues to "
                "read.",
            )
        # Same door as the poll: its listing, narrowed to one entry. A repository whose
        # issues the token cannot list is refused NOW rather than on every sweep after.
        await self._listing_page(full_name, None, 1, per_page=1)
        return ResolvedProject(base_url=self._base, project_identifier=full_name)

    async def count_tickets(self, project_identifier: str, since: datetime | None) -> int | None:
        query = f"repo:{project_identifier} is:issue"
        if since is not None:
            query += f" updated:>={since.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}"
        try:
            total, incomplete = await self._client.search_issue_count(query)
        except (GitHubApiError, httpx.HTTPError) as exc:
            logger.info("github: issue count for %r unavailable: %s", project_identifier, exc)
            return None
        # An incomplete search (GitHub timed out part of it) is a smaller number, not the
        # count — reported as unknown rather than as a horizon that looks cheaper than it is.
        return None if incomplete else total

    async def fetch_attachment(self, content_url: str) -> AttachmentBytes | None:
        # GitHub has no attachment list to fetch from: files are links in the markdown.
        del content_url
        return None

    # --- failures: ONE translation of what GitHub answered ------------------

    async def _listing_page(
        self,
        project_identifier: str,
        window: datetime | None,
        page: int,
        *,
        per_page: int = GITHUB_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        # GitHub's `since` is inclusive (measured, see the client), which is the listing's
        # own contract: the cursor second is read again, and what it repeats is dropped by
        # number in `read_listing`.
        try:
            return await self._client.list_issues_page(
                project_identifier, since=window, page=page, per_page=per_page,
            )
        except GitHubApiError as exc:
            raise self._refusal(
                exc, _listing_subject(project_identifier), project_identifier,
            ) from exc
        except httpx.HTTPError as exc:
            raise self._unreachable(exc, _listing_subject(project_identifier)) from exc

    def _refusal(self, exc: GitHubApiError, subject: str, repo: str) -> TicketSourceError:
        code = exc.status_code
        if code in (403, 429):
            pause = _rate_limit_pause(exc.headers)
            if pause:
                return TicketSourceError(
                    STATUS_UNREACHABLE,
                    f"GitHub {pause} while reading {subject} — nothing to fix; the next poll "
                    "after that continues.",
                )
        if code == 401:
            # A 401 is about the credential whatever was being read, so the sentence names
            # what was saved rather than the read.
            return TicketSourceError(
                STATUS_UNAUTHORIZED, rejected_token_sentence(self._credential, self._web_host),
            )
        if code == 403:
            return TicketSourceError(
                STATUS_FORBIDDEN,
                f"GitHub denied access to {subject} (HTTP 403) — the token needs read access "
                "to the repository's issues.",
            )
        if code == 404 and repo:
            return TicketSourceError(
                STATUS_NOT_FOUND,
                f"GitHub has no repository {repo!r} that this token can see (HTTP 404) — "
                "check the link; a private repository needs a token that may read it.",
            )
        if code == 404:
            return TicketSourceError(
                STATUS_NOT_FOUND, f"GitHub at {self._web_host} has no {subject} (HTTP 404).",
            )
        if code == 410:
            return TicketSourceError(
                STATUS_NOT_FOUND,
                f"{repo or subject} has its issues switched off on GitHub (HTTP 410) — there "
                "are no issues to read.",
            )
        if code == 301:
            return TicketSourceError(
                STATUS_NOT_FOUND,
                f"GitHub says {repo or subject} has moved (HTTP 301) — it was renamed or "
                "transferred; bind it again with its current link.",
            )
        return TicketSourceError(
            STATUS_UNREACHABLE,
            f"GitHub at {self._web_host} answered HTTP {code} for {subject} — the server is "
            "failing; the next poll retries.",
        )

    def _unreachable(self, exc: httpx.HTTPError, subject: str) -> TicketSourceError:
        return TicketSourceError(
            STATUS_UNREACHABLE,
            f"Could not reach GitHub at {self._base} while reading {subject} "
            f"({str(exc) or type(exc).__name__}).",
        )

    # --- normalisation -----------------------------------------------------

    def _listed(self, raw: dict[str, Any]) -> ListedItem:
        updated = _parse_dt(raw.get("updated_at")) or _EPOCH
        summary = None if "pull_request" in raw else self._to_summary(raw, updated)
        return ListedItem(key=str(raw.get("number", "")), updated_on=updated, summary=summary)

    def _to_summary(self, raw: dict[str, Any], updated: datetime) -> TicketSummary:
        _, status, _ = _standing(raw)
        return TicketSummary(
            external_id=str(raw.get("number", "")),
            subject=str(raw.get("title", "") or ""),
            status=status,
            tracker=_kind(raw),
            # GitHub bumps `updated_at` on every comment, label and state change, so it is
            # the complete cheap signal — the same `rev:` vocabulary Redmine's listing uses.
            # The authoritative re-distill decision is the body hash from the detail fetch.
            fingerprint=f"rev:{raw.get('updated_at', '')}",
            updated_on=updated,
            web_url=str(raw.get("html_url", "") or ""),
        )

    def _to_ticket(
        self,
        raw: dict[str, Any],
        comments: list[dict[str, Any]],
        timeline: tuple[TicketJournalEntry, ...],
    ) -> Ticket:
        status_id, status, lifecycle = _standing(raw)
        subject = str(raw.get("title", "") or "")
        description = str(raw.get("body", "") or "")
        said = [
            TicketJournalEntry(
                author=_login(c.get("user")),
                notes=str(c.get("body", "") or ""),
                changes=(),
                created_on=_parse_dt(c.get("created_at")) or _EPOCH,
            )
            for c in comments
        ]
        # One history in time order. The sort is stable: at the same second a comment
        # stays before the closing it came with ("Close with comment" writes both).
        journals = tuple(sorted([*said, *timeline], key=lambda j: j.created_on))
        assignees = [_login(a) for a in raw.get("assignees") or [] if isinstance(a, dict)]
        return Ticket(
            external_id=str(raw.get("number", "")),
            tracker=_kind(raw),
            subject=subject,
            description=description,
            status=status,
            priority="",
            assignee=", ".join(a for a in assignees if a) or _login(raw.get("assignee")),
            author=_login(raw.get("user")),
            web_url=str(raw.get("html_url", "") or ""),
            created_on=_parse_dt(raw.get("created_at")),
            updated_on=_parse_dt(raw.get("updated_at")),
            journals=journals,
            # Labels are how a GitHub team files an issue (keycloak: kind/bug, area/saml) —
            # display metadata, outside the fingerprint, like Redmine's category.
            category=", ".join(
                str(label.get("name", "")) for label in raw.get("labels") or []
                if isinstance(label, dict) and label.get("name")
            ),
            status_id=status_id,
            status_is_closed=raw.get("state") == "closed",
            tracker_lifecycle=lifecycle,
            fingerprint=ticket_content_hash(
                subject=subject,
                description=description,
                status=status,
                journals=[journal_digest(j) for j in journals],
            ),
        )


def _standing(raw: dict[str, Any]) -> tuple[int, str, str]:
    return standing(str(raw.get("state") or ""), raw.get("state_reason"))


def _kind(raw: dict[str, Any]) -> str:
    """The issue type an organisation configured (Bug, Feature, …), else ``Issue``."""
    kind = raw.get("type")
    if isinstance(kind, dict) and kind.get("name"):
        return str(kind["name"])
    return "Issue"


def _login(user: object) -> str:
    return str(user.get("login", "") or "") if isinstance(user, dict) else ""


def _parse_dt(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def _listing_subject(project_identifier: str) -> str:
    return f"the issues of {project_identifier!r}"


def _rate_limit_pause(headers: httpx.Headers) -> str:
    """How GitHub said to wait, as the middle of a sentence — ``""`` if it did not."""
    if headers.get("x-ratelimit-remaining") == "0":
        reset = headers.get("x-ratelimit-reset", "")
        until = ""
        if reset.isdigit():
            until = " until " + datetime.fromtimestamp(int(reset), UTC).strftime("%H:%M UTC")
        return f"has spent this token's rate limit{until}"
    retry_after = headers.get("retry-after", "")
    if retry_after:
        return (
            f"asked Council to slow down (secondary rate limit, retry after {retry_after} s)"
        )
    return ""


def _as_status(error: TicketSourceError) -> TicketSourceStatus:
    """The probe's never-raises form of the same verdict."""
    return TicketSourceStatus(error.status, False, error.message)
