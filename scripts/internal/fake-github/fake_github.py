"""A scripted GitHub, so the e2e gate can drive GitHub issues into a project (ADR-173).

What it does NOT script
-----------------------

Anything the ticket adapter (``ticketing_service.github``) does not read. No pull-request API in
this half: a pull request exists here only as the row GitHub's issue listing gives it and as what
closed an issue in its timeline (the App half opens real ones, ``pull_requests.py``). No Enterprise
address (``/api/v3``; ``graphql_url`` has unit tests of its own). No rate limits, no redirect for a
renamed repository, no attachments, no GraphQL beyond the one ``IssueTimeline`` question. Any
other call answers 404, and a query it does not know answers with a GraphQL error, each with a line
on stderr naming it — an unanticipated call has to show up as a NAMED gap, because a silent 200
would let the gate pass while proving less than it claims.

Why this exists
---------------

GitHub issues reached the product on 2026-09-28 (ADR-173) and were verified by hand on
keycloak/keycloak and offline against doubles written by the same author as the adapter. Nothing
drove the whole road — a pasted link, a binding, a sweep, the graph, the ticket screen — against a
GitHub that answers the way GitHub does, and keycloak cannot be the gate's GitHub: its issues move
every hour, and the gate owns no token for it. Driven by ``scripts/internal/github-tickets-leg.sh``
(smoke 17g); checked against the adapter that reads it by
``tests/unit/test_release_gate/test_the_fake_github_answers_what_the_adapter_reads.py``.

What it scripts
---------------

One repository (``--repo``, spelled the canonical way), readable with one token (``--token``). A
wrong token is 401 ``Bad credentials`` on every call, as GitHub answers; no token at all reads the
repository as private — 404 — and ``/user`` as 401 ``Requires authentication``.

* ``GET  /user`` — the token's own user, what a connection test asks;
* ``GET  /repos/{owner}/{repo}`` — the repository, with ``has_issues``;
* ``GET  /repos/{owner}/{repo}/issues`` — the listing, pull requests included;
* ``GET  /repos/{owner}/{repo}/issues/{number}`` and ``…/comments``;
* ``GET  /search/issues`` — ``total_count`` for ``repo:``, ``is:issue``/``is:pr`` and
  ``updated:>=``, counted over the same data;
* ``POST /graphql`` — ``IssueTimeline``: closings, reopenings and references.

Four numbers, dated from the moment it starts (``--now`` pins that moment for a test):

* #1 — open, changed a day ago;
* #2 — closed as completed two days ago by pull request #3, which changed ``smoke/fix.py``; one
  comment, and one earlier commit referencing it;
* #3 — that pull request: a row of the issue listing carrying ``pull_request``, as GitHub lists it;
* #4 — open, changed 400 days ago: older than every import horizon but the whole history.

GitHub's own semantics wherever the client's request decides the answer, so a client that asks
differently gets a different answer here, as it would there: the listing's ``state`` defaults to
``open``, ``sort`` to ``created`` and ``direction`` to ``desc``; ``since`` is inclusive (measured on
GitHub 2026-09-28, see ``GitHubClient.list_issues_page``); ``per_page`` defaults to 30 and caps at
100. Owner and repository names match case-insensitively, and every answer spells them the
canonical way. A client that stopped asking for ``state=all`` would lose #2 here as it would on
GitHub.

With ``--public-git-root DIR`` every bare repository ``DIR/<owner>/<name>.git`` is a PUBLIC
repository for git: cloned and fetched with no credential, never pushed — and for
``GET /repos/{owner}/{repo}``, to anybody and to a live installation token (``public_git.py``; smoke
17c, and 17i's link to a repository outside the installation). With ``--app-id`` it is also a GitHub
App and its installation (``github_app.py``; smoke 17i): its repository is cloned and pushed with an
installation token, and its pull requests are opened and read (``pull_requests.py``).

Usage::

    python3 scripts/internal/fake-github/fake_github.py --port 8093 \\
        --repo smoke/tickets-1a2b3c --token github_pat_smoke_1a2b3c
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from github_app import Answer, GitHubApp
from public_git import PublicRepos

DAY = 86_400
#: The merge commit of pull request #3 — the commit that fixed #2.
MERGE_SHA = "5e7c0de5a1f00dfeedfacecafebeefbadc0ffee1"
#: A commit that mentioned #2 before the fix: the timeline's one reference that is NOT a closer.
REPRO_SHA = "a11ce0ffee0ddba11c0ffeefacadedeadbeef000"
#: The file pull request #3 changed.
FIXED_PATH = "smoke/fix.py"

_ISSUE = re.compile(r"^/repos/([^/]+)/([^/]+)/issues/(\d+)$")
_COMMENTS = re.compile(r"^/repos/([^/]+)/([^/]+)/issues/(\d+)/comments$")
_LISTING = re.compile(r"^/repos/([^/]+)/([^/]+)/issues$")
_REPO = re.compile(r"^/repos/([^/]+)/([^/]+)$")


def log(message: str) -> None:
    print(f"[fake-github] {message}", file=sys.stderr, flush=True)


def iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(text: str) -> int | None:
    try:
        return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Comment:
    author: str
    body: str
    created: int


@dataclass(frozen=True, slots=True)
class Issue:
    """One number of the repository, as the listing and the issue answer carry it."""

    number: int
    title: str
    body: str
    state: str
    state_reason: str | None
    created: int
    updated: int
    closed: int | None
    labels: tuple[str, ...] = ()
    author: str = "reporter"
    comments: tuple[Comment, ...] = ()
    kind: str | None = None
    #: True for a pull request: GitHub lists it among the issues with a ``pull_request`` key.
    pull_request: bool = False


def issues_at(now: int) -> tuple[Issue, ...]:
    """The repository's four numbers, dated from ``now``."""
    return (
        Issue(
            1, "Smoke issue that is still open", "Nothing has fixed this yet.", "open", None,
            created=now - 3 * DAY, updated=now - DAY, closed=None, labels=("kind/question",),
        ),
        Issue(
            2, "Smoke issue a pull request fixed", "Saving twice loses the second edit.",
            "closed", "completed", created=now - 5 * DAY, updated=now - 2 * DAY,
            closed=now - 2 * DAY, labels=("kind/bug",),
            comments=(Comment("maintainer", "Fixed by #3.", now - 2 * DAY - 60),), kind="Bug",
        ),
        Issue(
            3, "Keep the second edit", "Fixes #2.", "closed", None, created=now - 3 * DAY,
            updated=now - 2 * DAY + 3_600, closed=now - 2 * DAY, author="contributor",
            pull_request=True,
        ),
        Issue(
            4, "Smoke issue nobody touched for a year", "Old.", "open", None,
            created=now - 500 * DAY, updated=now - 400 * DAY, closed=None,
        ),
    )


class Handler(BaseHTTPRequestHandler):
    #: The repository as GitHub spells it, ``owner/name``.
    repo: str = "smoke/tickets"
    token: str = ""
    now: int = 0
    #: The GitHub App half (``github_app.py``), when started with ``--app-id``.
    app: GitHubApp | None = None
    #: Public repositories (``public_git.py``), when started with ``--public-git-root``.
    public: PublicRepos | None = None

    # -- plumbing -------------------------------------------------------------

    def _answered_by_app(self, answer: Answer | None) -> bool:
        """Write the App's answer; ``False`` when the path was not the App's to answer."""
        if answer is None or self.app is None:
            return False
        if answer.git:
            self.app.serve_git(self, answer.git, urlparse(self.path), log, answer.pusher)
        elif answer.location:
            self.send_response(answer.status)
            self.send_header("Location", answer.location)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif answer.challenge:
            body = json.dumps(answer.payload).encode()
            self.send_response(answer.status)
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json(answer.status, answer.payload)
        return True

    def _answered_publicly(self) -> bool:
        """Answer a git request for a public repository; ``False`` when it is not one."""
        if self.public is None:
            return False
        url = urlparse(self.path)
        answer = self.public.answer(url, self.headers.get("Authorization") or "")
        if answer is None:
            return False
        if answer.git:
            self.public.serve(self, answer.git, url, log)
        else:
            self._json(answer.status, {"message": answer.message})
        return True

    def _answered_by_git_halves(self, path: str, query: dict[str, list[str]]) -> bool:
        """A GET the public or the App half answers — git, the App, its installation's reads.

        ``GET /repos/{owner}/{repo}`` of a public repository is answered to anybody, as GitHub serves
        it, and to a live installation token; any other credential is left to the halves that judge it.
        """
        if self._answered_publicly():
            return True
        authorization = self.headers.get("Authorization") or ""
        credential_ok = not authorization or (self.app is not None and bool(self.app.installation_token(authorization)))
        public_repo = self.public.repo_json(path, self._origin()) if self.public and credential_ok else None
        if public_repo is not None:
            self._json(200, public_repo)
            return True
        return self.app is not None and self._answered_by_app(
            self.app.answer_get(path, query, authorization, self._origin()),
        )

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """Route the access log to our own prefix (the default writes an unprefixed line to
        stderr that reads like the gate's own output). ``format`` is the base class's name."""
        log(f"{self.command} {self.path} → {format % args}")

    def _json(self, status: int, payload: object) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _not_found(self) -> None:
        self._json(404, {
            "message": "Not Found",
            "documentation_url": "https://docs.github.com/rest",
            "status": "404",
        })

    def _unscripted(self) -> None:
        log(f"UNSCRIPTED {self.command} {self.path} — answering 404")
        self._not_found()

    def _origin(self) -> str:
        host = self.headers.get("Host") or f"127.0.0.1:{self.connection.getsockname()[1]}"
        return f"http://{host}"

    def _credential(self) -> str | None:
        """The token the request carries, ``""`` for none, ``None`` for a wrong one — in which
        case the 401 has been answered."""
        header = self.headers.get("Authorization") or ""
        scheme, _, value = header.partition(" ")
        if not header:
            return ""
        if scheme.lower() in ("bearer", "token") and value.strip() == self.token:
            return value.strip()
        self._json(401, {
            "message": "Bad credentials",
            "documentation_url": "https://docs.github.com/rest",
            "status": "401",
        })
        return None

    def _ours(self, owner: str, name: str) -> bool:
        return f"{unquote(owner)}/{unquote(name)}".lower() == self.repo.lower()

    # -- answers --------------------------------------------------------------

    def _issue_json(self, issue: Issue) -> dict[str, Any]:
        origin = self._origin()
        page = "pull" if issue.pull_request else "issues"
        out: dict[str, Any] = {
            "url": f"{origin}/repos/{self.repo}/issues/{issue.number}",
            "html_url": f"{origin}/{self.repo}/{page}/{issue.number}",
            "number": issue.number,
            "title": issue.title,
            "body": issue.body,
            "state": issue.state,
            "state_reason": issue.state_reason,
            "labels": [{"name": label} for label in issue.labels],
            "assignee": None,
            "assignees": [],
            "user": {"login": issue.author},
            "comments": len(issue.comments),
            "created_at": iso(issue.created),
            "updated_at": iso(issue.updated),
            "closed_at": iso(issue.closed) if issue.closed else None,
            "type": {"name": issue.kind} if issue.kind else None,
        }
        if issue.pull_request:
            out["pull_request"] = {
                "url": f"{origin}/repos/{self.repo}/pulls/{issue.number}",
                "html_url": f"{origin}/{self.repo}/pull/{issue.number}",
                "merged_at": iso(issue.closed) if issue.closed else None,
            }
        return out

    def _issues(self) -> tuple[Issue, ...]:
        return issues_at(self.now)

    def _listing(self, query: dict[str, list[str]]) -> None:
        def one(key: str, default: str) -> str:
            return (query.get(key) or [default])[0]

        state = one("state", "open")
        sort = one("sort", "created")
        direction = one("direction", "desc")
        since_text = one("since", "")
        try:
            per_page = min(max(int(one("per_page", "30")), 1), 100)
            page = max(int(one("page", "1")), 1)
        except ValueError:
            self._json(422, {"message": "Validation Failed", "status": "422"})
            return
        since = _parse_iso(since_text) if since_text else None
        if since_text and since is None:
            self._json(422, {"message": "Validation Failed", "status": "422"})
            return
        rows = [
            issue for issue in self._issues()
            if (state == "all" or issue.state == state)
            and (since is None or issue.updated >= since)
        ]
        key = {
            "updated": lambda issue: issue.updated,
            "comments": lambda issue: len(issue.comments),
        }.get(sort, lambda issue: issue.created)
        rows.sort(key=key, reverse=direction != "asc")
        start = (page - 1) * per_page
        self._json(200, [self._issue_json(issue) for issue in rows[start:start + per_page]])

    def _search_count(self, query: dict[str, list[str]]) -> None:
        text = (query.get("q") or [""])[0]
        repo = ""
        kind = ""
        since: int | None = None
        for term in text.split():
            qualifier, _, value = term.partition(":")
            if qualifier == "repo":
                repo = value
            elif qualifier == "is" and value in ("issue", "pr"):
                kind = value
            elif qualifier == "updated" and value.startswith(">="):
                since = _parse_iso(value[2:])
                if since is None:
                    log(f"UNSCRIPTED search date {value!r} — answering 422")
                    self._json(422, {"message": "Validation Failed", "status": "422"})
                    return
            else:
                log(f"UNSCRIPTED search term {term!r} — answering 422")
                self._json(422, {"message": "Validation Failed", "status": "422"})
                return
        if repo.lower() != self.repo.lower():
            self._json(422, {
                "message": "Validation Failed",
                "errors": [{
                    "message": "The listed users and repositories cannot be searched either "
                               "because the resources do not exist or you do not have permission "
                               "to view them.",
                    "resource": "Search", "field": "q", "code": "invalid",
                }],
                "status": "422",
            })
            return
        rows = [
            issue for issue in self._issues()
            if (kind == "" or issue.pull_request == (kind == "pr"))
            and (since is None or issue.updated >= since)
        ]
        rows.sort(key=lambda issue: issue.updated, reverse=True)
        self._json(200, {
            "total_count": len(rows),
            "incomplete_results": False,
            "items": [self._issue_json(issue) for issue in rows[:1]],
        })

    def _timeline(self, number: int) -> dict[str, Any] | None:
        """``data.repository.issue`` for the ``IssueTimeline`` question, or None for a number
        GitHub's GraphQL API resolves to no issue (a pull request, or nothing)."""
        issue = next(
            (i for i in self._issues() if i.number == number and not i.pull_request), None,
        )
        if issue is None:
            return None
        if number != 2:  # noqa: PLR2004 — the one number anything happened to
            return {"closings": {"nodes": []}, "references": {"nodes": []}}
        origin = self._origin()
        pull = next(i for i in self._issues() if i.pull_request)
        closed = issue.closed or self.now
        pull_request = {
            "number": pull.number, "title": pull.title,
            "url": f"{origin}/{self.repo}/pull/{pull.number}",
            "merged": True, "mergedAt": iso(closed),
        }
        return {
            "closings": {"nodes": [{
                "__typename": "ClosedEvent",
                "createdAt": iso(closed),
                "stateReason": "COMPLETED",
                "actor": {"login": "maintainer"},
                "closer": {
                    "__typename": "PullRequest",
                    **pull_request,
                    "repository": {"nameWithOwner": self.repo},
                    "mergeCommit": {"oid": MERGE_SHA},
                    "files": {"totalCount": 1, "nodes": [{"path": FIXED_PATH}]},
                },
            }]},
            "references": {"nodes": [
                {
                    "__typename": "ReferencedEvent",
                    "createdAt": iso(issue.created + DAY),
                    "isCrossRepository": False,
                    "actor": {"login": "contributor"},
                    "commit": {
                        "oid": REPRO_SHA, "messageHeadline": "Reproduce the lost second edit",
                        "url": f"{origin}/{self.repo}/commit/{REPRO_SHA}",
                    },
                },
                {
                    "__typename": "CrossReferencedEvent",
                    "createdAt": iso(pull.created),
                    "isCrossRepository": False,
                    "willCloseTarget": True,
                    "actor": {"login": "contributor"},
                    "source": {"__typename": "PullRequest", **pull_request, "state": "MERGED"},
                },
                {
                    # The merge commit mentions #2 too; the adapter drops it as the closer's.
                    "__typename": "ReferencedEvent",
                    "createdAt": iso(closed),
                    "isCrossRepository": False,
                    "actor": {"login": "maintainer"},
                    "commit": {
                        "oid": MERGE_SHA, "messageHeadline": "Merge pull request #3",
                        "url": f"{origin}/{self.repo}/commit/{MERGE_SHA}",
                    },
                },
            ]},
        }

    def _graphql(self, request: dict[str, Any]) -> None:
        query = str(request.get("query") or "")
        variables = request.get("variables") or {}
        if "query IssueTimeline(" not in query or not isinstance(variables, dict):
            log("UNSCRIPTED graphql question — answering with an error")
            self._json(200, {"errors": [{"message": "fake-github: unscripted GraphQL question"}]})
            return
        owner = str(variables.get("owner") or "")
        name = str(variables.get("name") or "")
        if not self._ours(owner, name):
            self._json(200, {
                "data": {"repository": None},
                "errors": [{
                    "type": "NOT_FOUND", "path": ["repository"],
                    "message": f"Could not resolve to a Repository with the name '{owner}/{name}'.",
                }],
            })
            return
        number = variables.get("number")
        issue = self._timeline(number) if isinstance(number, int) else None
        if issue is None:
            self._json(200, {
                "data": {"repository": {"issue": None}},
                "errors": [{
                    "type": "NOT_FOUND", "path": ["repository", "issue"],
                    "message": f"Could not resolve to an Issue with the number of {number}.",
                }],
            })
            return
        self._json(200, {"data": {"repository": {"issue": issue}}})

    # -- routing --------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's naming
        url = urlparse(self.path)
        path = url.path.rstrip("/") or "/"
        query = parse_qs(url.query)
        if self._answered_by_git_halves(path, query):
            return
        token = self._credential()
        if token is None:
            return
        if path == "/user":
            self._user(token)
            return
        if path == "/search/issues":
            self._search_count(query)
            return
        route = (
            ("repo", _REPO.match(path)), ("listing", _LISTING.match(path)),
            ("issue", _ISSUE.match(path)), ("comments", _COMMENTS.match(path)),
        )
        kind, match = next(((k, m) for k, m in route if m), ("", None))
        if match is None:
            self._unscripted()
            return
        # A private repository: without the token GitHub will not say it exists.
        if not token or not self._ours(match.group(1), match.group(2)):
            self._not_found()
            return
        if kind == "repo":
            origin = self._origin()
            self._json(200, {
                "full_name": self.repo, "name": self.repo.split("/")[1],
                "owner": {"login": self.repo.split("/")[0]},
                "private": True, "visibility": "private", "has_issues": True,
                "html_url": f"{origin}/{self.repo}", "default_branch": "main",
            })
            return
        if kind == "listing":
            self._listing(query)
            return
        self._numbered(kind, int(match.group(3)), query)

    def _user(self, token: str) -> None:
        """``GET /user`` — the token's own user, what a connection test asks."""
        if not token:
            self._json(401, {"message": "Requires authentication", "status": "401"})
            return
        self._json(200, {"login": "smoke-leg", "id": 1, "type": "User"})

    def _numbered(self, kind: str, number: int, query: dict[str, list[str]]) -> None:
        """One issue (``kind`` "issue") or a page of its comments (``kind`` "comments")."""
        issue = next((i for i in self._issues() if i.number == number), None)
        if issue is None:
            self._not_found()
            return
        if kind == "issue":
            self._json(200, self._issue_json(issue))
            return
        per_page = min(max(int((query.get("per_page") or ["30"])[0]), 1), 100)
        page = max(int((query.get("page") or ["1"])[0]), 1)
        rows = issue.comments[(page - 1) * per_page:page * per_page]
        self._json(200, [
            {"user": {"login": c.author}, "body": c.body, "created_at": iso(c.created),
             "updated_at": iso(c.created)}
            for c in rows
        ])

    def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's naming
        path = urlparse(self.path).path
        authorization = self.headers.get("Authorization") or ""
        # A git request's body is read by git_http (it may be chunked), so it is routed first.
        if self._answered_publicly():
            return
        if self.app is not None and path.endswith((".git/git-upload-pack", ".git/git-receive-pack")):
            self._answered_by_app(self.app.answer_post(path, b"", authorization, self._origin()))
            return
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        answer = self.app.answer_post(path, raw, authorization, self._origin()) if self.app is not None else None
        if self._answered_by_app(answer):
            return
        token = self._credential()
        if token is None:
            return
        if urlparse(self.path).path != "/graphql":
            self._unscripted()
            return
        if not token:
            self._json(401, {"message": "This endpoint requires you to be authenticated."})
            return
        try:
            request = json.loads(raw or b"{}")
        except ValueError:
            self._json(400, {"message": "Problems parsing JSON"})
            return
        self._graphql(request if isinstance(request, dict) else {})


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8093, help="0 picks a free one")
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 — reached from containers
    parser.add_argument("--repo", required=True, help="owner/name, spelled the canonical way")
    parser.add_argument("--token", required=True, help="the one token it accepts")
    parser.add_argument(
        "--now", type=int, default=0,
        help="the moment the issues are dated from, epoch seconds (default: when it starts)",
    )
    app = parser.add_argument_group("GitHub App (github_app.py) — all of them, or none")
    app.add_argument("--app-id", default="", help="the App's numeric ID, as its JWT names it in iss")
    app.add_argument("--app-public-key", default="", help="PEM file the App's JWT signature is verified with")
    app.add_argument("--app-slug", default="smoke-council")
    app.add_argument("--installation-id", default="77001", help="the one installation, on the repo's owner")
    app.add_argument("--setup-url", default="", help="where the install page sends the person back")
    app.add_argument("--git-root", default="", help="directory holding <owner>/<name>.git, served read-only")
    parser.add_argument(
        "--public-git-root", default="",
        help="directory of public repositories <owner>/<name>.git: git without a credential, read-only",
    )
    return parser


def _app(args: argparse.Namespace, parser: argparse.ArgumentParser) -> GitHubApp | None:
    """The GitHub App half, when ``--app-id`` asks for it."""
    if not args.app_id:
        return None
    if not (args.app_public_key and args.setup_url and args.git_root):
        parser.error("--app-id needs --app-public-key, --setup-url and --git-root")
    return GitHubApp(
        app_id=args.app_id, public_key=str(Path(args.app_public_key).resolve()), slug=args.app_slug,
        setup_url=args.setup_url, installation_id=args.installation_id, repo=args.repo,
        git_root=str(Path(args.git_root).resolve()),
        fork_root=str(Path(args.public_git_root).resolve()) if args.public_git_root else "",
    )


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if args.repo.count("/") != 1 or not all(args.repo.split("/")):
        parser.error("--repo is owner/name")
    Handler.repo = args.repo
    Handler.token = args.token
    Handler.now = args.now or int(time.time())
    Handler.app = _app(args, parser)
    Handler.public = PublicRepos(str(Path(args.public_git_root).resolve())) if args.public_git_root else None
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    log(f"listening on {args.host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
