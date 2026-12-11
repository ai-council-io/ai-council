"""The public half of the scripted GitHub: git for public repositories, with no credential.

``fake_github.py`` serves it when started with ``--public-git-root DIR``: every bare repository
``DIR/<owner>/<name>.git`` answers git the way GitHub answers it for a public repository — anybody
may clone and fetch over smart HTTP, nobody may push (``git-receive-pack`` is 403, as everywhere in
the scripted forges, :mod:`git_http`). Smoke leg 17c (``branch-analysis-leg.sh``) analyses such a
repository under a user with no GitHub App installation, so the orchestrator clones it anonymously.

It also answers ``GET /repos/{owner}/{repo}`` for such a repository (:meth:`PublicRepos.repo_json`):
the REST read a pasted link is resolved by (ADR-172, smoke leg 17i). It carries no ``permissions``:
what GitHub puts there for an installation token reading another owner's public repository is not
measured here, and forge-service reads an absent field as "unknown", never as a right to push.

What it does NOT do: judge a credential. A request that carries an ``Authorization`` header is not
this half's to answer — the App half (``github_app.py``) judges it, or the handler answers 404 —
so a wrong token is never let through here because the repository happens to be public. Nor does
it answer for a repository that is not under its root: that one is the App half's, which asks git
for a credential first, as GitHub does for a private repository. A public repository named
``<owner>/<the App repository's name>`` is also that repository's fork: the App half opens a pull
request from it (``pull_requests.py``) and keeps its head in the App repository, not here.
"""
from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import ParseResult

#: A git smart-HTTP path: the repository, then what git asks of it.
_GIT = re.compile(r"^/([^/]+)/([^/]+)\.git/(info/refs|git-upload-pack|git-receive-pack)$")
#: GitHub's REST path of one repository.
_REST = re.compile(r"^/repos/([^/]+)/([^/]+)$")


@dataclass(frozen=True)
class PublicAnswer:
    """What the handler writes: a refusal (``status``, ``message``) or, with ``git``, the request
    handed to ``git http-backend`` for that path under the public root."""

    status: int
    message: str = ""
    git: str = ""


@dataclass(frozen=True)
class PublicRepos:
    root: str

    def _bare(self, owner: str, name: str) -> Path | None:
        """The bare repository ``<root>/<owner>/<name>.git``, or ``None`` when it is not public here.

        A path climbing out of the root (``..``) would reach a repository that is not public.
        """
        if ".." in (owner, name):
            return None
        bare = Path(self.root) / owner / f"{name}.git"
        return bare if bare.is_dir() else None

    def answer(self, url: ParseResult, authorization: str) -> PublicAnswer | None:
        """The public answer to a git request, or ``None`` when it is not one for this half."""
        found = _GIT.match(url.path)
        if found is None or authorization:
            return None
        owner, name, wanted = found.groups()
        if ".." in (owner, name):
            return PublicAnswer(404, "Repository not found.")
        # Not public here: the App half asks git for a credential, as GitHub answers an anonymous
        # git for a private repository — a 404 from this half would stop git before it sends one.
        if self._bare(owner, name) is None:
            return None
        # Refused here and not left to http-backend: its own refusal of an anonymous push rests on
        # `http.receivepack`, which a system gitconfig may switch on.
        if wanted == "git-receive-pack" or "service=git-receive-pack" in url.query:
            return PublicAnswer(403, "Write access to repository not granted.")
        return PublicAnswer(200, git=f"/{owner}/{name}.git/{wanted}")

    def repo_json(self, path: str, origin: str) -> dict[str, Any] | None:
        """GitHub's ``GET /repos/{owner}/{repo}`` for a public repository here; ``None`` otherwise.

        No ``permissions``: see the module's docstring.
        """
        found = _REST.match(path)
        bare = self._bare(*found.groups()) if found else None
        if found is None or bare is None:
            return None
        owner, name = found.groups()
        head = subprocess.run(  # noqa: S603 — fixed argv
            ["git", "--git-dir", str(bare), "symbolic-ref", "--short", "HEAD"],  # noqa: S607
            capture_output=True, text=True, timeout=30, check=False,
        )
        return {
            "full_name": f"{owner}/{name}", "name": name, "owner": {"login": owner},
            "private": False, "visibility": "public", "html_url": f"{origin}/{owner}/{name}",
            "clone_url": f"{origin}/{owner}/{name}.git",
            "default_branch": head.stdout.strip() if head.returncode == 0 else "main",
        }

    def serve(
        self, handler: BaseHTTPRequestHandler, path: str, url: ParseResult, log: Callable[[str], None],
    ) -> None:
        """Hand a read request to ``git http-backend`` for the repository under the public root.

        ``git_http`` is the open scripted forges' module, imported here and not at the top so the
        issues-only GitHub runs without it on ``PYTHONPATH`` (smoke 17g starts it that way).
        """
        import git_http  # pyright: ignore[reportMissingImports] — on PYTHONPATH (the leg and its tests set it)

        git_http.serve(handler, self.root, path, url, log)
