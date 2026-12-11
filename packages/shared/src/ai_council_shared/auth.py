"""Canonical JWT validator for AI Council services.

Previously duplicated across claude-bridge and (with Response-returning
semantics) api-gateway.  Moved to shared in T3.6.b when the third
consumer (agent-gateway) landed — three copies was structural rot.

Contract:

* ``validate_jwt(token, secret)`` returns ``AuthInfo`` on success,
  raises ``ValueError`` on any failure (expired, malformed, unknown
  type, missing ``sub`` / missing ``vm_id`` when ``type="vm_agent"``).
* api-gateway still keeps its own Response-returning wrapper — the
  middleware contract is "return 401 Response", not "raise"; that
  call-site difference makes unification awkward and out of scope
  for T3.6.b.

Token shape (T3.1, ADR-025):

* ``type="session"`` — browser login/refresh, minted by api-gateway.
  Missing ``type`` claim defaults to ``session`` for backwards
  compatibility with tokens that predate T3.1.
* ``type="vm_agent"`` — issued by ``Settings → Developer VMs`` flow
  (T3.3) for the council-agent daemon. Must carry a non-empty
  ``vm_id`` — the claim is mandatory for per-VM gating downstream
  (agent-gateway's CouncilAgentServicer, T3.6.b).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import jwt

from ai_council_shared.blind_reading import BLIND_READING_CLAIM

JwtType = Literal["session", "vm_agent"]
_VALID_TYPES: frozenset[str] = frozenset({"session", "vm_agent"})


def _require_secret(secret: str) -> None:
    """Reject an empty signing secret before it reaches PyJWT.

    ``orchestrator`` and ``claude-bridge`` both default ``jwt_secret`` to ``""``,
    and docker-compose passes ``${AI_COUNCIL_JWT_SECRET}`` — which expands to the
    empty string when the variable is simply absent from the environment. Nothing
    on either path used to object, so a deployment that forgot the variable would
    come up healthy while signing and accepting HS256 tokens keyed on ``""``.
    Those are forgeable by anyone: the key is public knowledge.

    PyJWT 2.13 (CVE-2026-32597 / CVE-2026-48526) started raising
    ``InvalidKeyError`` on an empty HMAC key, which is what surfaced this. The
    guard lives here rather than relying on that: this is the choke point every
    service shares, and the error should name the misconfiguration rather than
    read as a library complaint.
    """
    if not secret:
        msg = (
            "JWT secret is empty — refusing to sign or verify a token with a "
            "public key. Set AI_COUNCIL_JWT_SECRET (or the service's jwt_secret) "
            "to a non-empty value."
        )
        raise ValueError(msg)


@dataclass(frozen=True)
class AuthInfo:
    """Authenticated caller information extracted from JWT.

    ``vm_id`` is populated only when ``jwt_type == "vm_agent"``; session
    tokens carry an empty string so callers can use truthy checks
    without branching on the type discriminator.

    ``role`` and ``company_id`` mirror the api-gateway login claims (ADR-041):
    the gateway's RBAC scopes every request by the caller's platform ``role``
    (``admin`` = super-admin bypass) and active ``company_id`` (tenant). A
    trusted backend that re-mints a token for this identity (e.g. the
    claude-bridge minting a per-dialog-user MCP token) MUST carry them forward,
    or the re-minted token would silently lose the caller's tenant/role and the
    gateway would scope it wrong. ``session`` tokens carry both as claims;
    ``vm_agent`` tokens carry neither (their company is resolved from the VM
    ledger downstream), so both default empty.

    ``treeless`` says the holder runs with NO working tree and no hooks — a
    Council-side batch job (ADR-055 ticket distillation, document ingest), not a
    person at a checkout. It changes exactly two things downstream: such a caller
    may write knowledge without a measured branch (the entry binds to the
    project's default branches, which is where a ticket or a document belongs),
    and its word about a branch is NOT accepted as an observation of a tree it
    does not have.

    It is a signed CLAIM rather than a header or a tool argument, and that is the
    whole point. Both of those are the caller's word, so an ordinary session
    could say it too — and the branch refusal, which exists because an edit never
    moves an anchor and a misfiling reads as healthy, would then be one sentence away from being
    opted out of by exactly the agents it protects. Only a minter holding the
    deployment signing secret can set it, and the only two that do are in-stack
    activities that KNOW they are dispatching a treeless job.

    ## What it is a boundary against, and what it is not

    Read this before relying on it. The two halves are not the same strength, and
    the difference was measured rather than assumed:

    * **Against a caller who does not hold the signing secret** — a browser
      session, an MCP client, anything arriving over the network — it is a real
      boundary: such a caller cannot produce the claim at all.
    * **Against a process running as the stack's host user it is a DECLARATION OF
      INTENT, not a control.** That user can read ``AI_COUNCIL_JWT_SECRET`` from
      ``infrastructure/.env`` (measured 2026-09-09: mode 664, owned by the host
      user) or out of a container's environment through the ``docker`` group, and
      with the secret it can mint itself any claim — ``treeless``, and equally
      ``role="admin"``, which is far more power than this. The ADR-055 host jobs
      ARE such processes.

    So nothing here restrains a host job, and nothing here ever did. What
    restrains one is the permission MODE its runner passes
    (``agent_job_worker.agent_runner.build_agent_argv``). This claim removes the
    REASON such an agent had to go wandering — a branch refusal it could not
    satisfy — and keeps the exemption away from every caller that is not that
    job. Anyone citing it as authorisation against an in-stack agent has read it
    wrong.
    """

    user_id: str
    email: str
    jwt_type: JwtType = "session"
    vm_id: str = ""
    #: A ``vm_agent`` token's ``jti`` — the ledger row it was minted around (T3.3.b). Whoever
    #: authenticates an agent asks state-service whether that row is still live (RN-5.2): a VM's
    #: token can be replaced while the VM lives. "" for every other token.
    token_jti: str = ""
    role: str = "user"
    company_id: str = ""
    treeless: bool = False
    #: The in-stack job this token was minted for (``agent_job_contract.TICKET_DISTILL_JOB``),
    #: or "" for everything else. It NAMES the speaker and authorises nothing: a host job acts
    #: as the owner of the source it works for, so without it every report the job filed was
    #: signed with that person's id (System Health → Agent impediments, 2026-09-28).
    job: str = ""
    #: The holder may read and may change nothing (ADR-195, KC-2.4): the knowledge reviewer's
    #: token. The api-gateway refuses it every method but GET/HEAD/OPTIONS outside a declared
    #: set of reading POSTs, and every permission but ``view``. It narrows the identity it rides
    #: on — the project owner's — and grants nothing of its own. The same two strengths as
    #: ``treeless``: a real boundary against a caller holding only this token (the model the
    #: token is handed to), a declaration of intent against a process that can read the
    #: signing secret.
    read_only: bool = False
    #: The branch this holder READS AS, or "" (ADR-195, KC-2.4). The reviewer has no hooks, so
    #: nothing measures a tree for it, and without this every read it makes would land on the
    #: base line while it judges a claim on another. The minter knows the line under review;
    #: the gateway answers ``session-branch`` with it, so every reading tool sees that line.
    reads_branch: str = ""
    #: The holder is not shown what the base says about supersession (ADR-195, R-KR-20): the
    #: knowledge reviewer of a known-answer run, whose set is built from those very declarations.
    #: The api-gateway enters ``blind_reading.reading_blind`` for its requests. It narrows what is
    #: shown and grants nothing; see ``ai_council_shared.blind_reading``.
    blind_reading: bool = False
    #: The task this token acts for, or "" (RN-3.1, RN-D20). agent-gateway mints it for the task's
    #: OWNER when an agent starts that task's claude (:func:`mint_task_token`), and the api-gateway
    #: honours it only while the task is open — closing the task ends the token, not its clock.
    #: Names the task and grants nothing beyond the owner's own rights.
    task_id: str = ""


@dataclass(frozen=True)
class TokenSubject:
    """Who a minted session token speaks for: the four claims a login token carries about a person."""

    user_id: str
    email: str = ""
    role: str = "user"
    company_id: str = ""


def _token_type(payload: Mapping[str, Any]) -> JwtType:
    """The token's ``type``; a missing one is ``session`` (tokens minted before T3.1)."""
    raw_type = payload.get("type", "session")
    if raw_type not in _VALID_TYPES:
        msg = f"Unknown token type: {raw_type!r}"
        raise ValueError(msg)
    return raw_type  # type: ignore[return-value]


def _vm_claims(payload: Mapping[str, Any], jwt_type: str) -> tuple[str, str]:
    """``(vm_id, token_jti)`` of a token; the jti only for a ``vm_agent`` token.

    A ``vm_agent`` token without a non-empty ``vm_id`` is rejected — the claim is mandatory for
    any per-VM authorisation to work.
    """
    vm_id = payload.get("vm_id", "") or ""
    if jwt_type != "vm_agent":
        return vm_id, ""
    if not vm_id:
        msg = "vm_agent token missing 'vm_id' claim"
        raise ValueError(msg)
    return vm_id, payload.get("jti") or ""


def validate_jwt(token: str, secret: str, algorithm: str = "HS256") -> AuthInfo:
    """Validate a JWT token and return caller info.

    Raises ``ValueError`` if the token is invalid, expired, malformed,
    or carries a ``type`` outside the ``{session, vm_agent}`` vocabulary.
    A ``vm_agent`` token without a non-empty ``vm_id`` is rejected — the
    claim is mandatory for any future per-VM authorisation to work.
    """
    _require_secret(secret)
    try:
        payload = jwt.decode(token, secret, algorithms=[algorithm])
    except jwt.ExpiredSignatureError as exc:
        msg = "Token has expired"
        raise ValueError(msg) from exc
    except jwt.InvalidTokenError as exc:
        msg = f"Invalid token: {exc}"
        raise ValueError(msg) from exc

    user_id = payload.get("sub")
    if not user_id:
        msg = "Missing 'sub' field in token"
        raise ValueError(msg)

    jwt_type = _token_type(payload)
    vm_id, token_jti = _vm_claims(payload, jwt_type)
    return AuthInfo(
        user_id=user_id,
        email=payload.get("email", ""),
        jwt_type=jwt_type,
        vm_id=vm_id,
        token_jti=token_jti,
        # ADR-041 login claims — carried so a backend can faithfully re-mint a
        # token for this identity without dropping its tenant/role (see AuthInfo).
        # ``role`` defaults to ``user`` (never silently elevate); ``company_id``
        # defaults empty (no active company).
        role=payload.get("role", "user") or "user",
        company_id=payload.get("company_id", "") or "",
        # Absent → False. Every token minted before this claim existed, and every
        # token a person's login produces, is therefore a caller WITH a tree — the
        # side that keeps the branch refusal. A default that opened the exemption
        # instead would hand it to the whole installed base in one deploy.
        treeless=payload.get("treeless", False) is True,
        job=job_claim(payload),
        read_only=read_only_claim(payload),
        reads_branch=reads_branch_claim(payload),
        blind_reading=blind_reading_claim(payload),
        task_id=task_claim(payload),
    )


def task_claim(payload: Mapping[str, object]) -> str:
    """The task a decoded token acts for, or "" — text or nothing, like :func:`job_claim`.

    One reading for both decoders (:func:`validate_jwt` and the api-gateway middleware).
    """
    raw = payload.get("task_id")
    return raw if isinstance(raw, str) else ""


def job_claim(payload: Mapping[str, object]) -> str:
    """The job a decoded token names, or "" — text or nothing.

    One reading for both decoders (:func:`validate_jwt` and the api-gateway middleware, which
    decodes on its own): only a name identifies a job, and a stray value must not become one.
    """
    raw = payload.get("job")
    return raw if isinstance(raw, str) else ""


def read_only_claim(payload: Mapping[str, object]) -> bool:
    """Whether a decoded token reads only — the JSON ``true`` and nothing that resembles it.

    One reading for both decoders. Absent is False, so every token minted before the claim
    existed keeps its writes; a stray spelling (``"true"``, ``1``) is False too, because the
    claim is only ever written by :func:`mint_session_token` and a value it did not write is
    not the claim.
    """
    return payload.get("read_only", False) is True


def blind_reading_claim(payload: Mapping[str, object]) -> bool:
    """Whether a decoded token reads blind — the JSON ``true`` and nothing that resembles it.

    One reading for both decoders, like :func:`read_only_claim`: absent is False, so every token
    minted before the claim existed reads as before.
    """
    return payload.get(BLIND_READING_CLAIM, False) is True


def reads_branch_claim(payload: Mapping[str, object]) -> str:
    """The branch a decoded token reads as, or "" — text or nothing, like :func:`job_claim`."""
    raw = payload.get("reads_branch")
    return raw if isinstance(raw, str) else ""


def mint_session_token(
    user_id: str,
    secret: str,
    *,
    email: str = "",
    ttl_seconds: int = 600,
    algorithm: str = "HS256",
    role: str = "user",
    company_id: str = "",
    draft_mode: bool = False,
    treeless: bool = False,
    job: str = "",
    read_only: bool = False,
    reads_branch: str = "",
    blind_reading: bool = False,
) -> str:
    """Mint a fresh, short-lived ``type="session"`` access token.

    The counterpart to :func:`validate_jwt`. It exists so a trusted backend
    that already holds the signing secret AND has authenticated a caller can
    issue a fresh token for THAT identity, instead of borrowing a browser
    access token that expires out from under long-lived server-side work.

    Concretely the claude-bridge uses this for conversation persistence: it
    validates the user once at WS-connect, then mints its own token per write
    so a stale/expired browser token (client clock skew, a throttled
    background-tab refresh timer, a turn outliving the 10-min TTL) can never
    401 the persistence path. The produced shape is exactly what api-gateway's
    ``AuthMiddleware`` and :func:`validate_jwt` accept: ``sub`` + ``type`` +
    ``exp`` are load-bearing; ``email``/``role``/``company_id``/``draft_mode``
    mirror the api-gateway login token so the same minter can serve callers
    that DO need a tenant/role claim.

    ``treeless`` is the one claim with no counterpart in a login token, and it
    must stay that way — see :class:`AuthInfo`. Pass it ONLY when minting for a
    job that provably runs without a working tree: an ADR-055 host-runner
    activity dispatching ``claude -p`` into a ``mkdtemp``. A caller who has a
    checkout, however headless, is not treeless; a wrong ``True`` here silently
    files that caller's knowledge on the project's default branches instead of
    their own line of development.

    ``job`` names the in-stack job the token is for, so what it writes is signed by
    the job rather than by the person it acts for (see :attr:`AuthInfo.job`). A name
    only — nothing reads it to decide what the caller may do.

    ``read_only`` and ``reads_branch`` are the knowledge reviewer's pair (ADR-195, KC-2.4):
    the identity reads and changes nothing, and it reads as the line under review. Like
    ``treeless``, neither has a counterpart in a login token; see :class:`AuthInfo`.

    ``blind_reading`` is for the reviewer of a known-answer run only (R-KR-20): its reads are not
    shown what the base says about supersession. No login token carries it.
    """
    _require_secret(secret)
    now = datetime.now(UTC)
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "type": "session",
        "draft_mode": draft_mode,
        "company_id": company_id,
        "treeless": treeless,
        "job": job,
        "read_only": read_only,
        "reads_branch": reads_branch,
        BLIND_READING_CLAIM: blind_reading,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
    }
    return jwt.encode(payload, secret, algorithm=algorithm)


def mint_task_token(subject: TokenSubject, secret: str, *, task_id: str, ttl_seconds: int) -> str:
    """A session token of a task's OWNER that names the task (RN-3.1, RN-D20).

    What it does not do: end itself when the task ends. ``ttl_seconds`` is a backstop; the
    api-gateway refuses the token as soon as the task it names is no longer open, which is what
    makes a long TTL safe for a claude process that serves every turn of a task.

    The token carries the owner's login claims and nothing a login does not, so it grants exactly
    what the owner may do; ``task_id`` only names what it acts for.
    """
    if not task_id:
        msg = "a task token must name its task"
        raise ValueError(msg)
    _require_secret(secret)
    now = datetime.now(UTC)
    payload = {
        "sub": subject.user_id,
        "email": subject.email,
        "role": subject.role,
        "company_id": subject.company_id,
        "type": "session",
        "task_id": task_id,
        "iat": now,
        "exp": now + timedelta(seconds=ttl_seconds),
    }
    return jwt.encode(payload, secret, algorithm="HS256")
