"""End-to-end tests for the GitHub issues adapter (ADR-173, ADR-174).

The only mocked boundary is the GitHub REST API: ``httpx.MockTransport`` over a scripted
repository that answers the way GitHub was MEASURED to answer — the issue listing carries
pull requests, ``since`` keeps what was updated at or after it (2026-09-28: the issue updated
at ``since``'s own second came back, the one a second earlier did not come back at ``+1 s``),
pages are numbered, a spent rate limit is a 403 with ``x-ratelimit-remaining: 0``. Client,
listing bounds, normalisation and the ``ticket_content_hash`` fingerprint run for real.

Measured shape the scale cases follow (2026-09-28, ``GET /search/issues?q=repo:keycloak/
keycloak+is:issue`` and ``is:pr``): keycloak/keycloak holds 20 544 issues and 26 112 pull
requests in ONE listing — more than half of what the listing returns is not a ticket.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from ai_council_shared.content_hash import ticket_content_hash
from ticketing_service.adapter import (
    STATUS_FORBIDDEN,
    STATUS_INVALID_LINK,
    STATUS_NOT_FOUND,
    STATUS_OK,
    STATUS_OTHER_INSTANCE,
    STATUS_UNAUTHORIZED,
    STATUS_UNREACHABLE,
    TicketSourceError,
)
from ticketing_service.github.adapter import GitHubIssuesAdapter
from ticketing_service.github.client import GITHUB_PAGE_SIZE, MAX_LISTING_PAGES

BASE = "https://api.github.com"
TOKEN = "github_pat_SECRET"
REPO = "keycloak/keycloak"
T0 = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)

Handler = Callable[[httpx.Request], httpx.Response]


def _at(seconds: int) -> str:
    return (T0 + timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _issue(number: int, updated: int = 0, **over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "number": number,
        "title": f"Issue {number}",
        "body": f"Body of {number}",
        "state": "open",
        "state_reason": None,
        "labels": [{"name": "kind/bug"}, {"name": "area/saml"}],
        "assignee": {"login": "alice"},
        "assignees": [{"login": "alice"}],
        "user": {"login": "reporter"},
        "html_url": f"https://github.com/{REPO}/issues/{number}",
        "created_at": _at(-3600),
        "updated_at": _at(updated),
        "closed_at": None,
        "comments": 0,
    }
    raw.update(over)
    return raw


def _pr(number: int, updated: int = 0) -> dict[str, Any]:
    return _issue(number, updated, pull_request={"url": f"{BASE}/repos/{REPO}/pulls/{number}"})


#: GitHub's GraphQL answer for an issue nothing closed, reopened or referenced — what the
#: scripted repository says to the timeline question unless a test routes ``/graphql``
#: itself (``test_what_closed_an_issue_reaches_its_journal.py`` reads the timeline).
NO_TIMELINE = {"data": {"repository": {"issue": {
    "closings": {"totalCount": 0, "nodes": []},
    "references": {"totalCount": 0, "nodes": []},
}}}}


class ScriptedRepo:
    """The issue listing of one repository, served as GitHub serves it.

    ``since`` keeps what was updated at or after it (measured, see the module), pages
    are ``page``/``per_page``, order is ``updated`` ascending. ``requests`` records every
    request the adapter made, so a test can say what it did NOT ask for; ``served`` every
    listing page it was given. The timeline question (``POST /graphql``) is answered with
    :data:`NO_TIMELINE`.
    """

    def __init__(self, items: list[dict[str, Any]], **routes: Handler) -> None:
        self.items = sorted(items, key=lambda i: (i["updated_at"], i["number"]))
        self.routes = routes
        self.requests: list[httpx.Request] = []
        self.served: list[list[dict[str, Any]]] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        for suffix, handler in self.routes.items():
            if req.url.path.endswith(suffix):
                return handler(req)
        if req.url.path == f"/repos/{REPO}/issues":
            return self._listing(req)
        if req.url.path == "/graphql":
            return httpx.Response(200, json=NO_TIMELINE)
        return httpx.Response(404, json={"message": "Not Found"})

    def _listing(self, req: httpx.Request) -> httpx.Response:
        params = req.url.params
        items = self.items
        if "since" in params:
            since = params["since"]
            items = [i for i in items if i["updated_at"] >= since]
        per_page = int(params.get("per_page", "30"))
        page = int(params.get("page", "1"))
        served = items[(page - 1) * per_page: page * per_page]
        self.served.append(served)
        return httpx.Response(200, json=served)

    def listing_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == f"/repos/{REPO}/issues"]


def make_adapter(
    handler: Handler, *, token: str = TOKEN, base_url: str = BASE,
) -> GitHubIssuesAdapter:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GitHubIssuesAdapter(http=http, base_url=base_url, api_key=token)


# ---------------------------------------------------------------------------
# the listing
# ---------------------------------------------------------------------------


class TestListing:
    async def test_asks_with_the_token_for_every_state_oldest_update_first(self) -> None:
        repo = ScriptedRepo([_issue(1)])
        await make_adapter(repo).list_changed(REPO, None)
        (req,) = repo.listing_requests()
        assert req.headers["Authorization"] == f"Bearer {TOKEN}"
        assert req.headers["Accept"] == "application/vnd.github+json"
        assert req.headers["X-GitHub-Api-Version"]
        assert req.url.params["state"] == "all"  # closed issues are tickets too
        assert (req.url.params["sort"], req.url.params["direction"]) == ("updated", "asc")
        assert req.url.params["per_page"] == str(GITHUB_PAGE_SIZE)
        assert "since" not in req.url.params

    async def test_pull_requests_are_not_tickets(self) -> None:
        repo = ScriptedRepo([_issue(1, 1), _pr(2, 2), _issue(3, 3), _pr(4, 4)])
        listing = await make_adapter(repo).list_changed(REPO, None)
        assert [t.external_id for t in listing.tickets] == ["1", "3"]

    async def test_a_ticket_updated_on_the_cursor_second_is_listed_again(self) -> None:
        # The cursor is inclusive: a ticket that failed on the cursor second must come back
        # on the next sweep, so the listing asks from exactly that second.
        repo = ScriptedRepo([_issue(1, 0), _issue(2, 5)])
        listing = await make_adapter(repo).list_changed(REPO, T0)
        assert [t.external_id for t in listing.tickets] == ["1", "2"]

    async def test_the_listing_is_read_to_the_end_window_by_window(self) -> None:
        repo = ScriptedRepo([_issue(n, n) for n in range(1, 251)])
        listing = await make_adapter(repo).list_changed(REPO, None)
        assert [t.external_id for t in listing.tickets] == [str(n) for n in range(1, 251)]
        # Each next window starts on the second of the last item read, not at a page
        # number: an issue updated mid-listing moves to the END, and with page numbers
        # every item after it would shift left and one would fall between two pages.
        assert [r.url.params.get("since") for r in repo.listing_requests()] == [
            None, _at(100), _at(199),
        ]

    async def test_an_issue_updated_mid_listing_does_not_push_another_out(self) -> None:
        items = [_issue(n, n) for n in range(1, 201)]
        repo = ScriptedRepo(items)
        adapter = make_adapter(repo)
        original = repo._listing

        def mutating(req: httpx.Request) -> httpx.Response:
            answer = original(req)
            if len(repo.served) == 1:
                # After the first page: #5 is commented on, so it now sorts last.
                moved = next(i for i in repo.items if i["number"] == 5)
                moved["updated_at"] = _at(10_000)
                repo.items.sort(key=lambda i: (i["updated_at"], i["number"]))
            return answer

        repo._listing = mutating  # type: ignore[method-assign]
        listing = await adapter.list_changed(REPO, None)
        assert {t.external_id for t in listing.tickets} == {str(n) for n in range(1, 201)}

    async def test_a_summary_carries_the_cheap_change_marker_and_the_browser_link(self) -> None:
        repo = ScriptedRepo([_issue(7, 42, state="closed", state_reason="not_planned")])
        (summary,) = (await make_adapter(repo).list_changed(REPO, None)).tickets
        assert summary.fingerprint == f"rev:{_at(42)}"
        assert summary.updated_on == T0 + timedelta(seconds=42)
        assert summary.web_url == f"https://github.com/{REPO}/issues/7"
        assert summary.status == "Closed as not planned"


class TestTheListingIsBounded:
    async def test_the_limit_stops_the_listing_and_keeps_the_last_seconds_group_whole(
        self,
    ) -> None:
        repo = ScriptedRepo([
            _issue(1, 1), _issue(2, 2), _issue(3, 3), _issue(4, 3), _issue(5, 3), _issue(6, 4),
        ])
        listing = await make_adapter(repo).list_changed(REPO, None, limit=3)
        # #4 and #5 share #3's second: cutting there would leave the cursor on a second
        # whose tickets were never all read.
        assert [t.external_id for t in listing.tickets] == ["1", "2", "3", "4", "5"]
        assert listing.scanned_through == T0 + timedelta(seconds=3)

    async def test_tickets_on_the_cursor_second_do_not_count(self) -> None:
        # Four tickets sit on the cursor second. Were they counted, a limit of 2 would
        # stop inside them on every sweep and the cursor would never leave that second.
        repo = ScriptedRepo([
            _issue(1, 0), _issue(2, 0), _issue(3, 0), _issue(4, 0), _issue(5, 1), _issue(6, 2),
            _issue(7, 3),
        ])
        listing = await make_adapter(repo).list_changed(REPO, T0, limit=2)
        assert [t.external_id for t in listing.tickets] == ["1", "2", "3", "4", "5", "6"]

    async def test_no_limit_reads_everything(self) -> None:
        repo = ScriptedRepo([_issue(n, n) for n in range(1, 6)])
        listing = await make_adapter(repo).list_changed(REPO, None, limit=0)
        assert len(listing.tickets) == 5

    async def test_a_run_of_pull_requests_moves_the_scan_without_a_ticket(self) -> None:
        repo = ScriptedRepo([_pr(1, 1), _pr(2, 2), _pr(3, 3)])
        listing = await make_adapter(repo).list_changed(REPO, None, limit=10)
        assert listing.tickets == []
        assert listing.scanned_through == T0 + timedelta(seconds=3)

    async def test_the_scan_stops_where_the_listing_stopped(self) -> None:
        # Pull request #2 was fetched on the same page but lies beyond the stop: the scan
        # must not claim it, or a later ticket on its second would be skipped.
        repo = ScriptedRepo([_issue(1, 1), _pr(2, 2), _issue(3, 3)])
        listing = await make_adapter(repo).list_changed(REPO, None, limit=1)
        assert [t.external_id for t in listing.tickets] == ["1"]
        assert listing.scanned_through == T0 + timedelta(seconds=1)

    async def test_an_empty_listing_scanned_nothing(self) -> None:
        listing = await make_adapter(ScriptedRepo([])).list_changed(REPO, None, limit=10)
        assert (listing.tickets, listing.scanned_through) == ([], None)

    async def test_the_page_budget_bounds_a_listing_of_pull_requests(self) -> None:
        # Ten times the pages the budget allows, and not one ticket among them — a bot
        # relabelling every pull request looks like this.
        count = GITHUB_PAGE_SIZE * MAX_LISTING_PAGES * 10
        repo = ScriptedRepo([_pr(n, n) for n in range(1, count + 1)])
        listing = await make_adapter(repo).list_changed(REPO, None, limit=200)
        assert len(repo.listing_requests()) == MAX_LISTING_PAGES
        assert listing.tickets == []
        # The scan reached exactly as far as the last page it was given.
        assert listing.scanned_through == datetime.fromisoformat(
            repo.served[-1][-1]["updated_at"].replace("Z", "+00:00"),
        )


class TestListingRefusals:
    @pytest.mark.parametrize(
        ("code", "headers", "expected", "phrase"),
        [
            (401, {}, STATUS_UNAUTHORIZED, "token"),
            (403, {}, STATUS_FORBIDDEN, REPO),
            (404, {}, STATUS_NOT_FOUND, REPO),
            (410, {}, STATUS_NOT_FOUND, "issues"),
            (500, {}, STATUS_UNREACHABLE, "500"),
            (301, {"location": f"{BASE}/repositories/1/issues"}, STATUS_NOT_FOUND, "moved"),
        ],
    )
    async def test_each_answer_is_classified_with_a_sentence(
        self, code: int, headers: dict[str, str], expected: str, phrase: str,
    ) -> None:
        adapter = make_adapter(lambda req: httpx.Response(code, headers=headers, json={}))
        with pytest.raises(TicketSourceError) as exc:
            await adapter.list_changed(REPO, None)
        assert exc.value.status == expected
        assert phrase in exc.value.message

    @pytest.mark.parametrize("code", [403, 429])
    async def test_a_spent_rate_limit_is_a_pause_not_a_refusal(self, code: int) -> None:
        reset = int((T0 + timedelta(minutes=17)).timestamp())
        adapter = make_adapter(lambda req: httpx.Response(
            code, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
            json={"message": "API rate limit exceeded"},
        ))
        with pytest.raises(TicketSourceError) as exc:
            await adapter.list_changed(REPO, None)
        assert exc.value.status == STATUS_UNREACHABLE  # not FORBIDDEN: nothing to fix
        assert "rate limit" in exc.value.message
        assert "12:17" in exc.value.message  # when it lifts, in UTC

    async def test_a_secondary_rate_limit_says_when_to_come_back(self) -> None:
        adapter = make_adapter(lambda req: httpx.Response(
            403, headers={"retry-after": "60"}, json={"message": "secondary rate limit"},
        ))
        with pytest.raises(TicketSourceError) as exc:
            await adapter.list_changed(REPO, None)
        assert exc.value.status == STATUS_UNREACHABLE
        assert "60" in exc.value.message

    async def test_a_transport_failure_is_unreachable(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("dns boom")

        with pytest.raises(TicketSourceError) as exc:
            await make_adapter(handler).list_changed(REPO, None)
        assert exc.value.status == STATUS_UNREACHABLE


# ---------------------------------------------------------------------------
# one ticket
# ---------------------------------------------------------------------------


def _comment(n: int) -> dict[str, Any]:
    return {"user": {"login": f"c{n}"}, "body": f"comment {n}", "created_at": _at(n)}


class TestGetTicket:
    async def test_an_issue_and_every_comment_are_one_ticket(self) -> None:
        comments = [_comment(n) for n in range(1, 151)]

        def comments_page(req: httpx.Request) -> httpx.Response:
            page = int(req.url.params.get("page", "1"))
            per_page = int(req.url.params["per_page"])
            return httpx.Response(200, json=comments[(page - 1) * per_page: page * per_page])

        repo = ScriptedRepo([], **{
            "/issues/7": lambda req: httpx.Response(200, json=_issue(7, 9, comments=150)),
            "/issues/7/comments": comments_page,
        })
        ticket = await make_adapter(repo).get_ticket("7", REPO)
        assert ticket is not None
        assert ticket.external_id == "7"
        assert [j.notes for j in ticket.journals][:2] == ["comment 1", "comment 2"]
        assert len(ticket.journals) == 150
        assert ticket.journals[0].author == "c1"
        assert ticket.author == "reporter"
        assert ticket.assignee == "alice"
        assert ticket.category == "kind/bug, area/saml"
        assert ticket.web_url == f"https://github.com/{REPO}/issues/7"
        assert ticket.attachments == ()
        assert ticket.fingerprint == ticket_content_hash(
            subject="Issue 7", description="Body of 7", status="Open",
            journals=[f"comment {n}|" for n in range(1, 151)],
        )

    async def test_an_issue_without_comments_is_the_issue_and_its_timeline(self) -> None:
        repo = ScriptedRepo([], **{
            "/issues/7": lambda req: httpx.Response(200, json=_issue(7, comments=0)),
        })
        ticket = await make_adapter(repo).get_ticket("7", REPO)
        assert ticket is not None and ticket.journals == ()
        # No comment page is asked for an issue GitHub counts none on.
        assert [r.url.path for r in repo.requests] == [f"/repos/{REPO}/issues/7", "/graphql"]

    @pytest.mark.parametrize(
        ("state", "reason", "status", "status_id", "closed", "lifecycle"),
        [
            ("open", None, "Open", 1, False, "open"),
            ("open", "reopened", "Open", 1, False, "open"),
            ("closed", "completed", "Closed", 2, True, "done"),
            ("closed", "not_planned", "Closed as not planned", 3, True, "rejected"),
            ("closed", "duplicate", "Closed as duplicate", 4, True, "rejected"),
            # Closed with no reason given: the tracker says only "closed", and the
            # lifecycle stays silent rather than guessing "done".
            ("closed", None, "Closed", 5, True, ""),
        ],
    )
    async def test_where_a_ticket_stands_is_the_trackers_own_word(
        self, state: str, reason: str | None, status: str, status_id: int, closed: bool,
        lifecycle: str,
    ) -> None:
        repo = ScriptedRepo([], **{
            "/issues/7": lambda req: httpx.Response(
                200, json=_issue(7, state=state, state_reason=reason),
            ),
        })
        ticket = await make_adapter(repo).get_ticket("7", REPO)
        assert ticket is not None
        assert (ticket.status, ticket.status_id, ticket.status_is_closed,
                ticket.tracker_lifecycle) == (status, status_id, closed, lifecycle)

    @pytest.mark.parametrize("code", [404, 410])
    async def test_a_gone_issue_is_none(self, code: int) -> None:
        repo = ScriptedRepo([], **{"/issues/7": lambda req: httpx.Response(code, json={})})
        assert await make_adapter(repo).get_ticket("7", REPO) is None

    async def test_a_pull_request_number_is_not_a_ticket(self) -> None:
        repo = ScriptedRepo([], **{"/issues/7": lambda req: httpx.Response(200, json=_pr(7))})
        assert await make_adapter(repo).get_ticket("7", REPO) is None

    async def test_a_number_without_its_repository_is_refused_before_any_request(self) -> None:
        repo = ScriptedRepo([])
        with pytest.raises(TicketSourceError) as exc:
            await make_adapter(repo).get_ticket("7", "")
        assert exc.value.status == STATUS_INVALID_LINK
        assert repo.requests == []

    async def test_a_new_comment_moves_the_fingerprint_and_a_label_does_not(self) -> None:
        async def fingerprint(issue: dict[str, Any], comments: list[dict[str, Any]]) -> str:
            repo = ScriptedRepo([], **{
                "/issues/7": lambda req: httpx.Response(200, json=issue),
                "/issues/7/comments": lambda req: httpx.Response(
                    200, json=comments if req.url.params.get("page", "1") == "1" else [],
                ),
            })
            ticket = await make_adapter(repo).get_ticket("7", REPO)
            assert ticket is not None
            return ticket.fingerprint

        base = await fingerprint(_issue(7, comments=1), [_comment(1)])
        relabelled = await fingerprint(
            _issue(7, comments=1, labels=[{"name": "kind/feature"}]), [_comment(1)],
        )
        commented = await fingerprint(_issue(7, comments=2), [_comment(1), _comment(2)])
        assert relabelled == base
        assert commented != base


# ---------------------------------------------------------------------------
# binding by link, probing, counting
# ---------------------------------------------------------------------------


def _repo_answer(full_name: str = REPO, **over: Any) -> Handler:
    body = {"full_name": full_name, "has_issues": True, "private": False, **over}
    return lambda req: httpx.Response(200, json=body)


class TestResolveProject:
    async def test_any_page_of_the_repository_names_it_as_github_does(self) -> None:
        repo = ScriptedRepo([_issue(1)], **{f"/repos/{'Keycloak/Keycloak'}": _repo_answer()})
        resolved = await make_adapter(repo).resolve_project(
            "https://github.com/Keycloak/Keycloak/issues/123",
        )
        assert (resolved.base_url, resolved.project_identifier) == (BASE, REPO)
        # The same door as the poll: its listing, narrowed to one item.
        (door,) = repo.listing_requests()
        assert door.url.params["per_page"] == "1"

    async def test_a_bare_owner_repo_resolves(self) -> None:
        repo = ScriptedRepo([_issue(1)], **{f"/repos/{REPO}": _repo_answer()})
        resolved = await make_adapter(repo).resolve_project(REPO)
        assert resolved.project_identifier == REPO

    async def test_a_link_to_another_github_is_refused_before_any_request(self) -> None:
        repo = ScriptedRepo([])
        with pytest.raises(TicketSourceError) as exc:
            await make_adapter(repo).resolve_project("https://ghe.corp.example/keycloak/keycloak")
        assert exc.value.status == STATUS_OTHER_INSTANCE
        assert "github.com" in exc.value.message
        assert repo.requests == []

    async def test_a_link_naming_no_repository_is_invalid(self) -> None:
        with pytest.raises(TicketSourceError) as exc:
            await make_adapter(ScriptedRepo([])).resolve_project("https://github.com/keycloak")
        assert exc.value.status == STATUS_INVALID_LINK

    async def test_a_repository_with_issues_switched_off_is_refused(self) -> None:
        repo = ScriptedRepo([], **{f"/repos/{REPO}": _repo_answer(has_issues=False)})
        with pytest.raises(TicketSourceError) as exc:
            await make_adapter(repo).resolve_project(f"https://github.com/{REPO}")
        assert exc.value.status == STATUS_NOT_FOUND
        assert "issues" in exc.value.message

    async def test_a_repository_the_token_cannot_see_is_not_found(self) -> None:
        with pytest.raises(TicketSourceError) as exc:
            await make_adapter(ScriptedRepo([])).resolve_project("https://github.com/acme/secret")
        assert exc.value.status == STATUS_NOT_FOUND
        assert "acme/secret" in exc.value.message


class TestProbe:
    async def test_with_a_repository_it_is_the_polls_own_listing(self) -> None:
        repo = ScriptedRepo([_issue(1)])
        status = await make_adapter(repo).probe(REPO)
        assert (status.status, status.operational) == (STATUS_OK, True)
        assert repo.listing_requests()[0].url.params["per_page"] == "1"

    async def test_without_one_it_asks_whether_the_token_is_valid(self) -> None:
        repo = ScriptedRepo([], **{"/user": lambda req: httpx.Response(200, json={"login": "me"})})
        status = await make_adapter(repo).probe("")
        assert status.status == STATUS_OK
        assert [r.url.path for r in repo.requests] == ["/user"]

    async def test_a_bad_token_never_raises(self) -> None:
        status = await make_adapter(lambda req: httpx.Response(401, json={})).probe(REPO)
        assert (status.status, status.operational) == (STATUS_UNAUTHORIZED, False)
        assert status.message


# Measured 2026-09-28: the value saved as the GitHub token was the GitHub App's client secret —
# 40 hex characters from the page an admin had just been on. GitHub answered 401, and the
# page said "rejected the token (HTTP 401) while reading the token — update the token": true,
# and no help to someone who believed they HAD saved the token. What was saved has a shape
# GitHub documents (its token prefixes), and on a 401 that shape is the diagnosis.
_BAD_CREDENTIALS = httpx.Response(401, json={"message": "Bad credentials"})
_TOKEN_PAGE = "https://github.com/settings/personal-access-tokens/new"


class TestARejectedTokenIsNamedByWhatWasSaved:
    async def test_an_app_client_secret_is_called_one(self) -> None:
        secret = "0123456789abcdef0123456789abcdef392f72fb"
        status = await make_adapter(lambda req: _BAD_CREDENTIALS, token=secret).probe("")
        assert status.status == STATUS_UNAUTHORIZED
        assert "client secret" in status.message
        assert "github_pat_" in status.message  # what a personal access token looks like
        assert _TOKEN_PAGE in status.message  # where to make one
        assert secret not in status.message
        assert "392f72fb" not in status.message  # not even the tail a person could quote

    async def test_a_personal_access_token_is_called_expired_or_revoked(self) -> None:
        status = await make_adapter(lambda req: _BAD_CREDENTIALS).probe("")
        assert status.status == STATUS_UNAUTHORIZED
        assert "personal access token" in status.message
        assert "expired or" in status.message
        assert "client secret" not in status.message
        assert _TOKEN_PAGE in status.message
        assert TOKEN not in status.message

    @pytest.mark.parametrize(("token", "named"), [
        ("gho_" + "a" * 36, "OAuth"),
        ("ghs_" + "a" * 36, "installation"),
        ("not-a-github-token", "does not look like a GitHub token"),
    ])
    async def test_other_shapes_are_named_too(self, token: str, named: str) -> None:
        status = await make_adapter(lambda req: _BAD_CREDENTIALS, token=token).probe("")
        assert named in status.message
        assert "github_pat_" in status.message
        assert token not in status.message

    async def test_the_sentence_does_not_read_the_token_as_its_own_subject(self) -> None:
        status = await make_adapter(lambda req: _BAD_CREDENTIALS).probe("")
        assert "while reading the token" not in status.message

    async def test_a_poll_refused_mid_listing_says_the_same(self) -> None:
        secret = "0123456789abcdef0123456789abcdef392f72fb"
        adapter = make_adapter(lambda req: _BAD_CREDENTIALS, token=secret)
        with pytest.raises(TicketSourceError) as exc:
            await adapter.list_changed(REPO, None)
        assert exc.value.status == STATUS_UNAUTHORIZED
        assert "client secret" in exc.value.message

    async def test_github_enterprise_points_at_its_own_token_page(self) -> None:
        status = await make_adapter(
            lambda req: _BAD_CREDENTIALS, base_url="https://ghe.example.com/api/v3",
        ).probe("")
        assert "https://ghe.example.com/settings/personal-access-tokens/new" in status.message
        assert "github.com/settings" not in status.message


class TestCountTickets:
    async def test_a_horizon_is_counted_by_the_trackers_search(self) -> None:
        seen: list[httpx.Request] = []

        def search(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={"total_count": 1177, "incomplete_results": False})

        repo = ScriptedRepo([], **{"/search/issues": search})
        count = await make_adapter(repo).count_tickets(REPO, T0)
        assert count == 1177
        query = seen[0].url.params["q"]
        assert f"repo:{REPO}" in query
        assert "is:issue" in query
        assert "updated:>=2026-09-01T12:00:00Z" in query

    async def test_the_whole_history_is_counted_without_a_date(self) -> None:
        seen: list[str] = []

        def search(req: httpx.Request) -> httpx.Response:
            seen.append(req.url.params["q"])
            return httpx.Response(200, json={"total_count": 20544, "incomplete_results": False})

        repo = ScriptedRepo([], **{"/search/issues": search})
        assert await make_adapter(repo).count_tickets(REPO, None) == 20544
        assert "updated:" not in seen[0]

    @pytest.mark.parametrize("answer", [
        httpx.Response(403, json={}),
        httpx.Response(422, json={}),
        httpx.Response(200, json={"total_count": 5, "incomplete_results": True}),
    ])
    async def test_a_count_the_search_could_not_give_is_unknown_not_zero(
        self, answer: httpx.Response,
    ) -> None:
        repo = ScriptedRepo([], **{"/search/issues": lambda req: answer})
        assert await make_adapter(repo).count_tickets(REPO, T0) is None


async def test_github_serves_no_attachments_through_its_api() -> None:
    repo = ScriptedRepo([])
    assert await make_adapter(repo).fetch_attachment(f"{BASE}/anything") is None
    assert repo.requests == []
