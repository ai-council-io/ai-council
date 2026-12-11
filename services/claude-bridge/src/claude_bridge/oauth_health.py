"""Is re-running ``claude`` going to help, or is this a dead credential?

The mentor-augment retry loop exists for a real, recoverable failure: an idle
OAuth access token that 401s until something triggers a refresh. Restarting
``claude`` triggers it, so retrying works — for that case.

It does not work when the credential is *dead*: expired with no refresh token,
or revoked server-side. Nothing headless can mint a new one; only an interactive
re-login restores service. Retrying then buys nothing and costs a lot —
measured 2026-07-29 on a developer VM: three attempts, ~5 minutes each, ~15
minutes before a turn that was doomed at t=0 gave up, with the real reason
("no refresh token present") visible only in a log line nobody was reading.

This module answers the one question the retry loop needs — *is retrying
futile?* — from the two places the answer can come from:

* the credentials file, **before** the first attempt (cheap, deterministic), and
* the error text, **after** an attempt (covers server-side revocation, which the
  file cannot show).

The same two answers tell the AI Chat what to say when a turn fails that way
(``signin_failure_message``): the person must read the cause and who fixes it,
not a checklist that points at the ``claude`` binary (prod, 2026-09-18).

Deliberately stdlib-only and free of ``ai_council_shared``: this ships to a
developer VM in the three-wheel agent bundle (see
``test_runner_core_import_closure.py``).
"""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from pathlib import Path

# Substrings that mean "this credential is finished". Matched
# case-insensitively against the error text ``claude`` produced.
#
# Deliberately NARROW. A bare 401 is the *recoverable* idle case the retry loop
# was built for, so it is absent here: mis-classifying it as terminal would
# reintroduce the failure this retry was added to fix. Only wording that names a
# revoked or unusable grant qualifies — when in doubt, retry.
_TERMINAL_MARKERS: tuple[str, ...] = (
    "oauth access token has been revoked",
    "refresh token has been revoked",
    "refresh token not found",
    "invalid_grant",
    "invalid refresh token",
    # claude 2.1.276 once its refresh is refused (recorded 2026-09-18 against a
    # throwaway HOME with the credentials shape prod had that day). "could not be
    # refreshed" names an unusable grant, not the idle 401 above.
    "oauth session expired and could not be refreshed",
)


#: What ``claude`` signs its requests with INSTEAD of a Claude sign-in: a key, a model
#: gateway's token (``ANTHROPIC_AUTH_TOKEN`` — set for a corporate model gateway), or a
#: cloud provider's own credentials. With any of them set the CLI
#: never consults the OAuth sign-in.
STATIC_CREDENTIAL_ENV: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
)


def default_credentials_path() -> Path:
    """Where the ``claude`` CLI keeps its OAuth credentials."""
    return Path.home() / ".claude" / ".credentials.json"


def _set(value: object) -> bool:
    return isinstance(value, str) and value.strip().lower() not in ("", "0", "false")


def static_credential(environ: Mapping[str, str], *, beside: Path) -> str:
    """The NAME of the credential ``claude`` uses instead of a Claude sign-in, or ``""``.

    Looks where the CLI looks: its process environment, then the ``env`` block and
    ``apiKeyHelper`` of ``settings.json`` in the same directory as the credentials file
    ``beside`` (on a VM a model gateway lives only there). Returns a name, never a value.

    What this does not do: say that the credential works. A wrong gateway token fails at
    the gateway, in the gateway's words; that is the turn's error to report, and a
    claude.com sign-in card would not fix it — on a closed network it cannot even be
    completed (seen 2026-10-29 on the offline local agent).
    """
    for key in STATIC_CREDENTIAL_ENV:
        if _set(environ.get(key)):
            return key
    try:
        data = json.loads((beside.parent / "settings.json").read_text())
    except (OSError, ValueError):
        return ""  # no settings, or ones the CLI itself would ignore
    if not isinstance(data, dict):
        return ""
    if _set(data.get("apiKeyHelper")):
        return "apiKeyHelper"
    env = data.get("env")
    if isinstance(env, dict):
        for key in STATIC_CREDENTIAL_ENV:
            if _set(env.get(key)):
                return key
    return ""


def credentials_unrecoverable_reason(
    *, now_ms: int | None = None, path: Path | None = None,
) -> str:
    """WHY headless auth cannot succeed, or ``""``. The cause only.

    What this does not do: say who fixes it or how. That depends on which user runs
    ``claude`` and where, which only the caller knows — ``signin_failure_message``
    composes it. And it cannot see a grant the server revoked while the file still
    looks healthy; only the error ``claude`` returns says so
    (``auth_failure_is_terminal``).

    Non-empty means: do not retry, the sign-in must be redone. Two shapes qualify:

    * the access token expired and there is no refresh token to renew it;
    * the sign-in was CLEARED — the ``claudeAiOauth`` block is there with both
      tokens emptied. claude 2.1.276 leaves exactly this after the server refuses
      its refresh (measured 2026-09-18; prod's file that day).

    Returns ``""`` — meaning "no objection", not "healthy" — for every case this
    check cannot speak to: API-key mode, no credentials file, an unparseable
    file, a bare ``expiresAt: 0`` with no token fields at all, or a token that is
    merely expired but still holds a refresh token (that one is exactly what the
    refresh path fixes).
    """
    creds = path or default_credentials_path()
    try:
        data = json.loads(creds.read_text())
    except (OSError, ValueError):
        return ""  # API-key mode / not yet authenticated — not our call to make
    oauth = data.get("claudeAiOauth")
    if not isinstance(oauth, dict):
        return ""
    if oauth.get("accessToken") == "" and oauth.get("refreshToken") == "":
        return (
            "the stored Claude sign-in holds no access token and no refresh "
            "token — claude clears both when the server refuses to refresh them"
        )
    try:
        expires_at = int(oauth.get("expiresAt", 0))
    except (TypeError, ValueError):
        return ""
    if expires_at <= 0:
        return ""
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    if expires_at > now:
        return ""  # still valid — nothing to say
    refresh = oauth.get("refreshToken")
    if isinstance(refresh, str) and refresh:
        return ""  # expired but refreshable — the refresh path handles it
    expired_for = round((now - expires_at) / 1000)
    return (
        f"the Claude OAuth access token expired {expired_for}s ago and the "
        f"credentials hold no refresh token to renew it"
    )


def signin_failure_message(cli_error: str, cause: str, *, service_user: str) -> str:
    """What a person reads when a turn failed because the sign-in is dead.

    Three parts, in the order a reader needs them: what failed (``claude``'s own
    words, unchanged — the workspace retry logic and anyone searching for the
    error still find them), why, and who does what. ``cause`` may be empty when
    only the error text knew (a grant revoked server-side); the owner and the
    action are the same either way.
    """
    why = cause or (
        f"the Claude sign-in this server runs claude with (service user "
        f"'{service_user}') is no longer accepted"
    )
    return (
        f"{cli_error}\n\n"
        f"Root cause: {why}. Nothing on this server can renew it automatically, "
        f"so every AI Chat turn fails the same way until it is replaced.\n\n"
        f"Next step: a server administrator signs in again as '{service_user}' — "
        f"`sudo -u {service_user} -H claude auth login` on the host that runs the "
        f"chat bridge — then resend the message."
    )


def auth_failure_is_terminal(error_text: str) -> bool:
    """Whether an error from ``claude`` means re-running it cannot help.

    Conservative: unknown auth failures are treated as retryable, because the
    retry loop demonstrably fixes the common idle-token 401.
    """
    lowered = error_text.lower()
    return any(marker in lowered for marker in _TERMINAL_MARKERS)
