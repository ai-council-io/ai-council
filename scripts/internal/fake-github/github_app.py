"""The GitHub App half of the scripted GitHub: what forge-service reads to connect GitHub (OC-4.1).

``fake_github.py`` serves it when started with ``--app-id``; without it the scripted GitHub is the
issues-only one smoke 17g reads, unchanged.

What it does NOT script
-----------------------

GitHub's install page, where a person picks an account and its repositories: the page answers at
once with the redirect to the App's Setup URL, as GitHub does after "Install". One App, one
installation (``--installation-id``, on the owner of ``--repo``), one repository; no webhooks, no
suspension, no permission changes, no reviews, line comments or merges, no branch protection (every
branch is unprotected), and no check of the App's ``contents`` permission on a push (every token
it mints may write). Any other App or installation call answers 404 with a line on stderr, so an
unanticipated question shows up as a named gap rather than a silent 200.

What it scripts, the way GitHub answers
---------------------------------------

* **The App's JWT** (``Authorization: Bearer <jwt>``) is accepted only when it is RS256, names the
  App in ``iss``, has not expired, asks for no more than GitHub's ten minutes, and its signature
  verifies against the App's public key (``--app-public-key``, checked by ``openssl``). Anything
  else is 401, as GitHub answers a JWT it cannot use.
* ``GET /app`` — the App with its ``slug`` and page (``<origin>/apps/<slug>``);
  ``GET /app/installations`` — its one installation.
* ``POST /app/installations/{id}/access_tokens`` — a fresh installation token valid for an hour;
  with ``repositories`` it is narrowed to them, and a repository the installation does not hold is
  422, as GitHub answers it. An unknown installation is 404.
* An installation token (``Bearer`` or ``token``) reads ``GET /installation/repositories``,
  ``GET /repos/{owner}/{repo}`` (``clone_url``, ``permissions``) and its branches; a branch's
  ``…/protection`` is GitHub's 404 ``Branch not protected``; it opens and reads pull requests and
  posts and lists their conversation, lists the open ones, and opens one from a public fork of
  the repository (``pull_requests.py``). Git over smart HTTP takes it as the
  password of ``x-access-token`` — the user name GitHub documents for it — to clone and to push;
  the log names, for every push, whether the token was narrowed to the repository or held the
  whole installation (ADR-024 §4).
* ``GET /apps/<slug>/installations/new?state=…`` — 302 to ``--setup-url`` with ``installation_id``,
  ``setup_action=install`` and the ``state`` it was given.
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import ParseResult, unquote, urlencode

from pull_requests import PullRequests

#: GitHub refuses an App JWT that asks for more than ten minutes (plus a little clock skew).
_JWT_MAX_LIFETIME_S = 600 + 60
#: How long an installation token lives on GitHub.
TOKEN_LIFETIME_S = 3_600
#: The user name GitHub documents for an installation token on git over HTTPS.
GIT_USER = "x-access-token"

_INSTALL_PAGE = re.compile(r"^/apps/([^/]+)/installations/new$")
_MINT = re.compile(r"^/app/installations/([^/]+)/access_tokens$")
_REPO = re.compile(r"^/repos/([^/]+)/([^/]+)$")
_BRANCHES = re.compile(r"^/repos/([^/]+)/([^/]+)/branches$")
_PROTECTION = re.compile(r"^/repos/([^/]+)/([^/]+)/branches/.+/protection$")
#: A pull request, the listing it is opened on, or its conversation — ``pull_requests.py`` reads the tail.
_PULLS = re.compile(r"^/repos/([^/]+)/([^/]+)(/(?:pulls|issues)(?:/[^/]+)*)$")
_GIT = re.compile(r"^/(.+)\.git/(?:info/refs|git-upload-pack|git-receive-pack)$")


def _b64url(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True, slots=True)
class Answer:
    """What the scripted GitHub answers one App request with; the handler writes it.

    ``git`` names the repository path a git request is for: the handler hands the request to
    :meth:`GitHubApp.serve_git`, with ``pusher`` — what the push's token may reach — when it is a
    push. ``challenge`` asks git for its credential (401 with a Basic challenge), as GitHub does
    before a client sends one.
    """

    status: int
    payload: object = None
    location: str = ""
    git: str = ""
    challenge: bool = False
    pusher: str = ""


def _refused(status: int, message: str) -> Answer:
    return Answer(status, {"message": message, "documentation_url": "https://docs.github.com/rest",
                           "status": str(status)})


@dataclass
class GitHubApp:
    """One App, one installation of it on the repository's owner, one repository."""

    app_id: str
    public_key: str
    slug: str
    setup_url: str
    installation_id: str
    repo: str
    git_root: str
    #: The public repositories (``--public-git-root``), where a fork of ``repo`` is found; ``""``: none.
    fork_root: str = ""
    created: float = field(default_factory=time.time)
    #: token → (expiry, the repositories it is narrowed to; empty = the whole installation).
    _tokens: dict[str, tuple[float, frozenset[str]]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    pulls: PullRequests = field(init=False)

    def __post_init__(self) -> None:
        self.pulls = PullRequests(self.repo, f"{self.slug}[bot]", self._git, self.fork_root)

    @property
    def owner(self) -> str:
        return self.repo.split("/")[0]

    # -- who is asking ---------------------------------------------------------------------------

    def jwt_refusal(self, authorization: str) -> str:
        """``""`` when the header carries a JWT this App signed; otherwise GitHub's reason."""
        scheme, _, token = authorization.partition(" ")
        parts = token.strip().split(".")
        if scheme.lower() != "bearer" or len(parts) != 3:  # noqa: PLR2004 — header.payload.signature
            return "A JSON web token could not be decoded"
        try:
            header, claims = json.loads(_b64url(parts[0])), json.loads(_b64url(parts[1]))
            signature = _b64url(parts[2])
        except (ValueError, binascii.Error):
            return "A JSON web token could not be decoded"
        if not isinstance(header, dict) or header.get("alg") != "RS256" or not isinstance(claims, dict):
            return "A JSON web token could not be decoded"
        now = time.time()
        issued, expires = claims.get("iat"), claims.get("exp")
        if str(claims.get("iss")) != self.app_id:
            return "Integration not found"
        if not isinstance(issued, int) or not isinstance(expires, int) or expires <= now:
            return "'Expiration time' claim ('exp') must be a numeric value representing the future time"
        if expires - issued > _JWT_MAX_LIFETIME_S:
            return "'Expiration time' claim ('exp') is too far in the future"
        if not self._signed(f"{parts[0]}.{parts[1]}".encode(), signature):
            return "A JSON web token could not be decoded"
        return ""

    def _signed(self, data: bytes, signature: bytes) -> bool:
        with tempfile.NamedTemporaryFile() as sig:
            sig.write(signature)
            sig.flush()
            checked = subprocess.run(  # noqa: S603 — fixed argv; the request only fills the files
                ["openssl", "dgst", "-sha256", "-verify", self.public_key, "-signature", sig.name],  # noqa: S607
                input=data, capture_output=True, timeout=30, check=False,
            )
        return checked.returncode == 0

    def token_reaches(self, token: str, repo: str = "") -> bool:
        """Whether ``token`` is a live installation token that may read ``repo`` (any, if empty)."""
        with self._lock:
            held = self._tokens.get(token)
        if held is None or held[0] <= time.time():
            return False
        return not repo or not held[1] or repo.lower() in held[1]

    # -- answers -----------------------------------------------------------------------------

    def app_json(self, origin: str) -> dict[str, Any]:
        return {
            "id": int(self.app_id), "slug": self.slug, "name": self.slug,
            "owner": {"login": self.owner, "type": "Organization"},
            "html_url": f"{origin}/apps/{self.slug}",
            "permissions": {"contents": "write", "metadata": "read", "pull_requests": "write"},
        }

    def installation_json(self, origin: str) -> dict[str, Any]:
        return {
            "id": int(self.installation_id), "app_id": int(self.app_id), "app_slug": self.slug,
            "account": {"login": self.owner, "type": "Organization"}, "target_type": "Organization",
            "repository_selection": "selected",
            "html_url": f"{origin}/organizations/{self.owner}/settings/installations/{self.installation_id}",
            "created_at": _iso(self.created), "suspended_at": None,
        }

    def mint(self, installation_id: str, request: object) -> tuple[int, dict[str, Any]]:
        """GitHub's answer to ``POST /app/installations/{id}/access_tokens``."""
        if installation_id != self.installation_id:
            return 404, {"message": "Not Found", "status": "404"}
        wanted = request.get("repositories") if isinstance(request, dict) else None
        names = frozenset(f"{self.owner}/{name}".lower() for name in wanted or [] if isinstance(name, str))
        if names - {self.repo.lower()}:
            return 422, {
                "message": "There is at least one repository that does not exist or is not accessible "
                           "to the parent installation.",
                "status": "422",
            }
        token = f"ghs_{secrets.token_hex(18)}"
        expires = time.time() + TOKEN_LIFETIME_S
        with self._lock:
            self._tokens[token] = (expires, names)
        return 201, {
            "token": token, "expires_at": _iso(expires), "repository_selection": "selected",
            "permissions": {"contents": "write", "metadata": "read", "pull_requests": "write"},
        }

    def install_redirect(self, state: str) -> str:
        """Where GitHub sends the person after "Install": the App's Setup URL."""
        query = {"installation_id": self.installation_id, "setup_action": "install"}
        if state:
            query["state"] = state
        return f"{self.setup_url}{'&' if '?' in self.setup_url else '?'}{urlencode(query)}"

    def repo_json(self, origin: str, *, installed: bool) -> dict[str, Any]:
        """The repository as GitHub answers it; ``installed`` when an installation token asked."""
        out: dict[str, Any] = {
            "full_name": self.repo, "name": self.repo.split("/")[1],
            "owner": {"login": self.owner}, "private": True, "visibility": "private",
            "has_issues": True, "html_url": f"{origin}/{self.repo}",
            "clone_url": f"{origin}/{self.repo}.git", "default_branch": self.default_branch(),
        }
        if installed:
            out["permissions"] = {"admin": False, "maintain": False, "push": True, "triage": True, "pull": True}
        return out

    # -- the repository on disk --------------------------------------------------------------

    def _git(self, *args: str) -> str:
        done = subprocess.run(  # noqa: S603 — fixed argv
            ["git", "--git-dir", f"{self.git_root}/{self.repo}.git", *args],  # noqa: S607
            capture_output=True, text=True, timeout=30, check=False,
        )
        return done.stdout.strip() if done.returncode == 0 else ""

    def default_branch(self) -> str:
        return self._git("symbolic-ref", "--short", "HEAD") or "main"

    def branches(self) -> list[dict[str, Any]]:
        rows = self._git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
        return [
            {"name": name, "commit": {"sha": sha}, "protected": False}
            for name, _, sha in (line.partition(" ") for line in rows.splitlines() if line)
        ]

    # -- routing -----------------------------------------------------------------------------

    def installation_token(self, authorization: str) -> str:
        """The live installation token the header carries, ``""`` for none."""
        scheme, _, token = authorization.partition(" ")
        token = token.strip()
        if scheme.lower() in ("bearer", "token") and self.token_reaches(token):
            return token
        return ""

    def _ours(self, owner: str, name: str) -> bool:
        return f"{unquote(owner)}/{unquote(name)}".lower() == self.repo.lower()

    def _git_answer(self, path: str, authorization: str, *, push: bool = False) -> Answer:
        """A clone, a fetch or (``push``) a push of the repository — only under a live token."""
        repo = _GIT.match(path)
        if repo is None or repo.group(1).lower() != self.repo.lower():
            return _refused(404, "Repository not found.")
        scheme, _, value = authorization.partition(" ")
        try:
            user, _, token = base64.b64decode(value.strip()).decode().partition(":")
        except (ValueError, binascii.Error):
            user, token = "", ""
        if scheme.lower() != "basic" or user != GIT_USER or not self.token_reaches(token, self.repo):
            return Answer(401, {"message": "Invalid username or token."}, challenge=True)
        pusher = ""
        if push:
            with self._lock:
                narrowed = self._tokens[token][1]
            pusher = (f"a token narrowed to {', '.join(sorted(narrowed))}" if narrowed
                      else "a token of the whole installation")
        return Answer(200, git=f"/{self.repo}.git{path[len(repo.group(1)) + 5:]}", pusher=pusher)

    def answer_get(self, path: str, query: dict[str, list[str]], authorization: str, origin: str) -> Answer | None:
        """The App's answer to a GET, or ``None`` when the path is not the App's to answer."""
        page = _INSTALL_PAGE.match(path)
        if page is not None:
            if page.group(1) != self.slug:
                return _refused(404, "Not Found")
            return Answer(302, location=self.install_redirect((query.get("state") or [""])[0]))
        if path in ("/app", "/app/installations"):
            reason = self.jwt_refusal(authorization)
            if reason:
                return _refused(401, reason)
            return Answer(200, self.app_json(origin) if path == "/app" else [self.installation_json(origin)])
        if _GIT.match(path):
            return self._git_answer(path, authorization,
                                    push=(query.get("service") or [""])[0] == "git-receive-pack")
        return self._installation_read(path, query, authorization, origin)

    def _installation_read(
        self, path: str, query: dict[str, list[str]], authorization: str, origin: str,
    ) -> Answer | None:
        """What an installation token reads; ``None`` for a path or a caller that is not one."""
        if not self.installation_token(authorization):
            return None
        if path == "/installation/repositories":
            return Answer(200, {"total_count": 1, "repository_selection": "selected",
                                "repositories": [self.repo_json(origin, installed=True)]})
        found = _REPO.match(path) or _BRANCHES.match(path) or _PROTECTION.match(path) or _PULLS.match(path)
        if found is None:
            return None
        if not self._ours(found.group(1), found.group(2)):
            return _refused(404, "Not Found")
        if found.re is _PROTECTION:
            return _refused(404, "Branch not protected")
        if found.re is _PULLS:
            answer = self.pulls.read_at(found.group(3), query, origin)
            return Answer(*answer) if answer is not None else None
        return Answer(200, self.branches() if path.endswith("/branches") else self.repo_json(origin, installed=True))

    def answer_post(self, path: str, body: bytes, authorization: str, origin: str) -> Answer | None:
        """The App's answer to a POST, or ``None`` when the path is not the App's to answer."""
        if _GIT.match(path):
            return self._git_answer(path, authorization, push=path.endswith("/git-receive-pack"))
        minting, writing = _MINT.match(path), _PULLS.match(path)
        if writing is not None and self.installation_token(authorization):
            if not self._ours(writing.group(1), writing.group(2)):
                return _refused(404, "Not Found")
            try:
                answer = self.pulls.write_at(writing.group(3), json.loads(body or b"{}"), origin)
            except ValueError:
                return _refused(400, "Problems parsing JSON")
            return Answer(*answer) if answer is not None else None
        if minting is None:
            return None
        reason = self.jwt_refusal(authorization)
        if reason:
            return _refused(401, reason)
        try:
            request = json.loads(body or b"{}")
        except ValueError:
            return _refused(400, "Problems parsing JSON")
        status, payload = self.mint(minting.group(1), request)
        return Answer(status, payload)

    def serve_git(  # noqa: PLR0913 — the request, and who it was judged to be
        self, handler: BaseHTTPRequestHandler, path: str, url: ParseResult, log: Callable[[str], None],
        pusher: str = "",
    ) -> None:
        """Hand a git request to ``git http-backend`` for the repository on disk; a push only with
        ``pusher``, which the log names.

        ``git_http`` is the open scripted forges' module, imported here and not at the top so the
        issues-only GitHub runs without it on ``PYTHONPATH`` (smoke 17g starts it that way).
        """
        import git_http  # pyright: ignore[reportMissingImports] — on PYTHONPATH (the leg and its tests set it)

        if not pusher:
            git_http.serve(handler, self.git_root, path, url, log)
            return
        log(f"push to {self.repo} with {pusher}")
        git_http.serve_push(handler, self.git_root, path, log, GIT_USER)
