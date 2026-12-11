"""What closed, reopened and referenced a GitHub issue reaches its journal (ADR-173).

2026-09-28, impediment 385656f0: a distillation agent could not tell whether keycloak #52553,
#52557, #52560, #52868 and #52074 were resolved by a merged pull request — "all five tickets'
change-history (journals) came back empty". The adapter read comments only; none of the five
had one. GitHub's GraphQL timeline, measured the same evening with the stored token
(``rateLimit.cost`` 1 per issue):

* #52074 was closed by pull request #52077, reopened, and closed again by #52316 — both named
  by ``ClosedEvent.closer``, with their files;
* #52868 was closed by hand (``closer: null``) and then referenced by four commits, one of
  them in a fork (``isCrossRepository: true``);
* #52553 was closed by hand and referenced by nothing.

The bodies below are those answers, trimmed to what each test needs. The only mocked boundary
is GitHub's HTTP API; the client, the reading and the fingerprint run for real.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from ai_council_shared.content_hash import ticket_content_hash
from ticketing_service.adapter import (
    STATUS_UNAUTHORIZED,
    STATUS_UNREACHABLE,
    TicketSourceError,
    journal_digest,
)
from ticketing_service.github.adapter import GitHubIssuesAdapter
from ticketing_service.github.client import graphql_url
from ticketing_service.github.timeline import (
    CLOSER_FILES_READ,
    CLOSINGS_READ,
    READER,
    REFERENCES_READ,
    TIMELINE_QUERY,
    TimelineUnavailable,
    timeline_entries,
)

BASE = "https://api.github.com"
REPO = "keycloak/keycloak"


# ---------------------------------------------------------------------------
# GitHub's answers, as measured
# ---------------------------------------------------------------------------


def _pr_closer(number: int, title: str, merge_oid: str, files: list[str], **over: Any) -> dict:
    closer = {
        "__typename": "PullRequest",
        "number": number,
        "title": title,
        "url": f"https://github.com/{REPO}/pull/{number}",
        "merged": True,
        "mergedAt": "2026-08-27T14:36:58Z",
        "repository": {"nameWithOwner": REPO},
        "mergeCommit": {"oid": merge_oid},
        "files": {"totalCount": len(files), "nodes": [{"path": p} for p in files]},
    }
    closer.update(over)
    return closer


def _closed(at: str, closer: dict | None, *, reason: str = "COMPLETED", actor: str = "ahus1") -> dict:
    return {
        "__typename": "ClosedEvent", "createdAt": at, "stateReason": reason,
        "actor": {"login": actor}, "closer": closer,
    }


def _reopened(at: str, actor: str = "ahus1") -> dict:
    return {"__typename": "ReopenedEvent", "createdAt": at, "actor": {"login": actor}}


def _commit_ref(at: str, oid: str, headline: str, *, fork: bool = False) -> dict:
    owner = "ahus1/keycloak" if fork else REPO
    return {
        "__typename": "ReferencedEvent", "createdAt": at, "isCrossRepository": fork,
        "actor": {"login": "ahus1"},
        "commit": {
            "oid": oid, "messageHeadline": headline,
            "url": f"https://github.com/{owner}/commit/{oid}",
        },
    }


def _pr_ref(at: str, number: int, title: str, *, state: str = "MERGED", merged: bool = True,
            will_close: bool = False, fork: bool = False) -> dict:
    return {
        "__typename": "CrossReferencedEvent", "createdAt": at, "isCrossRepository": fork,
        "willCloseTarget": will_close, "actor": {"login": "someone"},
        "source": {
            "__typename": "PullRequest", "number": number, "title": title,
            "url": f"https://github.com/{REPO}/pull/{number}", "merged": merged,
            "mergedAt": "2026-09-10T08:00:00Z" if merged else None, "state": state,
        },
    }


def _body(closings: list[dict], references: list[dict] | None = None, **top: Any) -> dict:
    return {
        "data": {"repository": {"issue": {
            "closings": {"totalCount": len(closings), "nodes": closings},
            "references": {"totalCount": len(references or []), "nodes": references or []},
        }}},
        **top,
    }


#: keycloak#52074, 2026-09-28 (files trimmed).
ISSUE_52074 = _body(
    [
        _closed("2026-08-27T14:36:59Z", _pr_closer(
            52077, "Stabilize flaky test PasskeysUsernameFormTest",
            "7974e7a98994e8ecd5f477934838a8151b996254",
            ["test-framework/ui/src/main/java/org/keycloak/testframework/ui/page/LoginPage.java",
             "test-framework/ui/src/main/java/org/keycloak/testframework/ui/page/LoginUsernamePage.java"],
        )),
        _reopened("2026-09-02T12:47:50Z"),
        _closed("2026-09-04T10:41:39Z", _pr_closer(
            52316, "When staying on login page with an error, wait for the error to appear after a submit",
            "3da1c41ac908485241855944dc416c24393c6050",
            ["test-framework/ui/src/main/java/org/keycloak/testframework/ui/page/AbstractLoginPage.java"],
            mergedAt="2026-09-04T10:41:37Z",
        )),
    ],
    [
        # The first pull request's commit, first seen in its author's fork.
        _commit_ref("2026-08-27T14:43:47Z", "7974e7a98994e8ecd5f477934838a8151b996254",
                    "Stabilize test PasskeysUsernameFormTest.passwordLoginWithNonDiscovera…",
                    fork=True),
        _commit_ref("2026-09-01T09:10:34Z", "b0320060696d7394f5b5e0466f66056b7d21b13b",
                    "Stabilize test PasskeysUsernameFormTest.passwordLoginWithNonDiscovera…"),
        # The second pull request's merge commit: already named by the closing line.
        _commit_ref("2026-09-04T10:41:39Z", "3da1c41ac908485241855944dc416c24393c6050",
                    "When staying on login page with an error, wait for the error to appea…"),
    ],
)

#: keycloak#52868, 2026-09-28.
ISSUE_52868 = _body(
    [_closed("2026-09-16T20:44:57Z", None)],
    [
        _commit_ref("2026-09-17T07:39:29Z", "e5d4a850d529250a4583a64d5607782ffff5df56",
                    "Fix RecoveryAuthnCodesAuthenticatorTest flakiness in Chrome"),
        _commit_ref("2026-09-17T07:45:43Z", "74edba8eac56e15b821d337e585fd5ee036b2674",
                    "Fix RecoveryAuthnCodesAuthenticatorTest flakiness in Chrome", fork=True),
    ],
)

#: keycloak#52553, 2026-09-28: closed by a person, referenced by nothing.
ISSUE_52553 = _body([_closed("2026-09-14T11:39:48Z", None, actor="stianst")])


def _at(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


#: The issue's own last change — when a line Council writes about the reading stands.
AS_OF = _at("2026-09-17T11:07:12Z")


def _read(body: dict) -> tuple:
    return timeline_entries(body, REPO, as_of=AS_OF)


# ---------------------------------------------------------------------------
# the reading, one GitHub answer at a time
# ---------------------------------------------------------------------------


class TestTheJournalSaysWhatClosedTheIssue:
    def test_a_closing_pull_request_is_named_with_its_files(self) -> None:
        first, _reopen, second = [
            e for e in _read(ISSUE_52074) if e.changes
        ]
        assert first.author == "ahus1"
        assert first.created_on == _at("2026-08-27T14:36:59Z")
        assert first.changes == ("status: Open -> Closed",)
        assert "Closed by pull request #52077 (merged 2026-08-27)" in first.notes
        assert "Stabilize flaky test PasskeysUsernameFormTest" in first.notes
        assert f"https://github.com/{REPO}/pull/52077" in first.notes
        assert "testframework/ui/page/LoginUsernamePage.java" in first.notes
        assert "Closed by pull request #52316 (merged 2026-09-04)" in second.notes

    def test_a_reopening_is_a_status_change_back_to_open(self) -> None:
        entries = [e for e in _read(ISSUE_52074) if e.changes]
        assert [e.changes for e in entries] == [
            ("status: Open -> Closed",),
            ("status: Closed -> Open",),
            ("status: Open -> Closed",),
        ]
        assert entries[1].created_on == _at("2026-09-02T12:47:50Z")

    def test_a_hand_closed_issue_says_github_names_nothing(self) -> None:
        (closing,) = _read(ISSUE_52553)
        assert closing.author == "stianst"
        assert "GitHub names no pull request or commit that closed it" in closing.notes

    def test_why_it_was_closed_is_the_status_it_went_to(self) -> None:
        body = _body([
            _closed("2026-09-01T00:00:00Z", None, reason="NOT_PLANNED"),
            _reopened("2026-09-02T00:00:00Z"),
            _closed("2026-09-03T00:00:00Z", None, reason="DUPLICATE"),
        ])
        assert [e.changes for e in _read(body)] == [
            ("status: Open -> Closed as not planned",),
            ("status: Closed as not planned -> Open",),
            ("status: Open -> Closed as duplicate",),
        ]

    def test_a_window_that_starts_with_a_reopening_does_not_invent_a_reason(self) -> None:
        # Only the newest closings are read: the one before the window is not known.
        (reopening,) = _read(_body([_reopened("2026-09-02T00:00:00Z")]))
        assert reopening.changes == ("status: Closed -> Open",)

    def test_a_closing_commit_is_named_with_its_link(self) -> None:
        body = _body([_closed("2026-09-01T00:00:00Z", {
            "__typename": "Commit", "oid": "1a2b3c4d5e6f708192a3b4c5d6e7f80910111213",
            "messageHeadline": "Fix the SAML signature check",
            "url": f"https://github.com/{REPO}/commit/1a2b3c4d5e6f708192a3b4c5d6e7f80910111213",
            "repository": {"nameWithOwner": REPO},
        })])
        (closing,) = _read(body)
        assert "Closed by commit 1a2b3c4d5e: Fix the SAML signature check" in closing.notes
        assert f"https://github.com/{REPO}/commit/1a2b3c4d5e6f708192a3b4c5d6e7f80910111213" in closing.notes

    def test_a_closer_from_another_repository_names_that_repository(self) -> None:
        body = _body([_closed("2026-09-01T00:00:00Z", _pr_closer(
            12, "Fix it downstream", "ab" * 20, ["src/a.ts"],
            repository={"nameWithOwner": "keycloak/keycloak-ui"},
            url="https://github.com/keycloak/keycloak-ui/pull/12",
        ))])
        (closing,) = _read(body)
        assert "Closed by pull request keycloak/keycloak-ui#12" in closing.notes

    def test_a_project_workflow_closing_is_named_as_one(self) -> None:
        body = _body([_closed("2026-09-01T00:00:00Z", {
            "__typename": "ProjectV2", "title": "Keycloak Bugs",
            "url": "https://github.com/orgs/keycloak/projects/7",
        })])
        (closing,) = _read(body)
        assert 'Closed by a workflow of the GitHub project "Keycloak Bugs"' in closing.notes

    def test_files_beyond_what_is_read_are_counted_not_dropped(self) -> None:
        shown = [f"src/f{n}.java" for n in range(CLOSER_FILES_READ)]
        closer = _pr_closer(1, "Big change", "cd" * 20, shown)
        closer["files"]["totalCount"] = CLOSER_FILES_READ + 170
        (closing,) = _read(_body([_closed("2026-09-01T00:00:00Z", closer)]))
        assert f"Files changed ({CLOSER_FILES_READ + 170})" in closing.notes
        assert "src/f0.java" in closing.notes
        assert "and 170 more" in closing.notes


class TestTheJournalSaysWhatReferencedTheIssue:
    def test_a_commit_of_this_repository_that_names_the_issue_is_a_journal_entry(self) -> None:
        closing, reference = _read(ISSUE_52868)
        assert "GitHub names no pull request or commit that closed it" in closing.notes
        assert reference.changes == ()
        assert reference.created_on == _at("2026-09-17T07:39:29Z")
        assert (
            "Referenced by commit e5d4a850d5: Fix RecoveryAuthnCodesAuthenticatorTest "
            "flakiness in Chrome"
        ) in reference.notes
        assert f"https://github.com/{REPO}/commit/e5d4a850d529250a4583a64d5607782ffff5df56" in reference.notes

    def test_a_forks_commit_is_not_this_projects_code(self) -> None:
        notes = " ".join(e.notes for e in _read(ISSUE_52868))
        assert "74edba8eac" not in notes

    def test_the_merge_commit_of_the_closing_pull_request_is_not_named_twice(self) -> None:
        notes = [e.notes for e in _read(ISSUE_52074)]
        assert not any("Referenced by commit 3da1c41ac9" in n for n in notes)
        assert any("Referenced by commit b032006069" in n for n in notes)
        # The fork's copy of the first pull request's commit is skipped as a fork's.
        assert not any("7974e7a989" in n for n in notes)

    def test_a_pull_request_of_this_repository_that_names_the_issue_is_an_entry(self) -> None:
        body = _body([], [
            _pr_ref("2026-09-10T08:00:00Z", 52400, "Backport the fix to 26.4"),
            _pr_ref("2026-09-11T08:00:00Z", 52500, "Rework the flow", state="OPEN",
                    merged=False, will_close=True),
            _pr_ref("2026-09-12T08:00:00Z", 52600, "Abandoned attempt", state="CLOSED",
                    merged=False),
        ])
        merged, open_, abandoned = _read(body)
        assert "Referenced by pull request #52400 (merged 2026-09-10): Backport the fix to 26.4" in merged.notes
        assert "Referenced by pull request #52500 (open): Rework the flow" in open_.notes
        assert "merging it closes this issue" in open_.notes
        assert "(closed without merging)" in abandoned.notes

    def test_references_from_forks_and_from_issues_are_not_code(self) -> None:
        issue_ref = {
            "__typename": "CrossReferencedEvent", "createdAt": "2026-09-10T08:00:00Z",
            "isCrossRepository": False, "willCloseTarget": False, "actor": {"login": "x"},
            "source": {"__typename": "Issue"},
        }
        body = _body([], [
            issue_ref, _pr_ref("2026-09-11T08:00:00Z", 9, "From a fork", fork=True),
        ])
        assert _read(body) == ()

    def test_the_closing_pull_request_is_not_repeated_as_a_reference(self) -> None:
        body = _body(
            [_closed("2026-09-04T10:41:39Z", _pr_closer(52316, "Fix", "ef" * 20, []))],
            [_pr_ref("2026-09-03T08:00:00Z", 52316, "Fix")],
        )
        (closing,) = _read(body)
        assert "Closed by pull request #52316" in closing.notes


class TestWhatCouldNotBeReadIsSaid:
    def test_a_closer_the_token_may_not_read_is_named_as_unread(self) -> None:
        body = _body([_closed("2026-09-01T00:00:00Z", None)], errors=[{
            "type": "FORBIDDEN",
            "path": ["repository", "issue", "closings", "nodes", 0, "closer"],
            "message": "Resource not accessible by personal access token",
        }])
        (closing,) = _read(body)
        assert "could not be read with this token" in closing.notes
        assert "Resource not accessible by personal access token" in closing.notes
        assert "GitHub names no pull request" not in closing.notes

    def test_an_issue_graphql_cannot_see_is_one_line_saying_so(self) -> None:
        body = {
            "data": {"repository": {"issue": None}},
            "errors": [{"type": "NOT_FOUND", "path": ["repository", "issue"],
                        "message": "Could not resolve to an Issue with the number of 7."}],
        }
        (entry,) = _read(body)
        assert (entry.author, entry.created_on) == (READER, AS_OF)
        assert "could not be read" in entry.notes
        assert "Could not resolve to an Issue" in entry.notes

    def test_a_spent_rate_limit_is_not_a_journal_entry(self) -> None:
        body = {"data": None, "errors": [{
            "type": "RATE_LIMITED", "message": "API rate limit exceeded for user ID 1.",
        }]}
        with pytest.raises(TimelineUnavailable, match="rate limit"):
            _read(body)

    def test_an_answer_github_could_not_finish_is_not_a_journal_entry(self) -> None:
        # GitHub's own words when a query runs out of time: no type, no data.
        body = {"data": None, "errors": [{
            "message": "Something went wrong while executing your query. This may be the "
                       "result of a timeout, or it could be a GitHub bug.",
        }]}
        with pytest.raises(TimelineUnavailable, match="Something went wrong"):
            _read(body)

    def test_an_issue_with_no_events_adds_nothing(self) -> None:
        assert _read(_body([], [])) == ()


def test_the_query_reads_what_the_limits_say() -> None:
    assert f"last: {CLOSINGS_READ}" in TIMELINE_QUERY
    assert f"last: {REFERENCES_READ}" in TIMELINE_QUERY
    assert f"files(first: {CLOSER_FILES_READ})" in TIMELINE_QUERY


# ---------------------------------------------------------------------------
# through the adapter: one more request per ticket, and its failures
# ---------------------------------------------------------------------------


def _issue(number: int = 52868, **over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "number": number, "title": f"Issue {number}", "body": "Flaky test",
        "state": "closed", "state_reason": "completed", "labels": [],
        "assignee": None, "assignees": [], "user": {"login": "reporter"},
        "html_url": f"https://github.com/{REPO}/issues/{number}",
        "created_at": "2026-09-16T20:44:27Z", "updated_at": "2026-09-17T11:07:12Z",
        "closed_at": "2026-09-16T20:44:57Z", "comments": 1,
    }
    raw.update(over)
    return raw


_COMMENT = {"user": {"login": "ahus1"}, "body": "Fixed on main", "created_at": "2026-09-17T08:00:00Z"}


def _github(timeline: httpx.Response | Exception, *, base: str = BASE) -> tuple[
    GitHubIssuesAdapter, list[httpx.Request],
]:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        path = req.url.path
        if path.endswith("/graphql"):
            if isinstance(timeline, Exception):
                raise timeline
            return timeline
        if path.endswith("/issues/52868/comments"):
            return httpx.Response(200, json=[_COMMENT])
        if path.endswith("/issues/52868"):
            return httpx.Response(200, json=_issue())
        return httpx.Response(404, json={"message": "Not Found"})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GitHubIssuesAdapter(http=http, base_url=base, api_key="github_pat_SECRET"), seen


class TestTheAdapterReadsTheTimeline:
    async def test_comments_and_timeline_are_one_journal_in_time_order(self) -> None:
        adapter, seen = _github(httpx.Response(200, json=ISSUE_52868))
        ticket = await adapter.get_ticket("52868", REPO)
        assert ticket is not None
        assert [(j.author, j.created_on) for j in ticket.journals] == [
            ("ahus1", _at("2026-09-16T20:44:57Z")),   # closed by hand
            ("ahus1", _at("2026-09-17T07:39:29Z")),   # referenced by e5d4a85
            ("ahus1", _at("2026-09-17T08:00:00Z")),   # the comment
        ]
        assert ticket.fingerprint == ticket_content_hash(
            subject="Issue 52868", description="Flaky test", status="Closed",
            journals=[journal_digest(j) for j in ticket.journals],
        )
        (question,) = [r for r in seen if r.url.path.endswith("/graphql")]
        sent = json.loads(question.content)
        assert sent["query"] == TIMELINE_QUERY
        assert sent["variables"] == {"owner": "keycloak", "name": "keycloak", "number": 52868}
        assert question.headers["Authorization"] == "Bearer github_pat_SECRET"

    async def test_what_closed_the_issue_moves_its_fingerprint(self) -> None:
        closed_by_hand, _ = _github(httpx.Response(200, json=ISSUE_52553))
        unread, _ = _github(httpx.Response(200, json=_body([])))
        a = await closed_by_hand.get_ticket("52868", REPO)
        b = await unread.get_ticket("52868", REPO)
        assert a is not None and b is not None
        assert a.fingerprint != b.fingerprint

    @pytest.mark.parametrize(
        "answer",
        [
            httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1790000000"}),
            httpx.Response(429, headers={"retry-after": "60"}),
            httpx.Response(502, text="Bad Gateway"),
            httpx.Response(200, json={"data": None, "errors": [
                {"type": "RATE_LIMITED", "message": "API rate limit exceeded"},
            ]}),
            httpx.ConnectError("connection reset"),
        ],
        ids=["rate-limit", "secondary-limit", "server-failing", "graphql-rate-limit", "transport"],
    )
    async def test_a_timeline_github_cannot_give_now_fails_the_ticket_for_a_retry(
        self, answer: httpx.Response | Exception,
    ) -> None:
        # Written without it, the ticket's fingerprint would move again the next time the
        # timeline is readable — and it would be distilled twice.
        adapter, _ = _github(answer)
        with pytest.raises(TicketSourceError) as exc:
            await adapter.get_ticket("52868", REPO)
        assert exc.value.status == STATUS_UNREACHABLE
        assert "52868" in exc.value.message

    async def test_a_refused_token_is_named_as_the_rest_reads_name_it(self) -> None:
        adapter, _ = _github(httpx.Response(401, json={"message": "Bad credentials"}))
        with pytest.raises(TicketSourceError) as exc:
            await adapter.get_ticket("52868", REPO)
        assert exc.value.status == STATUS_UNAUTHORIZED

    @pytest.mark.parametrize("code", [403, 404, 422])
    async def test_a_timeline_github_will_not_give_is_said_in_the_journal(self, code: int) -> None:
        # Permanent for this token: raising would stop the source on this ticket for good.
        adapter, _ = _github(httpx.Response(code, json={"message": "no"}))
        ticket = await adapter.get_ticket("52868", REPO)
        assert ticket is not None
        (unread,) = [j for j in ticket.journals if j.author == READER]
        # It stands at the issue's own last change, after everything it could not read.
        assert unread.created_on == _at("2026-09-17T11:07:12Z")
        assert ticket.journals[-1] == unread
        assert f"HTTP {code}" in unread.notes
        assert "could not be read" in unread.notes

    async def test_an_open_issue_is_asked_too(self) -> None:
        # A pull request under way names an open issue; so does a closing that was undone.
        adapter, seen = _github(httpx.Response(200, json=_body([], [
            _pr_ref("2026-09-11T08:00:00Z", 52500, "Rework the flow", state="OPEN", merged=False),
        ])))
        ticket = await adapter.get_ticket("52868", REPO)
        assert ticket is not None
        assert any("#52500" in j.notes for j in ticket.journals)
        assert any(r.url.path.endswith("/graphql") for r in seen)


@pytest.mark.parametrize(
    ("base", "endpoint"),
    [
        ("https://api.github.com", "https://api.github.com/graphql"),
        ("https://api.github.com/", "https://api.github.com/graphql"),
        ("https://github.example.com/api/v3", "https://github.example.com/api/graphql"),
        ("https://github.example.com/api/v3/", "https://github.example.com/api/graphql"),
    ],
)
def test_the_graphql_endpoint_is_the_rest_apis_neighbour(base: str, endpoint: str) -> None:
    # An Enterprise Server serves REST under /api/v3 and GraphQL under /api/graphql, on the
    # same host — the host the credential's address was checked for.
    assert graphql_url(base) == endpoint


async def test_an_enterprise_server_is_asked_at_its_own_endpoint() -> None:
    adapter, seen = _github(
        httpx.Response(200, json=_body([])), base="https://github.example.com/api/v3",
    )
    await adapter.get_ticket("52868", REPO)
    (question,) = [r for r in seen if r.url.path.endswith("/graphql")]
    assert str(question.url) == "https://github.example.com/api/graphql"
