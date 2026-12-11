"""CouncilAgentServicer — terminates VM agents' reverse-connect stream (T3.6.b, T3.6.c).

Public-port gRPC service. Per-session flow:

1. Read ``authorization`` metadata → parse ``Bearer <token>`` → run
   ``validate_jwt`` (ai_council_shared) → enforce ``type=vm_agent``
   + non-empty ``vm_id``. Missing / malformed / wrong-type →
   ``CouncilHelloAck(accepted=False, reason=...)`` + close.
2. Read first inbound frame — MUST be ``AgentHello``.
3. Look up ``developer_vm`` row by the JWT's vm_id. Missing / revoked
   → ``accepted=False`` + close.
4. Send ``CouncilHelloAck(accepted=True, stream_id=<uuid>)``.
5. Attach this stream to the VM's ``StreamSession`` in the
   ``InFlightRegistry`` (T3.6.c) so the internal DispatchToAgent RPC
   (T3.6.d) can push frames into the outbound queue and await pending
   response futures.  The session belongs to the AGENT and survives this
   stream: a redial attaches a second one and its in-flight turns carry
   over untouched.
6. Spawn an outbound writer task that drains the session's outbound
   queue into ``stream.send_message``.
7. Loop over inbound frames:
    * ``heartbeat`` → ``UpdateDeveloperVMLastSeen`` on state-service;
      if the updated row comes back ``revoked``, stop the loop (Council
      ledger revoked the VM mid-session — we must disconnect).
    * ``rpc_response`` → ``session.resolve_pending(request_id, resp)``.
    * ``exec_log`` → ``session.push_log(request_id, line)``.
8. ``finally``: cancel the writer task and detach this stream.  The
   session is only torn down — with a terminal row for every turn still
   in flight — once no stream is attached and none reattaches within
   ``agent_reconnect_grace_seconds``.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Protocol

import grpclib
import grpclib.const
import grpclib.server
from ai_council_proto.ai_council.agent.v1 import (
    AgentHello,
    AgentMessage,
    CouncilAgentServiceBase,
    CouncilHelloAck,
    CouncilMessage,
    RpcResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
    PromptChatEventEnvelope,
    RecordAgentVersionRequest,
    RecordAgentVersionResponse,
    RecordPromptEventsResponse,
    SetDeveloperVmHostRequest,
    SetDeveloperVmHostResponse,
    UpdateDeveloperVmLastSeenRequest,
    UpdateDeveloperVmLastSeenResponse,
    VmAgentTokenState,
    VmResourceSample,
)
from ai_council_shared.auth import validate_jwt

from agent_gateway.agent_rpc_hub import AgentRpcHandlerHub
from agent_gateway.prompt_persistence import PromptEventPersister
from agent_gateway.registry import InFlightRegistry, TurnSupervisorLike
from agent_gateway.turn_supervisor import (
    DUPLICATE_IN_FLIGHT_PREFIX,
    TurnSupervisor,
)

logger = logging.getLogger(__name__)


class _StateClientLike(Protocol):
    """Narrow Protocol matching ``StateServiceStub`` shape used here."""

    async def get_developer_vm(
        self, request: GetDeveloperVmRequest, /,
    ) -> GetDeveloperVmResponse: ...

    async def update_developer_vm_last_seen(
        self, request: UpdateDeveloperVmLastSeenRequest, /,
    ) -> UpdateDeveloperVmLastSeenResponse: ...

    async def set_developer_vm_host(
        self, request: SetDeveloperVmHostRequest, /,
    ) -> SetDeveloperVmHostResponse: ...

    async def record_agent_version(
        self, request: RecordAgentVersionRequest, /,
    ) -> RecordAgentVersionResponse: ...

    async def record_prompt_events(
        self, request_iterator: AsyncIterator[PromptChatEventEnvelope], /,
    ) -> RecordPromptEventsResponse: ...


_BEARER_PREFIX = "Bearer "

# The VM is live, but the ledger no longer holds this token — replaced by a newer one (RN-5.2),
# or minted before tokens carried their ledger id. The agent cannot recover alone: it needs the
# current token, from the person who holds it.
_TOKEN_NOT_LIVE = (
    "this agent token is no longer valid: the VM was given a newer token. Install the current "
    "one — on the Council server `sudo ./install.sh --register-local-agent`, on a developer VM "
    "re-enrol it in Settings → Developer VMs"
)


def _resource_sample(hb: object | None) -> VmResourceSample | None:
    """Translate a heartbeat's host readings into a state-service sample.

    Returns None when the agent reported nothing usable, which state-service
    treats as "leave the stored reading alone".

    ``disk_total_bytes`` is the presence test, and it has to be a VALUE test
    rather than a field-presence one because ``AgentHeartbeat`` carries plain
    scalars: every agent built before 2026-08-10 sends zeros for all three
    metrics, and there is no way on the wire to tell those from measurements.
    A real host always has a disk size — the sampler resolves it through the
    nearest existing ancestor precisely so a not-yet-created work dir cannot
    read as 0 — so a zero total means "this agent does not measure", while
    ``cpu_pct == 0`` next to a real total is an idle box and must be kept.
    """
    if hb is None:
        return None
    disk_total = getattr(hb, "disk_total_bytes", 0) or 0
    if disk_total <= 0:
        return None
    return VmResourceSample(
        cpu_pct=getattr(hb, "cpu_pct", 0.0) or 0.0,
        mem_used_bytes=getattr(hb, "mem_used_bytes", 0) or 0,
        mem_total_bytes=getattr(hb, "mem_total_bytes", 0) or 0,
        disk_used_bytes=getattr(hb, "disk_used_bytes", 0) or 0,
        disk_total_bytes=disk_total,
    )


class CouncilAgentServicer(CouncilAgentServiceBase):
    """Terminates the public reverse-connect stream from VM agents."""

    def __init__(
        self,
        *,
        state_client: _StateClientLike,
        jwt_secret: str,
        jwt_algorithm: str = "HS256",
        registry: InFlightRegistry | None = None,
        agent_rpc_hub: AgentRpcHandlerHub | None = None,
    ) -> None:
        self._state = state_client
        self._jwt_secret = jwt_secret
        self._jwt_algorithm = jwt_algorithm
        # One registry per servicer instance.  main.py shares the same
        # instance with the internal-port AgentGatewayService (T3.6.d)
        # so DispatchToAgent can look up sessions by vm_id.
        # The grace window is a deployment concern, so the configured registry
        # is built in ``main.py`` and injected; the fallback here exists for
        # tests and takes the strict reading — no grace, teardown is immediate.
        self._registry = registry if registry is not None else InFlightRegistry(
            agent_grace_seconds=0,
        )
        # Hub for agent-initiated RPC (T8.3.0.c).  Default empty —
        # ops register themselves at startup wiring (T8.3.1+ adds
        # request_push_credential).  Tests inject pre-configured hubs.
        self._agent_rpc_hub = (
            agent_rpc_hub if agent_rpc_hub is not None else AgentRpcHandlerHub()
        )

    @property
    def registry(self) -> InFlightRegistry:
        """Expose the shared registry for the internal RPC servicer."""
        return self._registry

    @property
    def agent_rpc_hub(self) -> AgentRpcHandlerHub:
        """Expose the hub so startup wiring can register handlers."""
        return self._agent_rpc_hub

    def __mapping__(self) -> dict[str, grpclib.const.Handler]:
        """Rebind the ControlChannel RPC to our stream-aware method.

        betterproto's default ``__rpc_control_channel`` wraps the
        user-facing ``control_channel`` as an async generator and
        hides the grpclib Stream (so metadata / send_message aren't
        reachable from the handler).  We replace that one handler
        with a direct pointer at ``self.control_channel`` — all other
        RPCs (none for this service) flow through unchanged.
        """
        mapping = super().__mapping__()
        path = "/ai_council.agent.v1.CouncilAgentService/ControlChannel"
        base = mapping[path]
        mapping[path] = grpclib.const.Handler(
            self.control_channel,  # type: ignore[arg-type]
            base.cardinality,
            base.request_type,
            base.reply_type,
        )
        return mapping

    # ``betterproto`` generates a ``control_channel(request_iter)``
    # async-generator signature on the base class that wraps the
    # grpclib Stream, hiding ``metadata``.  We need the metadata for
    # the JWT gate, so we skip the generator contract entirely by
    # overriding ``__mapping__`` below to point the RPC handler at
    # this method directly.  pyright flags the signature mismatch,
    # but that is the intent — documented once here.
    async def control_channel(  # type: ignore[override]
        self,
        stream: grpclib.server.Stream[AgentMessage, CouncilMessage],
    ) -> None:
        """Single-stream lifecycle: auth → handshake → loop.

        Any pre-handshake error surfaces as
        ``CouncilHelloAck(accepted=False)``; the frame is still sent
        so the agent can log the ``reason`` instead of seeing an
        abrupt EOF.
        """
        handshake = await self._auth_and_handshake(stream)
        if handshake is None:
            return  # rejection already sent
        # The agent's own monotonic counter, reset to 0 when its process starts.
        # It is how the registry tells "the same process re-dialled, its worker
        # kept running" from "a new process replaced a dead one, whose turns
        # nobody is running any more" — see ``InFlightRegistry.register``.
        vm_id, hello = handshake

        logger.info("agent connected: vm_id=%s", vm_id)

        # Registry attachment + writer task — scoped in try/finally so a crash
        # mid-session still cancels stragglers. A duplicate dial for the same
        # vm_id ATTACHES to the agent's existing session rather than replacing
        # it: its in-flight turns keep running, keep their scoping and keep
        # their subscribers. ``outbound`` is rotated per stream, so this
        # stream's writer never competes with the outgoing one's.
        session = await self._registry.register(
            vm_id, reconnect_count=int(hello.reconnect_count), capabilities=frozenset(hello.capabilities),
        )
        outbound = session.outbound
        writer_task = asyncio.create_task(
            _outbound_writer(outbound, stream),
        )
        # The turn supervisor owns every workspace turn this agent runs: the
        # persist→fan-out funnel below, the per-turn budget watchdog the
        # dispatch path arms, and the guarantee that each turn ends with a
        # terminal row no matter how it dies. It belongs to the AGENT, not to
        # this stream — a reconnect adopts the existing one, because a fresh
        # supervisor would not know about the turns already in flight and every
        # event they produce would be dropped as unattributable.
        #
        # Its persister carries the server-side chat-history streams for those
        # turns. Always-on and independent of any UI WebSocket — the historic
        # coupling (persistence lived in the api-gateway's WS handler) dropped
        # a turn's tool/read/edit events whenever the tab closed / refreshed /
        # idled mid-turn, which mentor-on (multi-minute turns) made the norm.
        supervisor = session.ensure_turn_supervisor(
            lambda s: TurnSupervisor(s, PromptEventPersister(self._state)),
        )

        try:
            async for inbound in stream:
                kind = _current_oneof(inbound, "payload")
                if kind == "heartbeat":
                    # T10.4.followup-b.2 — heartbeat may carry the
                    # agent's auto-detected ``vm_host``; forward to
                    # state-service with ``if_empty=True`` so the
                    # operator's manual UI override (T10.4.followup-b.1)
                    # always wins.
                    hb = inbound.heartbeat
                    reported_vm_host = (
                        hb.vm_host.strip() if hb is not None else ""
                    )
                    keep_going = await self._on_heartbeat(
                        stream, vm_id, reported_vm_host,
                        resources=_resource_sample(hb),
                    )
                    if not keep_going:
                        return
                elif kind == "rpc_response":
                    # oneof guard guarantees rpc_response is populated —
                    # assert narrows Optional for pyright.
                    rpc_response = inbound.rpc_response
                    assert rpc_response is not None  # noqa: S101
                    # Close the Exec log queue (if any) BEFORE resolving
                    # the pending future.  The terminal RpcResponse is
                    # the op's end-of-life on the wire; any
                    # StreamExecLogs reader must see EOF so its gRPC
                    # stream closes cleanly, and Dispatch callers must
                    # not race ahead and start a new op reusing the
                    # request_id before the log queue drains.
                    session.close_log_queue(rpc_response.request_id)
                    if _is_duplicate_in_flight_refusal(supervisor, rpc_response):
                        # Agent-side sentinel (council-agent
                        # ``turn/gates.py::refuse_redelivery`` refuses a duplicate
                        # request_id with this exact error while its runner is
                        # still registered): the turn is armed here and the
                        # agent is still running it — this frame is proof the
                        # work is ongoing, NOT an ending.  Finalizing would
                        # orphan the live turn (the gateway-restart hole:
                        # re-forward → refusal → fail-open → the driver sends
                        # the next turn → two workers in one stand).  Stay
                        # armed; the agent sends the real terminal under this
                        # request_id.
                        logger.warning(
                            "agent still running turn %s — keeping it armed "
                            "instead of finalizing on the duplicate refusal",
                            rpc_response.request_id,
                        )
                    # PERSIST-BEFORE-RETIRE (contract I2 — no-gap recoverability):
                    # flush + close this turn's chat-history stream FIRST, so the
                    # terminal rows (turn_complete/error) are durable in history
                    # BEFORE the replay buffer is retired below. Retiring the
                    # buffer first opened a window where a reconnecting client's
                    # resume_stream got a bare EOF (buffer gone, request marked
                    # completed) while history did not yet hold the terminal row —
                    # the turn's tail was in neither place ("completes-while-away").
                    # For a turn armed here, ``supervisor.complete`` moves it
                    # ARMED → TERMINAL and does both halves in that order,
                    # resolves every attached dispatch waiter with the agent's
                    # response, and records the outcome for late re-dispatches.
                    # Ops this supervisor does not own (non-turn ops, another
                    # gateway's turns) fall through to the plain pending
                    # resolution, as before.
                    elif not await supervisor.complete(
                        rpc_response.request_id, rpc_response,
                    ):
                        session.resolve_pending(
                            rpc_response.request_id, rpc_response,
                        )
                elif kind == "exec_log":
                    exec_log = inbound.exec_log
                    assert exec_log is not None  # noqa: S101
                    await session.push_log(exec_log.request_id, exec_log)
                elif kind == "prompt_event":
                    # Workspace RunPrompt streaming frame (P6.5,
                    # T6.10.c).  Routed to the per-request queue
                    # keyed by the original RunPromptRequest's
                    # request_id; StreamPromptEvents readers drain.
                    prompt_event = inbound.prompt_event
                    assert prompt_event is not None  # noqa: S101
                    # Single funnel: persist server-side (always-on), then
                    # forward to any live StreamPromptEvents reader. Everything
                    # a turn emits goes through here — including terminals the
                    # gateway itself synthesizes — so no producer can reach
                    # only half of the two destinations.
                    await supervisor.emit(
                        prompt_event.request_id, prompt_event,
                    )
                elif kind == "agent_rpc_request":
                    # Agent-initiated RPC (T8.3.0.c). The hub identifies
                    # the populated payload oneof, invokes the matching
                    # handler, and pushes a terminal AgentRpcResponse
                    # onto session.outbound. Crashes inside the hub
                    # surface as error responses, never as raised
                    # exceptions out of dispatch — so the inbound loop
                    # stays alive even if a handler is buggy.
                    agent_req = inbound.agent_rpc_request
                    assert agent_req is not None  # noqa: S101
                    await self._agent_rpc_hub.dispatch(
                        agent_req, vm_id=vm_id, session=session,
                    )
                elif kind == "hello":
                    # Second hello mid-stream is a protocol violation, but
                    # dropping the stream here is heavy-handed — log and
                    # ignore, Council-side investigation happens via metrics.
                    logger.warning("unexpected repeat hello; ignoring")
                else:
                    logger.debug(
                        "inbound frame with unknown oneof branch",
                        extra={"kind": kind},
                    )
        finally:
            # NOT the place to end this agent's turns. This stream ending says
            # nothing about whether the agent is still working — it redials
            # after a proxy timeout or a dropped connection with its worker
            # untouched, and terminalizing here declared a live turn dead
            # 0.1 ms after the replacement stream connected (2026-08-05).
            # Only the registry can tell "no stream, and none came back" from
            # "this stream, replaced by another", so it owns the decision.
            writer_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await writer_task
            await self._registry.deregister(vm_id, session)

    # ------------------------------------------------------------------
    # Handshake phase
    # ------------------------------------------------------------------

    async def _auth_and_handshake(
        self, stream,  # noqa: ANN001
    ) -> tuple[str, AgentHello] | None:
        """Return ``(vm_id, the agent's hello)``, or None after sending rejection.

        The registry reads two things off the hello: ``reconnect_count``, reset to 0 when the
        agent's process starts, to tell a resuming process from a replacement one; and
        ``capabilities``, what the dispatch path may rely on the agent to do (RN-3.1c).
        """
        token = _extract_bearer(stream.metadata)
        if token is None:
            await _send_reject(
                stream,
                "missing or malformed Authorization header (expected 'Bearer <token>')",
            )
            return None

        try:
            info = validate_jwt(token, self._jwt_secret, self._jwt_algorithm)
        except ValueError as exc:
            await _send_reject(stream, f"invalid token: {exc}")
            return None

        if info.jwt_type != "vm_agent":
            await _send_reject(stream, "token is not a vm_agent JWT")
            return None
        if not info.vm_id:
            # validate_jwt already rejects empty vm_id on vm_agent
            # tokens, but belt-and-suspenders — we depend on the claim.
            await _send_reject(stream, "vm_agent token missing vm_id claim")
            return None

        # First inbound frame MUST be hello.
        hello = await _read_first(stream)
        if hello is None:
            await _send_reject(stream, "stream closed before hello")
            return None
        if _current_oneof(hello, "payload") != "hello":
            await _send_reject(stream, "expected hello as first frame")
            return None

        # State-service lookup: the VM must be live, and so must this very token (RN-5.2).
        try:
            resp = await self._state.get_developer_vm(
                GetDeveloperVmRequest(vm_id=info.vm_id, token_jti=info.token_jti),
            )
        except grpclib.GRPCError as exc:
            if exc.status == grpclib.const.Status.NOT_FOUND:
                await _send_reject(stream, "vm not found in ledger")
            else:
                await _send_reject(stream, f"ledger unavailable: {exc.status.name}")
            return None

        if refusal := _ledger_refusal(resp):
            await _send_reject(stream, refusal)
            return None
        vm = resp.vm

        stream_id = uuid.uuid4().hex
        await stream.send_message(
            CouncilMessage(
                hello_ack=CouncilHelloAck(accepted=True, stream_id=stream_id),
            ),
        )

        # T-VMU — persist the toolkit version the agent reports.  This is
        # the ONLY place the cluster learns which bundle each VM runs
        # (the basis for the UI's current-vs-latest badge), and it folds
        # in the agent's echoed last-update result so a failed/rolled-back
        # update surfaces.  Best-effort: a state hiccup must not break an
        # otherwise-accepted handshake.  ``vm`` is the row we just fetched —
        # passed so we can skip a redundant write when nothing changed.
        agent_hello = hello.hello
        assert agent_hello is not None  # noqa: S101 — oneof checked above
        await self._propagate_agent_version(info.vm_id, vm, agent_hello)
        return info.vm_id, agent_hello

    # ------------------------------------------------------------------
    # Per-frame handlers
    # ------------------------------------------------------------------

    async def _on_heartbeat(
        self, stream, vm_id: str, reported_vm_host: str = "",  # noqa: ANN001, ARG002
        *, resources: VmResourceSample | None = None,
    ) -> bool:
        """Record heartbeat; return False if the stream should close.

        ``resources`` is the VM's latest host reading, or None from an agent that
        reports none. These three numbers were declared in the proto for the
        Developer VMs UI and DROPPED HERE for months — this method read `vm_host`
        off the frame and nothing else — which is why a VM filling its disk to
        95 % was invisible to the admin and to the user whose task then could not
        build. Forwarding None leaves the stored reading alone; blanking it would
        make a reconnecting old agent erase a good one.

        ``reported_vm_host`` (T10.4.followup-b.2): when non-empty, the
        agent has auto-detected its outbound IP and wants Council to
        hydrate ``developer_vm.vm_host``.  Forwarded to state-service
        with ``if_empty=True`` so the operator's manual UI override
        (T10.4.followup-b.1) always wins.  Best-effort: a transient
        state-service failure on the host-set is logged and swallowed
        — the last-seen update is the heartbeat's primary contract,
        not host propagation.
        """
        try:
            resp = await self._state.update_developer_vm_last_seen(
                UpdateDeveloperVmLastSeenRequest(
                    vm_id=vm_id, resources=resources,
                ),
            )
        except grpclib.GRPCError as exc:
            # Transient state-service failure shouldn't kill a live
            # agent session — log and keep going.  The watchdog task
            # (T3.6.e) will flip to offline if heartbeats really stop
            # landing in the ledger.
            logger.warning(
                "heartbeat update failed; keeping session open", extra={"error": str(exc)},
            )
            return True

        if resp.vm.enrollment_status == "revoked":
            logger.info(
                "vm revoked mid-session; closing stream", extra={"vm_id": vm_id},
            )
            return False

        # T10.4.followup-b.2: hydrate vm_host from agent self-report.
        # Skipped when the agent's heartbeat carries no value (older
        # agents, or operator explicitly cleared
        # AI_COUNCIL_AGENT_VM_HOST).  Skipped also when the durable
        # row already has any non-empty vm_host (operator UI win) —
        # state-service enforces this via ``if_empty=True``.
        if reported_vm_host:
            await self._maybe_propagate_vm_host(vm_id, reported_vm_host)
        return True

    async def _maybe_propagate_vm_host(
        self, vm_id: str, reported_vm_host: str,
    ) -> None:
        """Forward heartbeat vm_host to state-service, best-effort.

        Failures are logged at WARNING and swallowed: vm_host is a
        convenience layer (operator can always set manually via the
        Settings UI), so a transient state-service blip should not
        affect agent liveness.  state-service's ``if_empty=True``
        guard means a successful call may also be a no-op when the
        operator has already set a value — that's the intended
        precedence.

        INVALID_ARGUMENT from state-service (e.g. operator broke the
        config with a scheme prefix) is logged loudly because it
        means the agent's auto-detection produced an invalid string —
        an operator must investigate the install-script's IP-detect
        output.
        """
        try:
            await self._state.set_developer_vm_host(
                SetDeveloperVmHostRequest(
                    vm_id=vm_id,
                    vm_host=reported_vm_host,
                    if_empty=True,
                ),
            )
        except grpclib.GRPCError as exc:
            level = (
                logging.ERROR
                if exc.status == grpclib.const.Status.INVALID_ARGUMENT
                else logging.WARNING
            )
            logger.log(
                level,
                "vm_host propagation failed",
                extra={
                    "vm_id": vm_id,
                    "reported_vm_host": reported_vm_host,
                    "grpc_status": exc.status.name if exc.status else "unknown",
                    "error": str(exc),
                },
            )

    async def _propagate_agent_version(self, vm_id: str, vm, hello) -> None:  # noqa: ANN001
        """Persist the toolkit version + last-update echo from AgentHello (T-VMU).

        Called once per accepted handshake.  Stores the content-derived
        ``bundle_id`` (the cluster's only source for which toolkit a VM
        runs) plus the human display string, and forwards the agent's
        echoed last-update result so a failed/rolled-back update surfaces
        in the UI even though the agent is now happily on the previous
        bundle.  Best-effort: a state-service blip is logged at WARNING
        and swallowed — version tracking must never gate agent liveness.

        Skips the write when the reported bundle + version match the row we
        just fetched AND there's no last-update echo to fold — a flapping
        agent reconnects often and would otherwise re-write the identical
        row on every handshake.
        """
        if (
            hello.bundle_id == vm.installed_bundle_id
            and hello.agent_version == vm.agent_version
            and not hello.last_update_status
        ):
            return
        try:
            await self._state.record_agent_version(
                RecordAgentVersionRequest(
                    vm_id=vm_id,
                    installed_bundle_id=hello.bundle_id,
                    agent_version=hello.agent_version,
                    last_update_status=hello.last_update_status,
                    last_update_error=hello.last_update_error,
                    last_update_bundle_id=hello.last_update_bundle_id,
                ),
            )
        except grpclib.GRPCError as exc:
            logger.warning(
                "agent_version propagation failed",
                extra={
                    "vm_id": vm_id,
                    "bundle_id": hello.bundle_id,
                    "grpc_status": exc.status.name if exc.status else "unknown",
                    "error": str(exc),
                },
            )


# ----------------------------------------------------------------------
# Module-level helpers
# ----------------------------------------------------------------------


def _extract_bearer(metadata) -> str | None:  # noqa: ANN001 — grpclib MultiDict-like
    """Pull ``Bearer <token>`` out of ``authorization`` metadata, or None."""
    if metadata is None:
        return None
    # grpclib.Metadata supports ``.get``; plain dict also works.
    raw = metadata.get("authorization") if hasattr(metadata, "get") else None
    if not raw or not isinstance(raw, str):
        return None
    if not raw.startswith(_BEARER_PREFIX):
        return None
    return raw[len(_BEARER_PREFIX):].strip() or None


def _ledger_refusal(resp: GetDeveloperVmResponse) -> str:
    """Why the ledger does not admit this agent, or "": the VM must be live, and so must the very
    token it dialled with — a VM's token can be replaced while the VM lives (RN-5.2)."""
    if resp.vm.enrollment_status == "revoked":
        return "vm has been revoked"
    if resp.token_state != VmAgentTokenState.LIVE:
        return _TOKEN_NOT_LIVE
    return ""


async def _send_reject(stream, reason: str) -> None:  # noqa: ANN001
    """Emit hello_ack(accepted=False) then close."""
    logger.info("agent handshake rejected: %s", reason)
    await stream.send_message(
        CouncilMessage(hello_ack=CouncilHelloAck(accepted=False, reason=reason)),
    )


async def _read_first(stream) -> AgentMessage | None:  # noqa: ANN001
    """Read exactly one inbound frame from the stream, or None on EOF."""
    async for msg in stream:
        return msg
    return None


async def _outbound_writer(outbound: asyncio.Queue, stream) -> None:  # noqa: ANN001
    """Drain ``outbound`` into the gRPC stream until cancelled.

    Takes the queue, not the session: the session outlives this stream and
    rotates its queue on the next attach, and a writer reading the session
    attribute would then start draining the SUCCESSOR stream's frames and
    fail to send them.

    Runs as a background task for the lifetime of the stream.  On
    DispatchToAgent (T3.6.d), the internal RPC puts an ``AgentMessage``
    (specifically, a ``CouncilMessage`` wrapping an ``RpcRequest``)
    onto the queue; this coroutine forwards it to the agent.

    Cancellation is the cleanup path — the servicer cancels on
    session end and swallows the CancelledError in its ``finally``.
    A send failure (agent disconnected) is logged and then re-raised
    so the main loop sees the closed stream on its next iteration.
    """
    try:
        while True:
            msg = await outbound.get()
            await stream.send_message(msg)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — transport boundary
        logger.exception("outbound writer failed; closing session")
        raise


def _current_oneof(msg: object, group: str) -> str | None:
    """Return the selected oneof branch name in ``group``, or None.

    betterproto-generated messages expose ``_group_current`` as the
    source of truth for which oneof branch was populated; accessing a
    non-selected branch raises AttributeError.
    """
    groups = getattr(msg, "_group_current", None)
    if isinstance(groups, dict):
        return groups.get(group)
    return None


def _is_duplicate_in_flight_refusal(
    supervisor: TurnSupervisorLike, rpc_response: RpcResponse,
) -> bool:
    """True when this frame is the agent's duplicate-dispatch sentinel.

    Council re-forwarding a RunPrompt whose runner the agent still has
    registered (a gateway restart while the orchestrator keeps retrying)
    is refused with the exact error string minted by council-agent
    ``turn/gates.py::refuse_redelivery``.  The refusal is only the sentinel when the
    turn IS armed here — an identical-looking error for an unknown
    request_id is an ordinary failure and finalizes as usual.
    """
    return (
        rpc_response.error.startswith(DUPLICATE_IN_FLIGHT_PREFIX)
        and rpc_response.request_id in supervisor.armed_turns
    )
