"""What a saved GitHub credential IS, told from its shape — for the sentence a 401 shows.

What it does NOT do, by construction: judge a value GitHub ACCEPTED (a personal access token
from before 2021 has the same 40-hex shape as a client secret and still works), or refuse
anything at save time. It only explains a refusal GitHub has already given, and it never
repeats the value: the sentence is built from the shape alone.

GitHub prefixes every token it issues with its kind — ``github_pat_``, ``ghp_``, ``gho_``,
``ghu_``, ``ghs_``, ``ghr_`` (https://github.blog/2021-04-05-behind-githubs-new-authentication-
token-formats/) — so a value GitHub refused can be named without being shown. Measured
2026-09-28: the value saved as the ticket token was the GitHub App's client secret, 40 hex
characters with no prefix, copied from the App page the admin had just been on. GitHub
answered ``401 Bad credentials``, and the page said "rejected the token … update the token",
which is no help to someone who believes they saved the token.
"""

from __future__ import annotations

from dataclasses import dataclass

_PERSONAL_ACCESS_TOKENS: tuple[tuple[str, str], ...] = (
    ("github_pat_", "fine-grained personal access token"),
    ("ghp_", "classic personal access token"),
)
_OTHER_GITHUB_TOKENS: tuple[tuple[str, str], ...] = (
    ("gho_", "an OAuth app's access token"),
    ("ghu_", "a GitHub App's user access token"),
    ("ghs_", "a GitHub App installation token"),
    ("ghr_", "a GitHub App refresh token"),
)
_HEX = frozenset("0123456789abcdef")
#: GitHub's client secrets (GitHub Apps and OAuth apps alike) are 40 lowercase hex characters.
_CLIENT_SECRET_LENGTH = 40


@dataclass(frozen=True, slots=True)
class CredentialShape:
    """What a saved value looks like — never the value itself."""

    #: A noun phrase for the sentence ("fine-grained personal access token", …).
    kind: str
    is_personal_access_token: bool


def credential_shape(token: str) -> CredentialShape:
    for prefix, kind in _PERSONAL_ACCESS_TOKENS:
        if token.startswith(prefix):
            return CredentialShape(kind, is_personal_access_token=True)
    for prefix, kind in _OTHER_GITHUB_TOKENS:
        if token.startswith(prefix):
            return CredentialShape(kind, is_personal_access_token=False)
    if len(token) == _CLIENT_SECRET_LENGTH and set(token) <= _HEX:
        return CredentialShape(
            "40 hexadecimal characters with no GitHub token prefix — the shape of a GitHub "
            "App's or OAuth app's client secret",
            is_personal_access_token=False,
        )
    return CredentialShape("", is_personal_access_token=False)


def token_page(web_host: str) -> str:
    """Where a person makes a personal access token on this GitHub."""
    return f"https://{web_host}/settings/personal-access-tokens/new"


def rejected_token_sentence(shape: CredentialShape, web_host: str) -> str:
    """The whole sentence for a 401: what GitHub said, what was saved, what to do next."""
    replace = "save it with Update in Settings → Ticket Sources → GitHub"
    page = token_page(web_host)
    if shape.is_personal_access_token:
        return (
            f"GitHub at {web_host} does not accept the saved {shape.kind} (HTTP 401): it has "
            f"expired or been revoked, or was not copied whole. Generate a new one at {page} "
            f"and {replace}."
        )
    what = (
        f"it is {shape.kind}, not a personal access token"
        if shape.kind
        else "it does not look like a GitHub token"
    )
    return (
        f"GitHub at {web_host} does not accept the saved value as a token (HTTP 401): {what}. "
        f"A personal access token starts with github_pat_ (ghp_ for a classic one) — generate "
        f"one at {page} and {replace}."
    )
