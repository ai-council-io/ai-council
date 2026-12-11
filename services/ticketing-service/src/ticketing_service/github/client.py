"""httpx wrapper over the GitHub REST API for issues (ADR-173).

Stateless over an injected ``http: httpx.AsyncClient`` (tests drive it with
``httpx.MockTransport``). Authenticates with a personal access token the user pasted in
Settings → Ticket Sources — a per-user key, like Redmine's, not the forge App: the App is
installed where a person may push, and the issues a team reads usually live elsewhere
(keycloak/keycloak). Returns parsed JSON; :mod:`ticketing_service.github.adapter`
normalises it.

What it does NOT follow: redirects. GitHub answers a renamed or transferred repository
with 301, and the adapter turns that into a sentence asking for the current link rather
than chasing an address the response supplied.

One question goes to the GraphQL API rather than REST — what closed, reopened and
referenced an issue (:mod:`ticketing_service.github.timeline`): REST's closing event names
no pull request (keycloak #52074, 2026-09-28: ``closed`` with an empty ``commit_id``, the
merge beside it only as a separate ``referenced`` event), GraphQL's ``ClosedEvent.closer``
names it. The endpoint lives beside the REST API on the same host (:func:`graphql_url`), so
the address check the credential's ``base_url`` passed (``factory.build_adapter``) covers it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

#: GitHub's page cap; asking for the maximum keeps a sweep's request count down.
GITHUB_PAGE_SIZE = 100
#: Pages one listing call may read. A repository's issue listing carries its pull
#: requests too (keycloak/keycloak, 2026-09-28: 26 112 of 46 656 entries), so the pages a
#: sweep needs for its tickets depend on what else moved; this bounds the worst case — a
#: bot touching thousands of pull requests at once — and the listing reports how far it
#: got so the next sweep continues from there.
MAX_LISTING_PAGES = 20
#: Comment pages read per issue — the first 1 000 comments. What it cannot see: a comment
#: after the thousandth, which neither reaches the ticket body nor moves its fingerprint.
MAX_COMMENT_PAGES = 10

_API_VERSION = "2022-11-28"


class GitHubApiError(Exception):
    """A non-success GitHub answer, kept whole: the status AND the headers.

    The headers matter — a spent rate limit is a 403 like a refused permission, and only
    ``x-ratelimit-remaining`` / ``retry-after`` tell a pause from a denial.
    """

    def __init__(self, response: httpx.Response) -> None:
        self.status_code = response.status_code
        self.headers = response.headers
        super().__init__(f"GitHub API returned HTTP {response.status_code}: {response.text[:200]}")


class GitHubClient:
    """Low-level GitHub REST calls under one user's token."""

    def __init__(self, *, http: httpx.AsyncClient, base_url: str, token: str) -> None:
        self._http = http
        self._base = base_url.rstrip("/")
        self._graphql = graphql_url(base_url)
        self._headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": _API_VERSION,
        }

    async def get_user(self) -> dict[str, Any]:
        """The token's own user — the one question every valid token can answer."""
        return _object(await self._get("/user"))

    async def get_repo(self, repo: str) -> dict[str, Any]:
        """``GET /repos/{owner}/{repo}``."""
        return _object(await self._get(f"/repos/{_path(repo)}"))

    async def list_issues_page(
        self,
        repo: str,
        *,
        since: datetime | None,
        page: int,
        per_page: int = GITHUB_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """One page of the repository's issue listing — pull requests included, every
        state, least recently updated first, updated AT OR AFTER ``since``.

        Inclusive, measured rather than read (the documentation says "after"): on
        2026-09-28 ``since=2026-09-27T03:14:07Z`` returned keycloak#53236, updated at
        exactly that second, and ``…:08Z`` did not.
        """
        params: dict[str, Any] = {
            "state": "all",
            "sort": "updated",
            "direction": "asc",
            "per_page": per_page,
            "page": page,
        }
        if since is not None:
            params["since"] = _iso(since)
        return _array(await self._get(f"/repos/{_path(repo)}/issues", params=params))

    async def get_issue(self, repo: str, number: str) -> dict[str, Any] | None:
        """One issue, or ``None`` when it is no longer this repository's: not there (404),
        deleted (410), or transferred to another repository (301)."""
        resp = await self._http.get(
            f"{self._base}/repos/{_path(repo)}/issues/{quote(number, safe='')}",
            headers=self._headers,
        )
        if resp.status_code in (301, 404, 410):
            return None
        _raise_for_status(resp)
        return _object(resp)

    async def list_comments(self, repo: str, number: str) -> list[dict[str, Any]]:
        """An issue's comments, oldest first — at most ``MAX_COMMENT_PAGES`` pages."""
        out: list[dict[str, Any]] = []
        for page in range(1, MAX_COMMENT_PAGES + 1):
            rows = _array(await self._get(
                f"/repos/{_path(repo)}/issues/{quote(number, safe='')}/comments",
                params={"per_page": GITHUB_PAGE_SIZE, "page": page},
            ))
            out.extend(rows)
            if len(rows) < GITHUB_PAGE_SIZE:
                break
        return out

    async def graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        """One GraphQL question; the parsed answer — ``data``, and ``errors`` where GitHub
        could not answer part of it (it says so with HTTP 200). A non-success HTTP answer
        raises :class:`GitHubApiError`, as every REST call does."""
        resp = await self._http.post(
            self._graphql, headers=self._headers,
            json={"query": query, "variables": variables},
        )
        _raise_for_status(resp)
        return _object(resp)

    async def search_issue_count(self, query: str) -> tuple[int, bool]:
        """``(total_count, incomplete_results)`` of an issue search, one result fetched."""
        body = _object(await self._get("/search/issues", params={"q": query, "per_page": 1}))
        return int(body.get("total_count", 0) or 0), bool(body.get("incomplete_results", False))

    async def _get(self, path: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        resp = await self._http.get(f"{self._base}{path}", headers=self._headers, params=params)
        _raise_for_status(resp)
        return resp


def graphql_url(base_url: str) -> str:
    """The GraphQL endpoint beside a REST API base: ``https://api.github.com/graphql`` for
    github.com, ``https://<host>/api/graphql`` for an Enterprise Server, whose REST API is
    ``https://<host>/api/v3``."""
    base = base_url.rstrip("/")
    if base.endswith("/api/v3"):
        return base.removesuffix("/v3") + "/graphql"
    return base + "/graphql"


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _path(repo: str) -> str:
    """``owner/repo`` with each segment escaped, the slash between them kept."""
    return "/".join(quote(part, safe="") for part in repo.split("/"))


def _raise_for_status(resp: httpx.Response) -> None:
    if not resp.is_success:
        raise GitHubApiError(resp)


def _object(resp: httpx.Response) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _array(resp: httpx.Response) -> list[dict[str, Any]]:
    try:
        body = resp.json()
    except ValueError:
        return []
    return [row for row in body if isinstance(row, dict)] if isinstance(body, list) else []
