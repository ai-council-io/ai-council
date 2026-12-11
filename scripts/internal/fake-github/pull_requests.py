"""Pull requests on the scripted GitHub App's repository: open one, list and read them, talk on them (OC-4.2).

``github_app.py`` hands ``POST /repos/{owner}/{repo}/pulls``, ``GET /repos/{owner}/{repo}/pulls``,
``GET …/pulls/{n}`` and the conversation — ``…/issues/{n}/comments`` and ``…/pulls/{n}/comments`` —
here once an installation token asked for the installation's own repository. The branches are the
repository on disk, so a pull request can only be opened for a branch that was really pushed. A
FORK is a public repository of the scripted GitHub named ``<its owner>/<this repository's name>``,
as GitHub names a fork (``fork_root`` holds them).

What it does NOT script
-----------------------

Reviews, a comment on a LINE (``pulls/{n}/comments`` lists none and takes none), editing or
deleting a comment, reactions, merging, closing (the listing holds open pull requests only, so
``state=closed`` lists none), drafts, labels, ``head_repo``, a deleted fork (GitHub's
``head.repo: null``), an issue turned into a pull request, and a second page of a conversation. A
push to a head after its pull request was opened does not move ``refs/pull/<n>/head`` (GitHub moves
it), and a comment does not move a pull request's ``updated_at`` (GitHub's does). Pull requests and
their comments live in this process's memory and die with it.

What it scripts, the way GitHub answers
---------------------------------------

* ``201`` and the pull request — ``number``, ``state: open``, both ends (``ref``, ``sha``, ``label``,
  ``repo.full_name``), ``html_url`` ``<origin>/<owner>/<repo>/pull/<n>``, the App's bot as ``user``,
  no review requested. ``head`` may be ``branch`` or ``owner:branch``; a branch of this repository's
  pull request has ``head.sha`` where the branch is when it is read, as GitHub's has.
* ``head: "<another owner>:<branch>"`` opens it from that owner's fork: its branch is brought into
  this repository as ``refs/pull/<n>/head`` and nowhere else, ``head.sha`` is that commit and
  ``head.repo`` is the fork (``full_name``, ``fork: true``). Every pull request gets its
  ``refs/pull/<n>/head``, as on GitHub, where Council's mirror fetches a fork's head (ADR-181).
* ``GET …/pulls`` lists them the way the query asks: ``state`` (``open`` by default; ``all``;
  ``closed`` lists none), ``sort`` (``created`` or ``updated``), ``direction`` (GitHub's default:
  ``desc`` for ``created``, ``asc`` otherwise), ``per_page`` (30 by default, at most 100) and
  ``page``.
* ``422 Validation Failed`` with GitHub's ``errors``: no ``title`` (``missing_field``); a ``head`` or
  ``base`` branch the repository — or the fork — does not have, or a fork that does not exist
  (``invalid``); no commits between them (``No commits between <base> and <head>``); an open pull
  request of the same head into the same base (``A pull request already exists for
  <owner>:<head>.``); a ``state`` or ``sort`` the listing does not know.
* ``404`` for a number nobody opened.
* ``POST …/issues/{n}/comments`` — ``201`` and the comment (``id``, ``body``, the App's bot as
  ``user``, ``created_at``, ``html_url`` ``…/pull/<n>#issuecomment-<id>``); an empty ``body`` is
  ``422 Validation Failed``. ``GET …/issues/{n}/comments`` lists them oldest first, and ``since``
  keeps those updated at or after it, as GitHub's does.
"""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_DOCS = "https://docs.github.com/rest/pulls/pulls#create-a-pull-request"
#: What follows ``/repos/{owner}/{repo}`` in a request about one pull request.
_PULL = re.compile(r"^/pulls/([^/]+)$")
_TALK = re.compile(r"^/issues/([^/]+)/comments$")
_LINES = re.compile(r"^/pulls/([^/]+)/comments$")
#: GitHub's page size for a listing, and the most a caller may ask for.
_PER_PAGE, _MAX_PER_PAGE = 30, 100
#: Where a fork's branch lands while it is judged, before it has a number.
_INCOMING = "refs/fake-github/incoming"


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _invalid(*errors: dict[str, str]) -> tuple[int, dict[str, Any]]:
    return 422, {"message": "Validation Failed", "errors": list(errors), "documentation_url": _DOCS, "status": "422"}


@dataclass(frozen=True, slots=True)
class _Head:
    """What a pull request's ``head`` names: a branch, and the fork it lives in (``""``: here)."""

    branch: str
    fork: str = ""

    def label(self, owner: str) -> str:
        return f"{self.fork.split('/')[0] if self.fork else owner}:{self.branch}"


@dataclass(frozen=True, slots=True)
class _Opened:
    number: int
    title: str
    body: str
    head: _Head
    base: str
    created: float


@dataclass(frozen=True, slots=True)
class _Comment:
    id: int
    number: int
    body: str
    created: float


def _fork_dir(root: str, fork: str) -> str:
    """The bare repository of the public fork ``<owner>/<name>`` under ``root``; ``""`` when it is not
    there. A name climbing out of the root (``..``) is not a fork."""
    owner, _, name = fork.partition("/")
    bare = Path(root) / owner / f"{name}.git"
    return str(bare) if root and ".." not in (owner, name) and bare.is_dir() else ""


def _not_found() -> tuple[int, dict[str, Any]]:
    return 404, {"message": "Not Found", "documentation_url": _DOCS, "status": "404"}


@dataclass
class PullRequests:
    """The pull requests of one repository; ``git`` runs git against its bare copy on disk."""

    repo: str
    bot: str
    git: Callable[..., str]
    #: The public repositories, ``<owner>/<name>.git``, a fork is found among; ``""``: no forks.
    fork_root: str = ""
    _opened: dict[int, _Opened] = field(default_factory=dict)
    _comments: list[_Comment] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def owner(self) -> str:
        return self.repo.split("/")[0]

    def read_at(self, tail: str, query: dict[str, list[str]], origin: str) -> tuple[int, object] | None:
        """GitHub's answer to a GET of ``tail`` — the path after ``/repos/{owner}/{repo}`` —
        or ``None`` when it is not about a pull request."""
        if tail == "/pulls":
            return self.listing(query, origin)
        if found := _PULL.match(tail):
            return self.read(found.group(1), origin)
        if found := _TALK.match(tail):
            return self.comments(found.group(1), (query.get("since") or [""])[0], origin)
        if found := _LINES.match(tail):
            return self.line_comments(found.group(1))
        return None

    def write_at(self, tail: str, request: object, origin: str) -> tuple[int, object] | None:
        """GitHub's answer to a POST of ``tail``, or ``None`` when it is not about a pull request."""
        if tail == "/pulls":
            return self.open(request, origin)
        if found := _TALK.match(tail):
            return self.comment(found.group(1), request, origin)
        return None

    def _head_of(self, branch: str) -> str:
        return self.git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}") if branch else ""

    def _head(self, named: object) -> _Head:
        """What ``head`` names: ``branch`` or ``owner:branch`` here, ``<another owner>:branch`` a fork."""
        owner, _, branch = str(named or "").rpartition(":")
        if owner in ("", self.owner):
            return _Head(branch)
        return _Head(branch, f"{owner}/{self.repo.split('/')[1]}")

    def _incoming(self, head: _Head) -> str:
        """The commit ``head`` names, brought into this repository when it is a fork's; ``""``
        when the branch — or the fork — is not there. Called under the lock: one ref receives it."""
        if not head.fork:
            return self._head_of(head.branch)
        fork = _fork_dir(self.fork_root, head.fork)
        if not (fork and head.branch):
            return ""
        # Dropped once read: a fetch that fails leaves the ref where the last one put it, and the
        # previous fork's head would be read as this one's. Nor does git see it advertised then.
        self.git("fetch", "--quiet", "--no-tags", fork, f"+refs/heads/{head.branch}:{_INCOMING}")
        sha = self.git("rev-parse", "--verify", "--quiet", _INCOMING)
        self.git("update-ref", "-d", _INCOMING)
        return sha

    def _refusal(self, head: _Head, sha: str, base: str) -> tuple[int, dict[str, Any]] | None:
        """GitHub's 422 for a pull request of ``head`` (at ``sha``) into ``base``; ``None`` when it may open."""
        if not sha:
            return _invalid({"resource": "PullRequest", "field": "head", "code": "invalid"})
        if not self._head_of(base):
            return _invalid({"resource": "PullRequest", "field": "base", "code": "invalid"})
        if self.git("rev-list", "--count", f"refs/heads/{base}..{sha}") in ("", "0"):
            named = head.label(self.owner) if head.fork else head.branch
            return _invalid({"resource": "PullRequest", "code": "custom",
                             "message": f"No commits between {base} and {named}"})
        if any(p.head == head and p.base == base for p in self._opened.values()):
            return _invalid({"resource": "PullRequest", "code": "custom",
                             "message": f"A pull request already exists for {head.label(self.owner)}."})
        return None

    def open(self, request: object, origin: str) -> tuple[int, dict[str, Any]]:
        """GitHub's answer to ``POST /repos/{owner}/{repo}/pulls``."""
        asked = request if isinstance(request, dict) else {}
        title, head, base = str(asked.get("title") or ""), self._head(asked.get("head")), str(asked.get("base") or "")
        if not title:
            return _invalid({"resource": "PullRequest", "field": "title", "code": "missing_field"})
        with self._lock:
            sha = self._incoming(head)
            refused = self._refusal(head, sha, base)
            if refused is not None:
                return refused
            opened = _Opened(len(self._opened) + 1, title, str(asked.get("body") or ""), head, base, time.time())
            self.git("update-ref", f"refs/pull/{opened.number}/head", sha)
            self._opened[opened.number] = opened
        return 201, self._json(opened, origin)

    def listing(self, query: dict[str, list[str]], origin: str) -> tuple[int, object]:
        """GitHub's answer to ``GET /repos/{owner}/{repo}/pulls``: the query decides what comes back."""
        def asked(name: str, default: str) -> str:
            return (query.get(name) or [default])[0]

        state, sort = asked("state", "open"), asked("sort", "created")
        if state not in ("open", "closed", "all") or sort not in ("created", "updated"):
            return _invalid({"resource": "Search", "field": "q", "code": "invalid"})
        newest_first = asked("direction", "desc" if sort == "created" else "asc") == "desc"
        per_page = min(int(asked("per_page", str(_PER_PAGE)) or _PER_PAGE), _MAX_PER_PAGE)
        page = max(int(asked("page", "1") or 1), 1)
        with self._lock:
            held = [] if state == "closed" else sorted(
                self._opened.values(), key=lambda p: (p.created, p.number), reverse=newest_first,
            )
        return 200, [self._json(p, origin) for p in held[(page - 1) * per_page:page * per_page]]

    def read(self, number: str, origin: str) -> tuple[int, dict[str, Any]]:
        """GitHub's answer to ``GET /repos/{owner}/{repo}/pulls/{number}``."""
        opened = self._numbered(number)
        if opened is None:
            return _not_found()
        return 200, self._json(opened, origin)

    def _numbered(self, number: str) -> _Opened | None:
        with self._lock:
            return self._opened.get(int(number)) if number.isdigit() else None

    def comment(self, number: str, request: object, origin: str) -> tuple[int, dict[str, Any]]:
        """GitHub's answer to ``POST /repos/{owner}/{repo}/issues/{number}/comments``."""
        opened = self._numbered(number)
        if opened is None:
            return _not_found()
        body = str((request if isinstance(request, dict) else {}).get("body") or "")
        if not body.strip():
            return _invalid({"resource": "IssueComment", "field": "body", "code": "missing_field"})
        with self._lock:
            made = _Comment(4_000_001 + len(self._comments), opened.number, body, time.time())
            self._comments.append(made)
        return 201, self._comment_json(made, origin)

    def comments(self, number: str, since: str, origin: str) -> tuple[int, object]:
        """GitHub's answer to ``GET …/issues/{number}/comments``: oldest first, ``since`` on the update."""
        opened = self._numbered(number)
        if opened is None:
            return _not_found()
        with self._lock:
            held = [c for c in self._comments if c.number == opened.number and _iso(c.created) >= since]
        return 200, [self._comment_json(c, origin) for c in held]

    def line_comments(self, number: str) -> tuple[int, object]:
        """GitHub's answer to ``GET …/pulls/{number}/comments`` — none: a line comment is not taken here."""
        return (200, []) if self._numbered(number) is not None else _not_found()

    def _comment_json(self, made: _Comment, origin: str) -> dict[str, Any]:
        return {
            "id": made.id, "node_id": f"IC_{made.id}", "body": made.body,
            "user": {"login": self.bot, "type": "Bot"}, "author_association": "NONE",
            "created_at": _iso(made.created), "updated_at": _iso(made.created),
            "html_url": f"{origin}/{self.repo}/pull/{made.number}#issuecomment-{made.id}",
            "issue_url": f"{origin}/repos/{self.repo}/issues/{made.number}",
            "url": f"{origin}/repos/{self.repo}/issues/comments/{made.id}",
        }

    def _end(self, branch: str) -> dict[str, Any]:
        return {"ref": branch, "sha": self._head_of(branch), "label": f"{self.owner}:{branch}",
                "repo": {"full_name": self.repo}}

    def _head_end(self, opened: _Opened) -> dict[str, Any]:
        """``head`` of a pull request: a branch here, or a fork's branch kept on ``refs/pull/<n>/head``."""
        if not opened.head.fork:
            return self._end(opened.head.branch)
        return {"ref": opened.head.branch, "label": opened.head.label(self.owner),
                "sha": self.git("rev-parse", "--verify", "--quiet", f"refs/pull/{opened.number}/head"),
                "repo": {"full_name": opened.head.fork, "fork": True}}

    def _json(self, opened: _Opened, origin: str) -> dict[str, Any]:
        return {
            "number": opened.number, "state": "open", "locked": False, "draft": False,
            "title": opened.title, "body": opened.body or None,
            "merged": False, "merge_commit_sha": None,
            "html_url": f"{origin}/{self.repo}/pull/{opened.number}",
            "url": f"{origin}/repos/{self.repo}/pulls/{opened.number}",
            "created_at": _iso(opened.created), "updated_at": _iso(opened.created),
            "user": {"login": self.bot, "type": "Bot"},
            "requested_reviewers": [], "requested_teams": [],
            "head": self._head_end(opened), "base": self._end(opened.base),
        }
