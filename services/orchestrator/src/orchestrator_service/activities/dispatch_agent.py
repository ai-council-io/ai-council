"""Temporal activity dispatching ops to VM agents via agent-gateway (T3.6.f).

This is the **placeholder** orchestrator-side activity the roadmap
describes: it accepts the full ``RpcRequest`` as JSON and returns the
agent's ``RpcResponse`` as JSON.  Op-specific typed activities
(``CloneRepo``, ``Exec``, …) land in T4.3–T4.6 and will call this
placeholder under the hood rather than re-implementing the dispatch
plumbing.

Design notes:

* **JSON envelope** — betterproto's ``from_json`` / ``to_json`` round-
  trips the oneof ``RpcRequest`` / ``RpcResponse`` shapes without the
  activity depending on their exact internal layout.  Temporal history
  stays readable (JSON is diffable in the UI) and callers can compose
  requests without importing proto stubs into workflow code.
* **Error model** — transport-level failures (``grpclib.GRPCError``,
  connection resets) propagate so Temporal retry policies kick in.
  Agent-side failures ride inside ``RpcResponse.error`` (T3.6.d
  contract) and are NOT translated into exceptions — callers inspect
  the returned JSON to distinguish "agent said it failed" from "could
  not reach agent".
* **Channel lifecycle** — one gRPC channel per activity invocation,
  closed in ``finally``.  Matches the pattern established by
  ``project_poll`` activities; pooling gets introduced when we have
  real throughput data, not before.
* **Temporal heartbeats** — a background task emits
  ``activity.heartbeat()`` every ``_HEARTBEAT_INTERVAL_SECONDS`` while
  the dispatch RPC is in flight.  Without this, a long-running agent
  op (``Exec`` running a slow test suite) would hit Temporal's
  ``start_to_close_timeout`` while the RPC is still live; Temporal
  would fail the activity, the orphan RPC would keep running, and
  the terminal reply would vanish.  Callers should still set
  ``start_to_close_timeout`` generously and configure a
  ``heartbeat_timeout`` that is strictly greater than the heartbeat
  interval so a genuinely stuck activity still gets caught.
* **Armed worker turns are unbounded on the transport** — a workspace
  turn (``RunPrompt`` without ``system_prompt_override``) is supervised
  by agent-gateway's IDLE watchdog, not by any wall-clock budget: the
  turn ends when the agent finishes, disconnects, or goes silent.  The
  dispatch therefore uses NO transport deadline — expressed as
  ``create_stub(..., timeout=None)``, because a PER-CALL ``timeout=None``
  means "inherit the stub's default" in betterproto, not "no deadline" —
  and no ``asyncio.wait_for`` on the gateway side; heartbeats keep the
  Temporal attempt alive for as long as the turn runs.  Retrying such a
  dispatch is safe by construction: the gateway attach-or-arms — a
  re-dispatch either starts the turn or attaches to the already-running
  one and returns the same terminal.
* **Sticky dispatch tag** — heartbeats carry ``(request_id, tag)``
  where ``tag`` classifies what a failure means.  It starts ``""``
  (unknown) and is permanently downgraded to ``"maybe_armed"`` on the
  FIRST heartbeat tick, because a live gateway's refusal is synchronous:
  only an unbroken chain of refusals from a reachable gateway proves
  the turn NEVER STARTED (``AgentDispatchNeverStarted``); any other
  failure leaves it unknown whether the turn ran
  (``AgentDispatchLost``).  The tag is inherited by retries through
  ``activity.info().heartbeat_details`` so a degraded classification
  can never be upgraded back to "provably never started".
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from dataclasses import dataclass
from typing import Final

from ai_council_proto.ai_council.agent.v1 import RpcRequest, RpcResponse
from ai_council_proto.ai_council.agent_gateway.v1 import (
    AgentGatewayServiceStub,
    DispatchToAgentRequest,
)
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from ai_council_shared.prompt_events import is_armed_worker_run_prompt
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from pydantic import ValidationError
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

# Heartbeat cadence.  Tight enough that a ``heartbeat_timeout`` of e.g.
# 30s on the activity leaves 2-3x headroom, loose enough that we don't
# spam Temporal's event stream.  Callers with unusually tight heartbeat
# timeouts should still work as long as ``heartbeat_timeout >
# _HEARTBEAT_INTERVAL_SECONDS`` (enforce at workflow registration).
_HEARTBEAT_INTERVAL_SECONDS: Final[float] = 5.0

# Error type raised when agent-gateway (or the transport) gives up waiting for
# a NON-armed op's reply.  Non-retryable on purpose — see ``dispatch_to_agent``.
DISPATCH_TIMEOUT_ERROR_TYPE: Final[str] = "AgentDispatchTimeout"

# An armed worker turn whose dispatch a live agent-gateway refused on an
# unbroken chain of attempts: the turn provably NEVER STARTED.  Retryable —
# nothing ran, and re-dispatching the same request_id is safe (the gateway
# attach-or-arms).  Reachable only while the sticky heartbeat tag is still
# ``""`` — see ``_heartbeat_loop``.
DISPATCH_NEVER_STARTED_ERROR_TYPE: Final[str] = "AgentDispatchNeverStarted"

# An armed worker turn whose dispatch lost contact with the gateway or the
# agent: the turn MAY have started, so neither a retry nor a user resend is
# automatically safe — check the stand's diff first.  Retryable: if the turn
# did start, a re-dispatch merely attaches to the live turn and waits for the
# same terminal; if it did not, the re-dispatch starts it.
DISPATCH_LOST_ERROR_TYPE: Final[str] = "AgentDispatchLost"

# gRPC statuses with which a LIVE agent-gateway refuses a dispatch
# synchronously: it is reachable and answered without the op ever being
# forwarded to an agent.  Any other failure (UNAVAILABLE, ABORTED, transport
# reset, deadline) leaves it unknown whether the op reached the agent, so the
# sticky dispatch tag degrades permanently.
_LIVE_GATEWAY_REFUSALS: Final[frozenset[GRPCStatus]] = frozenset({
    GRPCStatus.FAILED_PRECONDITION,
    GRPCStatus.INVALID_ARGUMENT,
    GRPCStatus.ALREADY_EXISTS,
})

# Sticky heartbeat tag values.  ``""`` = unknown (nothing yet proves whether
# the op reached an agent); ``"maybe_armed"`` = the turn may have started.
_TAG_UNKNOWN: Final[str] = ""
_TAG_MAYBE_ARMED: Final[str] = "maybe_armed"


@dataclass
class DispatchToAgentResult:
    """Outcome of one ``DispatchToAgent`` round-trip.

    ``rpc_response_json`` is the agent's terminal ``RpcResponse`` as
    JSON; callers parse to read the op-specific oneof branch and the
    ``error`` field.  Duplicating ``error`` at the top level is a
    deliberate readability concession — Temporal history surfaces the
    dataclass fields directly, and ops debugging a stuck workflow
    should not have to JSON-parse to tell "agent replied with error"
    from "transport worked but no reply".
    """

    rpc_response_json: str
    # Mirror of ``RpcResponse.error`` — empty on agent success, non-
    # empty when the agent replied with an op-level failure.
    error: str
    # Council's own refusal before anything was sent to the agent (a git
    # bundle that could not be built). Kept apart from ``error`` so the person
    # is not told the agent failed. Defaulted: results recorded before the
    # field existed still decode on replay.
    council_error: str = ""

    def failure(self, repo: str = "") -> str:
        """The failure text a person reads, naming who failed; ``""`` when none.

        ``repo`` names the repository of a multi-repo task.
        """
        if self.council_error:
            return f"repo {repo}: {self.council_error}" if repo else self.council_error
        if not self.error:
            return ""
        return f"agent (repo {repo}): {self.error}" if repo else f"agent: {self.error}"


def _failure_detail(exc: BaseException) -> str:
    """The cause clause of a dispatch failure, never empty.

    The failure the user reads ends in "Cause: {this}". ``exc.message`` is the
    right text when the peer sent one, but a deadline enforced by grpclib's
    own server-side wrapper aborts the stream with NO ``grpc-message``, so the
    naive ``exc.message`` printed a literal ``None`` into the red banner
    (observed on tasks 836b87d2 / b3e3e78c). A banner that says ``None``
    discredits every other sentence in it, so fall back to the status name and
    then to the exception type — both are still an answer to "what happened".
    """
    if isinstance(exc, GRPCError):
        if exc.message:
            return exc.message
        return exc.status.name
    return str(exc) or type(exc).__name__


@activity.defn
async def dispatch_to_agent(
    vm_id: str,
    rpc_request_json: str,
    timeout_seconds: int = 0,
) -> DispatchToAgentResult:
    """Send one op to the agent connected as ``vm_id`` and await its reply.

    ``rpc_request_json`` must be a betterproto-compatible JSON encoding
    of an ``RpcRequest`` whose ``request_id`` field is already populated
    (caller owns uniqueness — see T3.6.d decision: server-minted ids
    would make concurrent log tailing impossible).

    ``timeout_seconds=0`` lets agent-gateway apply its default (60s).
    For an armed worker turn (``RunPrompt`` without
    ``system_prompt_override``) ``timeout_seconds`` is the MAX SILENCE
    the gateway tolerates, not a lifetime budget — and the transport
    itself gets NO deadline (the stub is built with ``timeout=None``),
    because the turn's end is owned by the gateway's idle watchdog, not
    by this RPC.

    Raises:
        ValueError: ``vm_id`` is empty or ``rpc_request_json`` does not
            parse into an ``RpcRequest``.
        ApplicationError(``AgentDispatchTimeout``, non_retryable): a
            NON-armed op got no reply within its budget.  NON-RETRYABLE
            because a timeout does not stop the agent: agent-gateway drops
            the pending future but the op keeps running on the VM, so
            re-dispatching the SAME ``request_id`` would run it a second
            time concurrently (a duplicate clone, a duplicate test suite).
            A caller that genuinely wants another attempt must mint a
            fresh ``request_id``.  Armed turns never take this path: they
            have no transport deadline.
        ApplicationError(``AgentDispatchNeverStarted``, retryable): armed
            turn only — a live agent-gateway refused the dispatch on every
            attempt so far (sticky tag still ``""``), proving the turn
            never ran.  Safe to retry.
        ApplicationError(``AgentDispatchLost``, retryable): armed turn
            only — contact was lost and the sticky tag degraded, so it is
            UNKNOWN whether the turn ran.  Still safe to retry (attach or
            arm), but a caller that gives up must treat the stand as
            possibly dirty.
        grpclib.GRPCError: any other transport-level failure for a
            NON-armed op (FAILED_PRECONDITION when no agent is connected,
            ABORTED on mid-flight session eviction, etc.).  Propagates so
            Temporal's retry policy decides whether to re-dispatch — those
            statuses mean the op never started, so a retry is safe.
    """
    if not vm_id:
        raise ValueError("vm_id is required")
    if not rpc_request_json:
        raise ValueError("rpc_request_json is required")

    # betterproto's ``RpcRequest`` is a pydantic dataclass with a oneof
    # validator that rejects the bare ``RpcRequest()`` constructor, so
    # ``RpcRequest().from_json(...)`` would fail before from_json runs.
    # The classmethod ``from_dict`` path builds the instance directly
    # from the decoded kwargs — validator still enforces the oneof, but
    # only after the caller's fields are in place.
    try:
        payload = json.loads(rpc_request_json)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid rpc_request_json: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError("invalid rpc_request_json: expected JSON object")

    try:
        rpc_request = RpcRequest.from_dict(payload)
    except ValidationError as exc:
        raise ValueError(f"invalid rpc_request_json: {exc}") from exc

    if not rpc_request.request_id:
        raise ValueError(
            "rpc_request_json.request_id is required — caller must mint a "
            "unique id before dispatch (T3.6.d contract)",
        )

    # Armed worker turns are supervised by the gateway's IDLE watchdog — the
    # RPC that carries them must therefore have NO deadline of its own.  A
    # transport deadline shorter than the turn would kill a healthy long turn
    # from the client side while the agent is still working; that is the
    # exact failure that terminalized two live turns of task 50952b78 at
    # +3600 s.  Non-armed ops keep the old rule: the transport deadline is
    # derived from the op's OWN budget (never the generic stub default),
    # because a shorter deadline would kill a healthy long op the same way.
    armed = is_armed_worker_run_prompt(rpc_request)
    transport_timeout = None if armed else deadline_for_budget(timeout_seconds)

    # The deadline is set ON THE STUB, never per call, and that is not a style
    # preference: betterproto reads a PER-CALL ``timeout=None`` as "inherit the
    # stub's default" (``ServiceStub.__resolve_request_kwargs``:
    # ``self.timeout if timeout is None else timeout``), so asking for "no
    # deadline" that way silently hands the call ``DEFAULT_GRPC_TIMEOUT_S``.
    # "No deadline" is expressible only where the stub is built.
    #
    # That trap terminalized two live turns on 2026-08-18 (tasks 836b87d2 and
    # b3e3e78c): every armed dispatch went out with ``grpc-timeout: 120s``, the
    # gateway's server-side deadline wrapper cut the stream at ~119 s, and the
    # 14 retries burned out in ~36 min. Both turns were PARKED ON A HUMAN
    # QUESTION at the time — the exact case this RPC must survive for days.
    stub, channel = create_stub(
        AgentGatewayServiceStub,
        settings.agent_gateway_host,
        timeout=transport_timeout,
    )
    # Sticky dispatch tag, inherited from the previous attempt's heartbeat
    # details ("" on the first attempt or outside a worker).
    tag_ref: list[str] = [_inherited_dispatch_tag()]
    heartbeater = asyncio.create_task(
        _heartbeat_loop(rpc_request.request_id, tag_ref),
    )
    try:
        resp = await stub.dispatch_to_agent(
            DispatchToAgentRequest(
                vm_id=vm_id,
                rpc_request=rpc_request,
                timeout_seconds=timeout_seconds,
            ),
        )
    except (GRPCError, TimeoutError) as exc:
        # Non-armed ops: two shapes of the same outcome — agent-gateway's
        # own DEADLINE_EXCEEDED (it stopped awaiting the agent), or
        # grpclib's local ``TimeoutError('Deadline exceeded')`` when our
        # transport deadline expired first.  Both mean "no reply, op
        # possibly still running" — see the non-retryable rationale in the
        # docstring.  Armed turns never take this branch: they carry no
        # transport deadline and the gateway waits on them unboundedly.
        timed_out = not armed and (
            isinstance(exc, TimeoutError)
            or (
                isinstance(exc, GRPCError)
                and exc.status is GRPCStatus.DEADLINE_EXCEEDED
            )
        )
        if timed_out:
            detail = _failure_detail(exc)
            raise ApplicationError(
                f"agent dispatch timed out (request_id={rpc_request.request_id}, "
                f"budget={timeout_seconds}s): {detail}",
                type=DISPATCH_TIMEOUT_ERROR_TYPE,
                non_retryable=True,
            ) from exc
        if not armed:
            raise
        detail = _failure_detail(exc)
        refused_live = (
            isinstance(exc, GRPCError) and exc.status in _LIVE_GATEWAY_REFUSALS
        )
        if refused_live and tag_ref[0] == _TAG_UNKNOWN:
            # An unbroken chain of synchronous refusals from a reachable
            # gateway: the op provably never reached the agent.
            raise ApplicationError(
                f"agent-gateway refused the dispatch before the turn could "
                f"start (request_id={rpc_request.request_id}): {detail}",
                type=DISPATCH_NEVER_STARTED_ERROR_TYPE,
            ) from exc
        # Any other failure leaves it UNKNOWN whether the turn started.
        # Degrade the sticky tag permanently and persist it through one
        # immediate heartbeat so a retried attempt inherits the degraded
        # classification instead of re-deriving a false "never started".
        tag_ref[0] = _TAG_MAYBE_ARMED
        _heartbeat_once(rpc_request.request_id, tag_ref[0])
        raise ApplicationError(
            f"contact with the agent was lost during dispatch; it is "
            f"unknown whether the turn ran "
            f"(request_id={rpc_request.request_id}): {detail}",
            type=DISPATCH_LOST_ERROR_TYPE,
        ) from exc
    finally:
        heartbeater.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeater
        await close_channel_safely(channel)

    rpc_response = resp.rpc_response
    # ``rpc_response`` is a non-optional message field on
    # ``DispatchToAgentResponse`` — proto validators reject a ``None``
    # here at deserialisation time, so no defensive check needed.
    return DispatchToAgentResult(
        rpc_response_json=rpc_response.to_json(),
        error=rpc_response.error,
    )


def parse_rpc_response(rpc_response_json: str, *, error_type: str) -> RpcResponse:
    """Deserialise a ``RpcResponse`` JSON envelope from ``dispatch_to_agent``.

    Shared by every agent-dispatch activity (dev-server, task-analysis, …): each
    passes its own ``error_type`` so the failure surfaces under that activity's
    non-retryable error namespace. A malformed agent reply is a protocol break,
    not a transient failure, so all parse failures raise non-retryable
    ``ApplicationError`` — Temporal stops fast instead of retrying a broken reply.
    """
    try:
        payload = json.loads(rpc_response_json)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ApplicationError(
            f"agent reply was not valid JSON: {exc}",
            type=error_type,
            non_retryable=True,
        ) from exc
    if not isinstance(payload, dict):
        raise ApplicationError(
            "agent reply was not a JSON object",
            type=error_type,
            non_retryable=True,
        )
    try:
        return RpcResponse.from_dict(payload)
    except ValidationError as exc:
        raise ApplicationError(
            f"agent reply did not validate as RpcResponse: {exc}",
            type=error_type,
            non_retryable=True,
        ) from exc


def _inherited_dispatch_tag() -> str:
    """Sticky dispatch tag inherited from the previous attempt's heartbeats.

    Temporal restarts a retried activity with the details its predecessor
    last heartbeated.  A degraded ``maybe_armed`` tag must survive that
    restart: otherwise an attempt that lost contact once (and therefore can
    no longer prove the turn never started) could be followed by a clean
    refusal chain that MISclassifies the turn as provably never started.
    Outside a worker context (unit tests, ad-hoc invocation) there are no
    details to read — the tag starts unknown.
    """
    try:
        details = activity.info().heartbeat_details
    except Exception:  # noqa: BLE001 — not running inside a worker
        return _TAG_UNKNOWN
    if len(details) >= 2 and isinstance(details[1], str):
        return details[1]
    return _TAG_UNKNOWN


def _heartbeat_once(request_id: str, tag: str) -> None:
    """Persist the sticky tag immediately, outside the loop cadence.

    Used when the tag degrades mid-dispatch: without an immediate heartbeat
    a crash before the next tick would lose the degraded classification, and
    the retried attempt would start from ``""`` again.
    """
    try:
        activity.heartbeat(request_id, tag)
    except Exception:  # noqa: BLE001 — heartbeat is best-effort
        logger.debug(
            "activity.heartbeat() failed; tag not persisted",
            extra={"request_id": request_id, "tag": tag},
        )


async def _heartbeat_loop(request_id: str, tag_ref: list[str]) -> None:
    """Emit ``activity.heartbeat()`` on an interval while dispatch awaits.

    Temporal heartbeats serve three purposes here:

    * They reset the activity's ``heartbeat_timeout`` so a slow agent
      op (e.g. a 10-minute test suite) — or an armed turn that runs for
      hours — doesn't trip the activity timeout while the RPC is still
      in flight.
    * Heartbeat details carry ``(request_id, tag)``: the request id lets
      a retried activity be correlated with its outstanding op in
      agent-gateway's in-flight registry, and ``tag`` is the sticky
      dispatch classification (see the module docstring).
    * The tag DOWNGRADE happens on the first tick of this loop: a live
      gateway's refusal is synchronous, so once a full heartbeat interval
      has passed the dispatch is either in flight or the connection died
      silently — either way "provably never started" is no longer
      available as a verdict.

    The loop is cancelled from the activity body's ``finally`` block
    via ``asyncio.CancelledError``, which we swallow so the cancel is
    the expected quiet exit rather than an error.

    If the activity runs outside Temporal's worker context (unit
    tests, ad-hoc invocation), ``activity.heartbeat()`` raises at
    best and logs at worst; we catch any exception here so the
    heartbeat task never takes down the dispatch path.
    """
    try:
        while True:
            await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)
            if tag_ref[0] == _TAG_UNKNOWN:
                tag_ref[0] = _TAG_MAYBE_ARMED
            try:
                activity.heartbeat(request_id, tag_ref[0])
            except Exception:  # noqa: BLE001 — heartbeat is best-effort
                # Typical causes: activity not running inside a worker
                # (unit test path), heartbeat payload serialisation
                # glitch, Temporal client transient.  None of these
                # should kill the dispatch loop.
                logger.debug(
                    "activity.heartbeat() failed; continuing",
                    extra={"request_id": request_id, "tag": tag_ref[0]},
                )
    except asyncio.CancelledError:
        # Expected quiet exit — the activity body's finally cancels
        # us when the dispatch returns.
        raise
