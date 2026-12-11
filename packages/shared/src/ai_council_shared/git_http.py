"""Shared git config for HTTPS transfers to the forge (clone / fetch / ls-remote
/ push).

A self-hosted GitLab behind nginx (observed on a production forge) RESETS large
transfers mid-pack over HTTP/2 — ``gnutls_handshake(): The TLS connection was
non-properly terminated``, ``curl 56 GnuTLS recv error``, ``fetch-pack:
unexpected disconnect while reading sideband packet``, ``early EOF`` — even
though ICMP at the full 1500 MTU passes cleanly (so it's the HTTP/2 ↔ proxy
interaction, not the link). Pinning HTTP/1.1 makes the very same large repos
transfer end-to-end (verified by hand on that forge); the larger curl buffer
helps the request side (push / large want-have negotiation).

Single source of truth so EVERY forge-network git invocation across the agent
and orchestrator stays consistent — pass the result as ``-c`` flags BEFORE the
git verb so they cover whatever the subprocess triggers.
"""
from __future__ import annotations

from typing import Final

# 500 MiB — matches git's common "large repo" guidance; only the request side
# buffers, so it's cheap for clone/fetch and meaningful for push.
_POST_BUFFER_BYTES: Final[int] = 524_288_000


def resilient_git_http_args() -> list[str]:
    """``-c`` args that harden a forge HTTPS transfer against an HTTP/2 reverse
    proxy resetting the pack stream. Place between ``git`` and the verb."""
    return [
        "-c", "http.version=HTTP/1.1",
        "-c", f"http.postBuffer={_POST_BUFFER_BYTES}",
    ]


#: Environment variables the helper below reads. The secret never reaches
#: ``argv`` (visible in ``ps`` to every user on the box) and never reaches a
#: file on disk — it lives only in the child's address space and dies with it.
GIT_USER_ENV: Final[str] = "AI_COUNCIL_GIT_USERNAME"
GIT_TOKEN_ENV: Final[str] = "AI_COUNCIL_GIT_TOKEN"


def credential_helper_args(username: str, token: str) -> list[str]:
    """``-c`` args that make the JIT-minted token the ONLY credential git tries.

    ``git`` collects every configured ``credential.helper`` and asks them in
    order, stopping at the first that answers. A ``-c`` entry APPENDS to that
    list, so an ambient helper — ``store``, ``osxkeychain``, ``libsecret``, a
    corporate wrapper — is asked FIRST and a short-lived token handed in here is
    never reached. The empty value clears everything configured so far, which is
    why it comes before ours.

    Both halves of ADR-024/025 depend on it. Observed 2026-08-05: a workspace
    task died with ``HTTP Basic: Access denied`` while a token minted seconds
    later proved good against the same repository — the host carried
    ``credential.helper store`` and a stale ``~/.git-credentials`` entry
    answered first. Proved by injecting a deliberately INVALID token and
    watching the operation succeed anyway. The same chain also PERSISTS a
    successful exchange, writing a one-operation token to disk.

    Empty credentials return no args at all: half a credential is not a
    credential, and emitting the reset alone would disable the operator's
    ambient auth for a public repo that legitimately relies on it.

    Place the result between ``git`` and the verb.
    """
    if not username or not token:
        return []
    return [
        "-c", "credential.helper=",
        "-c", (
            "credential.helper="
            f"!f(){{ echo username=${GIT_USER_ENV}; "
            f"echo password=${GIT_TOKEN_ENV}; }}; f"
        ),
    ]


def identity_url_rewrite_args(*urls: str) -> list[str]:
    """``-c`` args pinning each URL to itself, defeating ambient rewrites.

    ADR-025: every forge operation runs over HTTPS with a JIT-minted token and
    must NEVER be silently re-routed to SSH by a ``url."git@<host>:".insteadOf
    "https://<host>/"`` rewrite in the runtime's git config. git resolves the
    rewrite tables by the LONGEST matching value, so an identity entry for the
    full URL always wins over a shorter host-prefix rewrite: the URL maps to
    itself and stays HTTPS, while every other ambient setting (TLS CA for a
    self-hosted forge, proxy, credential helper, user identity) is preserved.
    That is why this exists instead of ``GIT_CONFIG_GLOBAL=/dev/null``, which
    would also drop a private CA and break the clone it was meant to save.

    BOTH tables are pinned. ``insteadOf`` rewrites every URL; ``pushInsteadOf``
    is a SEPARATE table consulted only when pushing, and an operator who wants
    "read over HTTPS, write over SSH" sets exactly that one. Pinning only the
    first would leave the push path hijackable — the 2026-08-21 incident in
    reverse.

    Pass the URL git will actually resolve. For an operation named by REMOTE
    (``git push origin``, ``git fetch origin``) that is the RAW
    ``remote.<name>.url`` / ``remote.<name>.pushurl`` from the repo's config —
    remote names are resolved to their URL and THEN rewritten, so naming a
    remote is not immunity. Read those with ``git config --get``, never with
    ``git remote get-url``: the latter returns the already-rewritten URL, and
    pinning that would pin the very SSH form we are defending against.

    Empty strings are skipped. Place the result between ``git`` and the verb.
    """
    args: list[str] = []
    for url in urls:
        if not url:
            continue
        args.extend([
            "-c", f"url.{url}.insteadOf={url}",
            "-c", f"url.{url}.pushInsteadOf={url}",
        ])
    return args


#: Substrings (case-insensitive) marking a PERMANENT remote-git failure that no
#: retry can fix: the operation reached an SSH endpoint and tripped host-key /
#: public-key checks. Under systemd there is no TTY to accept an unknown host
#: key and ``known_hosts`` is typically unseeded, so this can only ever fail.
#: It matters that these take PRECEDENCE over the transient classifier: ``could
#: not read from remote repository`` co-occurs with a host-key failure and is a
#: transient pattern, which is how the 2026-06-22 clone incident burned three
#: retries while hiding the real cause.
PERMANENT_REMOTE_ERROR_PATTERNS: Final[tuple[str, ...]] = (
    "host key verification failed",
    "permission denied (publickey",
    "no matching host key type",
    "remote host identification has changed",
)


def is_permanent_remote_error(stderr: str) -> bool:
    """True when *stderr* is an SSH host-key / auth failure retry cannot fix."""
    lowered = stderr.lower()
    return any(pat in lowered for pat in PERMANENT_REMOTE_ERROR_PATTERNS)


#: Substrings (case-insensitive) of the ONE Windows failure whose git wording
#: names no cause: schannel could not reach the certificate-revocation server,
#: waited out its ~66 s timeout and tore the handshake down. git prints only
#: "server closed abruptly (missing close_notify)"; curl, on the very same
#: condition, prints CRYPT_E_REVOCATION_OFFLINE and says why.
#:
#: Both strings were OBSERVED (Windows dotnet-fw worker, release-2026-08-21-0111,
#: 2026-08-24 — git once, curl five times out of five). Nothing here is added by
#: analogy: a pattern nobody has seen matches failures nobody has measured.
REVOCATION_CHECK_ERROR_PATTERNS: Final[tuple[str, ...]] = (
    "missing close_notify",
    "crypt_e_revocation",
)


def is_revocation_check_failure(stderr: str) -> bool:
    """True when the TLS handshake died on an unreachable revocation server.

    TRANSIENT, not permanent — and that is the whole point. Windows caches
    "revocation server offline" after the first failure, so the next attempt
    gets through; classifying it permanent would preserve the outage it is
    meant to explain.
    """
    lowered = stderr.lower()
    return any(pat in lowered for pat in REVOCATION_CHECK_ERROR_PATTERNS)


#: Operator-facing remedy for the failure above. Written to survive being read
#: ALONE, on an analysis card at a customer site, by someone who has not seen
#: this module: it names the knob, the mechanism that actually carries it into
#: the container, and the trap that looks like it would.
REVOCATION_CHECK_REMEDY_HINT: Final[str] = (
    "The TLS handshake failed because this machine could not reach the "
    "certificate-revocation server (usually ctldl.windowsupdate.com over port "
    "80) — not because the forge or the network is down. Preferred fix: allow "
    "that outbound access; run `certutil -URLCache * | Select-String http` in "
    "the container to see the exact addresses. Otherwise disable the check for "
    "git by declaring GIT_CONFIG_COUNT=1, "
    "GIT_CONFIG_KEY_0=http.schannelCheckRevoke, GIT_CONFIG_VALUE_0=false in the "
    "worker's compose `environment:` block — putting them in .env does NOT "
    "reach the container."
)


#: Substrings (case-insensitive) marking a TRANSIENT remote failure — the same
#: operation has a real chance of succeeding on the next attempt. The opposite
#: category (auth rejected, branch not found, a validation guard) is absent on
#: purpose: retrying those only delays an answer the caller has to act on.
#:
#: One home for one question. Before this module owned it the orchestrator and
#: the agent each carried their own list under their own name, which is why a
#: grep for one name reports the other as absent.
TRANSIENT_REMOTE_ERROR_PATTERNS: Final[tuple[str, ...]] = (
    # git/HTTP transport blips
    "Recv failure",
    "Connection reset by peer",
    "Connection refused",
    "Could not resolve host",
    "Temporary failure in name resolution",
    "Operation timed out",
    "Connection timed out",
    "Failed to connect",
    "could not read Username",  # HTTP 401 from a flaky proxy that swallowed creds
    "gnutls_handshake() failed",
    # Newer git+GnuTLS phrasing for a connection dropped mid-handshake (or
    # mid-recv): "GnuTLS, handshake failed: The TLS connection was non-properly
    # terminated." / "GnuTLS recv error (-110): ... non-properly terminated."
    # Flaky-link symptoms that usually succeed on retry — distinct from a
    # permanent TLS error such as certificate verification, whose text differs.
    "non-properly terminated",
    "OpenSSL SSL_read",
    "SSL_ERROR_SYSCALL",
    "Empty reply from server",
    "The remote end hung up unexpectedly",
    "early EOF",
    "RPC failed",
    "HTTP/2 stream",
    # Windows/schannel, measured 2026-08-24: the revocation check could not
    # reach its server, so the handshake was torn down after its ~66 s timeout.
    # Transient because Windows then CACHES "revocation server offline" and the
    # next attempt gets through — see REVOCATION_CHECK_REMEDY_HINT below.
    *REVOCATION_CHECK_ERROR_PATTERNS,
    # gRPC transport status from forge/state-service
    "ConnectTimeout",
    "UNAVAILABLE",
    "DEADLINE_EXCEEDED",
)


def is_transient_remote_error(message: str) -> bool:
    """True when *message* looks like a transport blip worth one more attempt.

    Matched case-insensitively on substring: git wraps its diagnostic in
    surrounding text (``fatal: unable to access '...': Recv failure: Connection
    reset by peer``) and the indicative fragment is what we can spot.

    Permanence is checked FIRST and always wins. ``could not read from remote
    repository`` co-occurs with every SSH host-key failure and looks transient,
    so without this precedence a rewrite that routed the operation to SSH burns
    the whole retry budget while hiding its own cause — the 2026-06-22 incident.
    """
    if not message:
        return False
    if is_permanent_remote_error(message):
        return False
    lowered = message.lower()
    return any(needle.lower() in lowered for needle in TRANSIENT_REMOTE_ERROR_PATTERNS)


#: Operator-facing remedy for the only condition that routes an ADR-025 HTTPS
#: operation to SSH. Appended to every permanent-failure message so the person
#: reading the toast is told what to change, not just that something broke.
INSTEADOF_REMEDY_HINT: Final[str] = (
    "The agent talks to the forge over HTTPS (ADR-025) but git routed this to "
    "SSH — a `url.git@<host>:.insteadOf=https://<host>/` (or `pushInsteadOf`) "
    "rewrite in the git config of the user running this operation is "
    "overriding it. Remove it: `git config --global --unset-all "
    "'url.git@<host>:.insteadOf'` for that user."
)


__all__ = [
    "INSTEADOF_REMEDY_HINT",
    "PERMANENT_REMOTE_ERROR_PATTERNS",
    "REVOCATION_CHECK_ERROR_PATTERNS",
    "REVOCATION_CHECK_REMEDY_HINT",
    "TRANSIENT_REMOTE_ERROR_PATTERNS",
    "credential_helper_args",
    "identity_url_rewrite_args",
    "is_permanent_remote_error",
    "is_revocation_check_failure",
    "is_transient_remote_error",
    "resilient_git_http_args",
]
