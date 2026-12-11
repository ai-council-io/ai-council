"""The git forges Council works with — one list, read by every service (ADR-213).

What this does NOT hold: how a forge is reached. Endpoints, payload shapes, pagination,
the username a push token goes under — all of that is the adapter's, inside
forge-service. This module carries only what more than one service must agree on: which
keys are forges, how a person connects one, whether it needs the address of an instance,
what a change request is called there, how a merge request from a fork is named as a
Council line, and how a note Council publishes there hides the line that names its findings.

Why it exists: the pair ``("gitlab", "github")`` used to be spelled out by hand in about
twenty places across eight services, the UI and five database CHECK constraints, and
several readers decided "not GitLab, therefore GitHub" or "not a forge I listed,
therefore local" — so a third forge would have been routed down another forge's road or
treated as a directory on disk, with no error anywhere. Python readers now derive their
sets from :data:`FORGE_PROVIDERS`; the readers that cannot import it — the CHECK a
migration writes, the TypeScript mirror — are compared against it by
``tests/unit/test_shared/test_forge_providers_are_one_list.py``, which also refuses a new
hand-written list of provider names anywhere in the source.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType


class ConnectStyle(StrEnum):
    """What the forge sends a person back to Council with after they connect."""

    #: An OAuth authorization-code redirect: ``?code=…&state=…``.
    OAUTH_CODE = "oauth_code"
    #: A GitHub App setup redirect: ``?installation_id=…&state=…``.
    APP_INSTALLATION = "app_installation"


class NoteMarker(StrEnum):
    """How a line is written into a note on this forge that nobody reading the note sees.

    Council ends every note it publishes with such a line, naming the findings the note holds
    (the merge request is the publication journal, ADR-156).
    """

    #: An HTML comment — GitLab and GitHub drop it from the rendered note.
    HTML_COMMENT = "html_comment"
    #: A CommonMark link reference definition, ``[//]: # (…)``: it defines a link nothing uses,
    #: and renders as nothing. For a forge that escapes HTML, where a comment would be shown as
    #: text — Bitbucket; its rendering of the definition was not measured on a live Bitbucket.
    LINK_REFERENCE = "link_reference"


class AuthMethod(StrEnum):
    """How a user's credential for a forge came to exist."""

    #: The user registered an OAuth application on the forge and connected through it.
    OAUTH_APP = "oauth_app"
    #: The user pasted a token the forge issued to them.
    PERSONAL_TOKEN = "personal_token"
    #: The deployment's App is installed on the user's account or organisation.
    APP_INSTALLATION = "app_installation"


@dataclass(frozen=True, slots=True)
class ForgeProvider:
    """One forge as every service must see it."""

    key: str
    display_name: str
    connect_style: ConnectStyle
    auth_methods: frozenset[AuthMethod]
    #: Whether a user's credential names the instance it was issued by (a self-hosted
    #: GitLab, a Bitbucket Data Center); ``False`` where the deployment knows it.
    needs_instance_url: bool
    #: What the form pre-fills when the instance has one public address; ``""`` otherwise.
    default_instance_url: str
    #: What the forge calls a change request, and the sign it numbers them with.
    change_noun: str
    change_sigil: str
    #: The first segment of the Council line a merge request from a fork is reviewed on
    #: (``pull`` → ``pull/53258``). Distinct per forge, so a line names its forge.
    fork_line_prefix: str
    #: The ref the target repository keeps a merge request's head under, with
    #: ``{number}`` in it — ``""`` when the target keeps none and the head has to be
    #: fetched from the repository it lives in.
    head_ref_format: str
    #: How a published note carries the line naming its findings without showing it.
    note_marker: NoteMarker
    #: Whether a comment on a line of a change is placed by the three commits the forge names
    #: for it (``diff_refs``: base, start, head) — without them such a forge refuses the place.
    places_line_comments_by_diff_refs: bool


FORGE_PROVIDERS: Mapping[str, ForgeProvider] = MappingProxyType({
    "gitlab": ForgeProvider(
        key="gitlab", display_name="GitLab", connect_style=ConnectStyle.OAUTH_CODE,
        auth_methods=frozenset({AuthMethod.OAUTH_APP}),
        needs_instance_url=True, default_instance_url="",
        change_noun="merge request", change_sigil="!",
        fork_line_prefix="merge-requests",
        head_ref_format="refs/merge-requests/{number}/head",
        note_marker=NoteMarker.HTML_COMMENT,
        places_line_comments_by_diff_refs=True,
    ),
    # One provider, two editions: the cloud at bitbucket.org and a Data Center a company runs.
    # Which one answers is read from the instance's address (forge-service), never stored.
    # The target repository keeps no ref a fork's head can be fetched from — Data Center's
    # ``refs/pull-requests/<n>/from`` is an internal detail Atlassian says moves without
    # notice, Cloud has none — so the head is fetched from the fork itself.
    "bitbucket": ForgeProvider(
        key="bitbucket", display_name="Bitbucket", connect_style=ConnectStyle.OAUTH_CODE,
        auth_methods=frozenset({AuthMethod.OAUTH_APP, AuthMethod.PERSONAL_TOKEN}),
        needs_instance_url=True, default_instance_url="https://bitbucket.org",
        change_noun="pull request", change_sigil="#",
        fork_line_prefix="pull-requests",
        head_ref_format="",
        # Bitbucket escapes HTML in a comment, so an HTML comment would be shown to every reader.
        note_marker=NoteMarker.LINK_REFERENCE,
        places_line_comments_by_diff_refs=False,
    ),
    "github": ForgeProvider(
        key="github", display_name="GitHub", connect_style=ConnectStyle.APP_INSTALLATION,
        auth_methods=frozenset({AuthMethod.APP_INSTALLATION}),
        needs_instance_url=False, default_instance_url="",
        change_noun="pull request", change_sigil="#",
        fork_line_prefix="pull",
        head_ref_format="refs/pull/{number}/head",
        note_marker=NoteMarker.HTML_COMMENT,
        places_line_comments_by_diff_refs=False,
    ),
})

#: How a ``forge_credential`` row says its user connects — the methods that need a row of the
#: user's own. An App installation is the deployment's and lives in ``forge_installation``.
CREDENTIAL_AUTH_METHODS: frozenset[AuthMethod] = frozenset(
    {AuthMethod.OAUTH_APP, AuthMethod.PERSONAL_TOKEN},
)

#: The forge keys, for a membership check.
FORGE_PROVIDER_KEYS: frozenset[str] = frozenset(FORGE_PROVIDERS)

#: The provider of a project whose code is a directory Council reads, not a forge.
LOCAL_PROVIDER = "local"

#: Every value a repository's ``provider`` may hold.
PROJECT_PROVIDER_KEYS: frozenset[str] = FORGE_PROVIDER_KEYS | {LOCAL_PROVIDER}


def is_forge(provider: str | None) -> bool:
    """Whether ``provider`` names a forge (as opposed to ``local`` or nothing)."""
    return provider is not None and provider in FORGE_PROVIDERS


def forge_provider(key: str) -> ForgeProvider:
    """The forge named ``key``; ``KeyError`` naming the known ones for anything else."""
    try:
        return FORGE_PROVIDERS[key]
    except KeyError:
        msg = f"unknown forge provider {key!r}; expected one of {sorted(FORGE_PROVIDERS)}"
        raise KeyError(msg) from None


def forge_names(keys: Iterable[str] = FORGE_PROVIDERS) -> str:
    """``"'github' | 'gitlab'"`` — the keys as a sentence about what is accepted."""
    return " | ".join(f"'{key}'" for key in sorted(keys))


def provider_check_sql(*, extra: Iterable[str] = ()) -> str:
    """The ``provider IN (...)`` clause a CHECK constraint over the forges spells.

    ``extra`` adds the non-forge values a table also holds — ``local`` on repositories,
    ``google_drive`` on the OAuth tables document sources share.
    """
    values = sorted(set(FORGE_PROVIDERS) | set(extra))
    return "provider IN (" + ", ".join(f"'{value}'" for value in values) + ")"


def auth_method_check_sql() -> str:
    """The ``auth_method IN (...)`` clause the ``forge_credential`` CHECK spells."""
    values = sorted(str(method) for method in CREDENTIAL_AUTH_METHODS)
    return "auth_method IN (" + ", ".join(f"'{value}'" for value in values) + ")"


__all__ = [
    "CREDENTIAL_AUTH_METHODS",
    "FORGE_PROVIDERS",
    "FORGE_PROVIDER_KEYS",
    "LOCAL_PROVIDER",
    "PROJECT_PROVIDER_KEYS",
    "AuthMethod",
    "ConnectStyle",
    "ForgeProvider",
    "auth_method_check_sql",
    "forge_names",
    "forge_provider",
    "is_forge",
    "provider_check_sql",
]
