"""Agent-side helper: fetch a short-lived ``git push`` credential JIT.

T8.3.1.b — wraps the agent-initiated `request_push_credential` op
(T8.3.0.b dispatcher + T8.3.0.c hub + T8.3.1.a Council handler) into
a single async function that op handlers (T8.3.2 Push) call right
before they run ``git push``.

Returns a small ``PushCredential`` dataclass so the op handler doesn't
have to import the proto envelope just to pluck three fields out.
``expires_at`` flattened to seconds (int) for handler convenience —
the proto Timestamp wrapper is irrelevant once we're past the wire.

Failure paths surface verbatim so op handlers can map them to their
own UX:
  * ``NoActiveStreamError`` — caller passed ``dispatcher=None``
    (StreamClient.current_dispatcher is None outside an active session,
    e.g. between reconnects). Loud failure; never silent fallback.
  * ``AgentRpcError`` — Council returned non-empty error (forge down,
    user not connected to forge, repo not in installation scope, ...).
    Original Council-side message preserved.
  * ``AgentRpcTimeoutError`` — local timeout exceeded (default 60s).
    Same as any other agent-initiated RPC.
  * ``ValueError`` — local fail-fast on empty provider /
    provider_repo_id (mirrors handler factory contract).
  * ``RuntimeError`` — defensive: success response from Council with
    no `request_push_credential` payload set (agent contract violation).
"""
from __future__ import annotations

from dataclasses import dataclass

from ai_council_proto.ai_council.agent.v1 import (
    RequestPushCredentialRequest,
)

from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher


@dataclass(frozen=True)
class PushCredential:
    """Short-lived ``git push`` credential, ready for credential helper.

    Frozen because there's no good reason to mutate after Council
    issued it; pinning it down keeps it cache/log-safe.
    """

    username: str
    token: str
    # Epoch seconds. Informational — push circuit (<30s) is much
    # shorter than any forge token TTL (1h GitHub / ~2h GitLab).
    expires_at_seconds: int


class NoActiveStreamError(RuntimeError):
    """Raised when ``fetch_push_credential`` is called with no
    dispatcher attached.

    Production caller pattern:
        dispatcher = stream_client.current_dispatcher
        if dispatcher is None:
            raise NoActiveStreamError(...)
        creds = await fetch_push_credential(dispatcher=dispatcher, ...)

    Or pass through and let the helper raise — same outcome.
    """


async def fetch_push_credential(
    *,
    dispatcher: AgentRpcDispatcher | None,
    provider: str,
    provider_repo_id: str,
    task_id: str = "",
) -> PushCredential:
    """Mint a JIT push credential via the agent-initiated RPC.

    Args:
        dispatcher: Active session dispatcher from
            ``StreamClient.current_dispatcher``. ``None`` raises
            ``NoActiveStreamError``.
        provider: ``"gitlab"`` or ``"github"`` — matches the task's
            forge provider.
        provider_repo_id: Forge-side repo id (numeric on GitLab,
            ``owner/name`` on GitHub).
        task_id: The task pushing. Council then pushes with the task OWNER's forge
            connection (RN-3.1); without it, the machine owner's.
    """
    if dispatcher is None:
        msg = (
            "no active ControlChannel session — agent is between "
            "reconnects. Caller should retry once stream re-establishes."
        )
        raise NoActiveStreamError(msg)
    if not provider:
        msg = "provider is required (the forge the repository lives on)"
        raise ValueError(msg)
    if not provider_repo_id:
        msg = "provider_repo_id is required"
        raise ValueError(msg)

    response = await dispatcher.call(
        request_push_credential=RequestPushCredentialRequest(
            provider=provider, provider_repo_id=provider_repo_id, task_id=task_id,
        ),
    )

    # betterproto raises AttributeError when accessing an unset oneof
    # field, rather than returning None. Catch and convert to a
    # RuntimeError so this surfaces uniformly with the other defensive
    # paths.
    try:
        payload = response.request_push_credential
    except AttributeError as exc:
        msg = (
            "agent_rpc_response.request_push_credential missing on "
            "success path — agent-gateway contract violation"
        )
        raise RuntimeError(msg) from exc
    if payload is None:
        msg = (
            "agent_rpc_response.request_push_credential set to None on "
            "success path — agent-gateway contract violation"
        )
        raise RuntimeError(msg)

    return PushCredential(
        username=payload.username,
        token=payload.token,
        expires_at_seconds=payload.expires_at.seconds,
    )
