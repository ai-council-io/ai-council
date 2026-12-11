"""Typed forge-service errors that need distinct caller handling.

Kept in a tiny dedicated module so both the token providers (which raise)
and the gRPC servicer (which translates to a status the api-gateway can
map to an actionable UI state) can import it without a circular dependency.
"""
from __future__ import annotations

import httpx
from ai_council_shared.forge_providers import forge_provider


class ForgeReauthRequiredError(Exception):
    """The user's forge connection can no longer mint a usable token.

    Raised when a refresh-token exchange returns ``invalid_grant`` (the
    refresh token is expired / revoked / rotated away), or when there is
    no token / no refresh token on file at all. None of these are
    self-recoverable: OAuth requires the user to re-run the interactive
    consent flow ("reconnect"). The servicer translates this into a gRPC
    ``FAILED_PRECONDITION`` carrying the ``forge_reauth_required`` marker so
    the api-gateway can surface a "reconnect your GitLab" CTA instead of a
    generic 500.
    """

    #: Wire marker the servicer embeds in the gRPC message and the
    #: api-gateway parses back out. Format: ``forge_reauth_required:<provider>:<msg>``.
    MARKER = "forge_reauth_required"

    def __init__(self, *, provider: str, message: str) -> None:
        self.provider = provider
        self.message = message
        super().__init__(f"{self.MARKER}:{provider}:{message}")


class ForgePositionRefusedError(Exception):
    """The forge would not place a comment at the position it was given (ADR-162).

    GitLab answers 400 and GitHub 422 when a line is outside the diff, the head the
    position names is not the merge request's, or a renamed file's old path is
    missing. Nothing was posted. Kept apart from the ordinary 4xx mapping because the
    caller has a remedy only for THIS refusal — put the finding in a general note —
    and because the forge's own words are what tell a person which of those it was.
    """

    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


def not_set_up(provider: str) -> str:
    """The sentence for a forge this user has not set up — one source for every road that meets it.

    Test connection, Connect, the code exchange on the callback and the adapter factory all end
    here. It names WHERE to set the forge up, not the values one way of connecting asks for: a
    forge connected by an OAuth application or by a pasted token asks for different values, each
    in the forge's own words, and the settings card names them (ADR-213). The four hand-written
    copies this replaced named them in Council's words (``client_id/secret``) and sent a person to
    a deployment ``base_url`` that has been per-user since ADR-062.
    """
    name = forge_provider(provider).display_name
    return f"{name} is not configured for this user — set it up under Settings → Git Forges → {name} first."


def forge_error_text(response: httpx.Response) -> str:
    """The forge's own words from a refusal: its ``message`` and any ``errors``.

    GitLab puts the sentence in ``message``; GitHub adds an ``errors`` list whose
    entries carry their own ``message``. Falls back to the body's text. Bounded,
    because a person reads it in a notice, not in a log.
    """
    text = ""
    try:
        payload: object = response.json()
    except ValueError:  # a body that is not JSON is read as text
        payload = None
    if isinstance(payload, dict):
        said = payload.get("message") or payload.get("error") or ""
        # Bitbucket Cloud nests its sentence: {"type": "error", "error": {"message": ...}}.
        parts = [str(said.get("message") or "") if isinstance(said, dict) else str(said)]
        for item in payload.get("errors") or []:
            detail = item.get("message") if isinstance(item, dict) else item
            if detail:
                parts.append(str(detail))
        text = ": ".join(p for p in parts if p)
    if not text:
        text = response.text
    return text[:500] or f"HTTP {response.status_code}"

