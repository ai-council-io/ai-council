"""Which Council line carries a merge request's code (ADR-181).

**What this does NOT do**, first:

* It asks no forge anything. Whether a merge request comes from a fork is the forge adapter's
  finding, read off the forge's own payload; this module only names.
* It does not make a line name impossible to collide with. A line name is a legal git branch name
  (graph-service refuses to write any other), so a repository could in theory also hold a branch
  called ``pull/53258``. :func:`ai_council_shared.git_branches.refs.list_branches` lets the real branch
  win and logs the collision; the merge request then has no line of its own.
* It says nothing about merge requests from the repository itself beyond "their branch is the
  line": those branches were lines long before this module, and their reviews, marks and
  knowledge stay where they are.

## Why a merge request needs a line of its own

A merge request's head is not always a branch of the repository it targets. One opened from a
fork has its head in ANOTHER repository, and its ``source_branch`` is a name there: Council used to
look that name up among the target's branches and answer "the graph knows no branch" — measured
2026-09-28 on ``keycloak/keycloak``, for 98 of its 100 most recently updated open pull requests.
Worse, two of them were opened from a fork's ``main`` and were taken for the target's own base line.

Both forges keep every merge request's head IN THE TARGET repository, under a ref of their own:
``refs/pull/<n>/head`` on GitHub, ``refs/merge-requests/<iid>/head`` on GitLab. Measured the same
day: ``git ls-remote https://github.com/keycloak/keycloak refs/pull/53258/head`` answered
``6780fd45…``, the head of the pull request opened from ``jimmychakkalakal/keycloak``. So such a
merge request is reviewed on a line named after that ref — ``pull/53258``, ``merge-requests/9`` —
and Council's clone keeps the head under :data:`LOCAL_REF_NAMESPACE`, outside ``refs/remotes/origin``
where the branch mirror prunes everything the forge does not list as a branch.

Bitbucket keeps no documented ref for the head in the target (ADR-213): Cloud has none, and Data
Center's ``refs/pull-requests/<n>/from`` is documented as an internal detail Bitbucket updates when
it chooses. There the head is fetched from the fork it lives in, and the line is named by the
forge's prefix and the number alone (:func:`fork_line_of`) — only when the adapter could name the
fork's clone URL, because a line nobody can fetch is a line that never gets a head.
"""
from __future__ import annotations

import re
from typing import Final
from urllib.parse import urlsplit

from ai_council_shared.forge_providers import FORGE_PROVIDERS

#: The forge's own ref for a merge request's head, in the repository the request targets —
#: only for the forges that keep one there (``ForgeProvider.head_ref_format``).
_HEAD_REF_FORMATS: Final[dict[str, str]] = {
    key: spec.head_ref_format for key, spec in FORGE_PROVIDERS.items() if spec.head_ref_format
}

#: Where Council's clone keeps the heads the branch mirror fetched for merge-request lines.
#: Not under ``refs/remotes/origin``: the head mirror removes every ref there that the forge
#: does not list as a branch, and a merge request's head is not one.
LOCAL_REF_NAMESPACE: Final = "refs/council/merge-requests/"

_NUMBER = "([1-9][0-9]*)"


def _ref_regex(fmt: str, number: str) -> str:
    return re.escape(fmt).replace(re.escape("{number}"), number)


#: One alternative per forge that keeps heads in the target — the shape git names a missing
#: head in too (``clone_repo``).
HEAD_REF_PATTERN: Final = "|".join(
    _ref_regex(fmt, "[1-9][0-9]*") for fmt in sorted(_HEAD_REF_FORMATS.values())
)

#: Each forge's head-ref grammar, the number captured, beside the line prefix it maps to.
_HEAD_REFS: Final = tuple(
    (re.compile("^" + _ref_regex(fmt, _NUMBER) + "$"), FORGE_PROVIDERS[key].fork_line_prefix)
    for key, fmt in sorted(_HEAD_REF_FORMATS.items())
)
_LINE = re.compile(
    "^(" + "|".join(re.escape(spec.fork_line_prefix) for spec in FORGE_PROVIDERS.values())
    + ")/" + _NUMBER + "$",
)


def head_ref_of(provider: str, number: int) -> str:
    """The forge's ref for merge request ``number``'s head, e.g. ``refs/pull/53258/head``.

    ``""`` for a number no merge request can have (0 or below): the value is read off a forge
    payload, and one odd element must not cost the parse of a whole listing — an empty head ref
    already means "no line of its own" to :func:`review_line`. ``""`` too for a forge whose
    target repository keeps no ref for a merge request's head (``head_ref_format`` empty): there
    the head is reached in the repository it lives in. A provider that is not a forge is a
    caller's mistake, not the forge's, and raises.
    """
    if provider not in FORGE_PROVIDERS:
        msg = f"provider {provider!r} is not a forge Council knows merge request heads of"
        raise ValueError(msg)
    template = _HEAD_REF_FORMATS.get(provider)
    if template is None or number <= 0:
        return ""
    return template.format(number=number)


def fork_line_of(provider: str, number: int) -> str:
    """The line of merge request ``number`` from a fork, by number alone: ``pull-requests/7``.

    For a forge whose target keeps no ref for the head (Bitbucket): the line every other forge
    derives from its head ref, named the same way (``fork_line_prefix``), so the two roads cannot
    name one merge request twice. ``""`` for a number no merge request can have; a provider that is
    not a forge raises, as in :func:`head_ref_of`.
    """
    spec = FORGE_PROVIDERS.get(provider)
    if spec is None:
        msg = f"provider {provider!r} is not a forge Council knows merge request lines of"
        raise ValueError(msg)
    return f"{spec.fork_line_prefix}/{number}" if number > 0 else ""


#: The schemes a fork's head may be fetched over: Council's own two (ADR-025 — never SSH), and
#: ``file`` so a test's forks on disk can stand in for a forge's.
_FETCHABLE_SCHEMES: Final = frozenset({"https", "http", "file"})
_DEFAULT_PORTS: Final = {"https": 443, "http": 80}


def _origin_of(url: str) -> tuple[str, str, int | None] | None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _FETCHABLE_SCHEMES:
        return None
    return scheme, (parts.hostname or "").lower(), port or _DEFAULT_PORTS.get(scheme)


def fork_shares_the_host(fork_url: str, repository_url: str) -> bool:
    """Whether a fork's head may be fetched with the repository's credential (ADR-213).

    The credential Council mints is the REPOSITORY's: sent with a fetch to another host, it would
    be handed to whoever answers there. So the fork must sit on the repository's scheme, host and
    port — a user name in either address is not part of it. Anything that cannot be read as such
    an address, an SSH one included, is no evidence and is refused.
    """
    fork, repository = _origin_of(fork_url), _origin_of(repository_url)
    return fork is not None and fork == repository


def line_of_head_ref(ref: str) -> str:
    """The Council line of a forge head ref: ``refs/pull/53258/head`` → ``pull/53258``.

    Any other shape is refused rather than guessed — ``refs/pull/<n>/merge`` is GitHub's test
    merge, not the head, and a line built from it would review a commit nobody pushed.
    """
    for grammar, prefix in _HEAD_REFS:
        match = grammar.match(ref)
        if match is not None:
            return f"{prefix}/{match.group(1)}"
    msg = f"not a merge request head ref: {ref!r}"
    raise ValueError(msg)


def review_line(
    *, source_branch: str, source_is_fork: bool, head_ref: str, fork_line: str = "",
) -> str:
    """The line Council reviews a merge request on.

    A merge request from the repository itself keeps its source branch: that branch is already a
    line. One from a fork gets the line of its head ref; where the target keeps no head ref, the
    ``fork_line`` the adapter named (:func:`fork_line_of`) when it could name the fork the head is
    fetched from. A fork with neither has NO line (``""``) rather than its source branch, which
    names nothing in this repository — or, worse, names one of its own branches. A ``fork_line``
    that is not a merge-request line is refused the same way, never taken as a branch.
    """
    if not source_is_fork:
        return source_branch
    try:
        return line_of_head_ref(head_ref)
    except ValueError:
        return fork_line if merge_request_number(fork_line) else ""


def listed_line(*, line: str, source_branch: str, source_is_fork: bool) -> str:
    """The line a merge request READ OFF A LISTING is reviewed on.

    forge-service puts the answer of :func:`review_line` on the wire as ``line``. A peer older than
    that field sends none, and every merge request it lists was, in its world, reviewed on its
    source branch — so an empty ``line`` from a merge request NOT marked as a fork falls back to
    ``source_branch``. An empty ``line`` on a fork is the new peer saying "no line", and it stays
    empty: the fork's branch name names nothing in this repository.
    """
    if line or source_is_fork:
        return line
    return source_branch


def change_named_by(line: str) -> str:
    """How the forge a merge-request line belongs to names it — ``pull request #7``,
    ``merge request !9`` — or ``""`` for an ordinary branch. The line's prefix names its forge."""
    match = _LINE.match(line)
    if match is None:
        return ""
    spec = next(spec for spec in FORGE_PROVIDERS.values() if spec.fork_line_prefix == match.group(1))
    return f"{spec.change_noun} {spec.change_sigil}{match.group(2)}"


def merge_request_number(line: str) -> int:
    """The merge request a line belongs to, or ``0`` for an ordinary branch."""
    match = _LINE.match(line)
    return int(match.group(2)) if match else 0


def local_ref_of(line: str) -> str:
    """Where Council's clone keeps a merge-request line's head."""
    if not merge_request_number(line):
        msg = f"not a merge-request line: {line!r}"
        raise ValueError(msg)
    return f"{LOCAL_REF_NAMESPACE}{line}"


def line_of_local_ref(ref: str) -> str:
    """The merge-request line a clone ref holds, or ``""`` for any other ref."""
    if not ref.startswith(LOCAL_REF_NAMESPACE):
        return ""
    line = ref[len(LOCAL_REF_NAMESPACE):]
    return line if merge_request_number(line) else ""


__all__ = [
    "HEAD_REF_PATTERN",
    "LOCAL_REF_NAMESPACE",
    "change_named_by",
    "fork_line_of",
    "fork_shares_the_host",
    "head_ref_of",
    "line_of_head_ref",
    "line_of_local_ref",
    "listed_line",
    "local_ref_of",
    "merge_request_number",
    "review_line",
]
