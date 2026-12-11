"""A pasted repository link, read as the forge path it names (ADR-172, ADR-173).

What a person has in hand is the address from the browser — the repository's page, one
of its issues, a file in a branch, its clone URL — not the forge's identifier. This turns
any of those into ``(host, path)``: the host to check against the forge the user is
connected to, and the path the forge's API takes (``owner/repo`` on GitHub,
``group/sub/project`` on GitLab).

Two services read such a link — forge-service when a project is created from a
repository, ticketing-service when a repository's issues are bound as a ticket source —
and it is one grammar, so it is written once, here.

What this does NOT do: fetch anything. The link is only parsed; the caller compares
``host`` with the forge it already talks to and asks THAT forge for ``path``, so a link
to an internal address reaches no request at all. It also does not know whether the
repository exists — the forge answers that.

Where the repository part ends differs by forge, and each rule is the forge's own URL
grammar, a :class:`LinkGrammar`. The grammar travels with the forge — forge-service reads it
off the forge it routes — so every forge brings its own. The one written here is GitHub's
(:data:`GITHUB_LINKS`: everything under exactly ``/<owner>/<repo>/``), because both services
above read GitHub links.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

#: One path segment of a repository address: what GitHub and GitLab allow in owner,
#: group and repository names. Anything else — a space, a quote, `..` — is not a
#: repository address, whatever else it might be.
SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

#: ``git@host:owner/repo.git`` — the SSH clone address a person copies just as often.
_SCP_LIKE = re.compile(r"^[\w.-]+@(?P<host>[\w.-]+):(?P<path>.+)$")


@dataclass(frozen=True, slots=True)
class LinkGrammar:
    """Where the repository part of one forge's link ends, and what may stand first in it.

    ``repository_segments(pasted, segments)`` takes the path segments of the pasted address
    and returns those that name the repository — it may raise ``ValueError`` with a sentence
    for an address that names something else. ``owner`` judges the first returned segment
    (an owner, a group, a project key); every later one must be a :data:`SEGMENT`.
    """

    repository_segments: Callable[[str, list[str]], list[str]]
    owner: re.Pattern[str] = SEGMENT


def _owner_and_repository(_pasted: str, segments: list[str]) -> list[str]:
    return segments[:2]


#: GitHub: ``/<owner>/<repo>/`` and whatever page of it follows.
GITHUB_LINKS = LinkGrammar(repository_segments=_owner_and_repository)


@dataclass(frozen=True, slots=True)
class RepoLink:
    """``host`` — lowercased, ``""`` when a bare path was pasted; ``path`` — the forge's."""

    host: str
    path: str


def parse_repo_link(grammar: LinkGrammar, pasted: str) -> RepoLink:
    """Read ``pasted`` as a repository address by its forge's ``grammar``.

    Raises ``ValueError`` with a sentence a person can act on when it is not one.
    """
    text = pasted.strip()
    if not text:
        msg = "Paste a link to the repository (its page in the browser) or its path, e.g. owner/repo."
        raise ValueError(msg)

    host, raw_path = _split(text)
    segments = grammar.repository_segments(text, [part for part in raw_path.split("/") if part])
    if segments:
        segments[-1] = segments[-1].removesuffix(".git")
    if len(segments) < 2:  # noqa: PLR2004 — an owner (or group) and a repository
        msg = (
            f"{pasted.strip()!r} names no repository — a repository address has an owner "
            f"and a name, e.g. owner/repo."
        )
        raise ValueError(msg)
    for index, segment in enumerate(segments):
        if not (grammar.owner if index == 0 else SEGMENT).match(segment):
            msg = (
                f"{pasted.strip()!r} is not a repository address: {segment!r} cannot be "
                f"part of a repository name."
            )
            raise ValueError(msg)
    return RepoLink(host=host, path="/".join(segments))


def _split(text: str) -> tuple[str, str]:
    """``(host, path)`` of a URL, an SSH address, ``host/path`` or a bare path."""
    scp = _SCP_LIKE.match(text)
    if scp and "://" not in text:
        return scp.group("host").lower(), scp.group("path")
    if "://" in text:
        parsed = urlparse(text)
        if parsed.scheme not in ("http", "https"):
            msg = (
                f"{text!r} is not a web link — paste the repository's http(s) address "
                f"from the browser, or its path."
            )
            raise ValueError(msg)
        return (parsed.hostname or "").lower(), parsed.path
    first, _, rest = text.partition("/")
    # `github.com/owner/repo` — a link with its scheme dropped. A dot never starts a
    # repository owner's name AND ends a host, so a dotted first segment is the host.
    if "." in first and rest:
        return first.lower(), rest
    return "", text
