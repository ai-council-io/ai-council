"""Forge push-credential fetch activity for the analyze-project workflow.

Used by ``AnalyzeProjectWorkflow`` (T2.5.d, ADR-024) to obtain a short-lived
``git push``/``git clone`` credential before invoking the clone activity.
``forge-service.GetPushCredential`` mints a fresh provider-specific
credential on every call (GitLab → ``oauth2`` user; GitHub → installation
token), so this activity is just a thin RPC wrapper.

Error model
-----------

Returns ``ForgeCredentialResult`` with ``error`` populated on every failure
path; never raises. The workflow inspects ``error`` to decide whether to
proceed with empty credentials (public-repo path — git just ignores the
helper output) or surface the failure.

This matches the established "errors-as-data" pattern of the clone activity
(T2.5.c) — workflows control retry/abort logic rather than relying on
Temporal's default retry policy.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import urlparse

import grpclib
from ai_council_proto.ai_council.forge.v1 import (
    ForgeServiceStub,
    GetPushCredentialRequest,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from grpclib.exceptions import StreamTerminatedError
from temporalio import activity

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

#: How long one credential mint may take, in seconds.
#:
#: The mint reaches a self-hosted forge's OAuth endpoint over a link that is often cold:
#: forge-service's httpx client allows a 60 s connect and retries the transport, and a cold
#: connect was measured at 18-33 s. 150 s covers that plus one transport retry — which is why
#: the workspace road gives the activity exactly this. The stub derives its deadline from the
#: same number, so the transport is never the cap that cuts a mint forge-service is still
#: retrying (it was: the 120 s default sat below the 150 s the workflow allowed).
#:
#: It is the MINT's budget, not whichever activity calls the helper: a refresh that mints
#: once per repository must not let one hung forge eat its whole allowance.
FORGE_CREDENTIAL_BUDGET_S = 150


@dataclass
class ForgeCredentialResult:
    """Outcome of one ``GetPushCredential`` round-trip.

    ``username`` and ``token`` are populated on success; both empty on
    failure. ``error`` carries a short human-readable diagnostic that the
    workflow can log + use to decide between public-repo fallback (clone
    with empty creds) and surfacing the failure.
    """

    username: str = ""
    token: str = ""
    error: str = ""


@activity.defn
async def get_forge_push_credential(
    user_id: str,
    provider: str,
    provider_repo_id: str,
    canonical_url: str = "",
) -> ForgeCredentialResult:
    """The ACTIVITY face of :func:`mint_forge_credential`.

    Nothing but a name Temporal can schedule. Used by roads whose CONSUMER of
    the credential runs somewhere else — `AnalyzeProjectWorkflow` hands it to a
    clone activity, `TaskLifecycleWorkflow` to a VM — so the secret has to cross
    the workflow boundary and there is no way to avoid it.

    A road whose consumer runs in the SAME process must call the helper directly
    instead: see `resolve_review_bases`, which mints and spends in one activity
    precisely so the token never becomes a Temporal payload.
    """
    return await mint_forge_credential(
        user_id, provider, provider_repo_id, canonical_url,
    )


async def mint_forge_credential(
    user_id: str,
    provider: str,
    provider_repo_id: str,
    canonical_url: str = "",
) -> ForgeCredentialResult:
    """Mint a short-lived clone/push credential via forge-service.

    A plain coroutine, deliberately: it touches no ``activity.*`` API, so it is
    callable from inside another activity as well as through the thin
    ``@activity.defn`` above. One implementation, two entry points — a second
    copy of this RPC would be a second place for the ``expected_host`` guard
    (ADR-062) to be forgotten.

    Empty ``user_id`` or ``provider_repo_id`` short-circuit to a clean
    "no creds available" result — legacy forge rows pre-T1.8.a may have
    missing ``owner_id``, in which case the caller must not be blocked with an
    error envelope. It then falls back to a public-repo clone (works for public,
    fails with auth error for private — which is the right surfacing).
    """
    expected_host = urlparse(canonical_url).hostname or "" if canonical_url else ""
    if not user_id or not provider or not provider_repo_id:
        return ForgeCredentialResult(
            error=(
                "missing identity for credential mint: "
                f"user_id={bool(user_id)} provider={provider!r} "
                f"provider_repo_id={bool(provider_repo_id)}"
            ),
        )

    stub, channel = create_stub(
        ForgeServiceStub, settings.forge_service_host,
        timeout=deadline_for_budget(FORGE_CREDENTIAL_BUDGET_S),
    )
    try:
        try:
            resp = await stub.get_push_credential(
                GetPushCredentialRequest(
                    user_id=user_id,
                    provider=provider,
                    provider_repo_id=provider_repo_id,
                    expected_host=expected_host,
                ),
            )
        except grpclib.GRPCError as exc:
            logger.warning(
                "forge GetPushCredential failed: user=%s provider=%s repo=%s status=%s msg=%s",
                user_id, provider, provider_repo_id, exc.status, exc.message,
            )
            return ForgeCredentialResult(
                error=f"forge GetPushCredential failed: {exc.status.name}: {exc.message}",
            )
        except (TimeoutError, OSError, StreamTerminatedError) as exc:
            # forge-service unreachable — DNS failure, refused connection,
            # a stream cut mid-flight. This is NOT a different kind of event
            # from forge-service answering with an error, and the module
            # contract above says this activity never raises: letting it
            # escape put a bare "Temporary failure in name resolution" on the
            # analysis page, which reads as if the user's own forge were down.
            logger.warning(
                "forge GetPushCredential unreachable: user=%s provider=%s "
                "repo=%s host=%s err=%s",
                user_id, provider, provider_repo_id,
                settings.forge_service_host, exc,
            )
            return ForgeCredentialResult(
                error=(
                    f"forge GetPushCredential unreachable at "
                    f"{settings.forge_service_host}: "
                    f"{type(exc).__name__}: {exc}"
                ),
            )
    finally:
        await close_channel_safely(channel)

    cred = resp.credential
    if not cred.username or not cred.token:
        return ForgeCredentialResult(
            error="forge returned empty credential — provider misconfigured",
        )
    return ForgeCredentialResult(username=cred.username, token=cred.token)
