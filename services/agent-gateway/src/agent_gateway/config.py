"""agent-gateway Settings (T3.6.a, ADR-025 Ingress topology).

Two gRPC surfaces + one HTTP surface — see module docs in
``main.py`` for the full topology rationale.  Ports default to:

* ``public_grpc_port = 50100``  — reachable from VM agents (public)
* ``internal_grpc_port = 50101`` — cluster-private, only orchestrator
  (and future Council-internal callers) dial
* ``http_port = 8010`` — health + Prometheus metrics

All fields env-overridable via ``AI_COUNCIL_AGENT_GATEWAY_*`` prefix
(the shared ``BaseServiceSettings`` strips the first ``AI_COUNCIL_``
and this class' ``model_config`` adds the service-specific tail).
"""
from __future__ import annotations

from ai_council_shared.config import BaseServiceSettings
from pydantic import model_validator
from pydantic_settings import SettingsConfigDict


class Settings(BaseServiceSettings):
    """Runtime settings for the Council-side agent-gateway BFF."""

    model_config = SettingsConfigDict(
        env_prefix="AI_COUNCIL_AGENT_GATEWAY_",
        env_nested_delimiter="__",
        case_sensitive=False,
    )

    service_name: str = "agent-gateway"

    # Public gRPC: terminates the VM agents' reverse-connect stream.
    # JWT gate (T3.6.b) enforces ``type="vm_agent"`` + non-revoked
    # ``developer_vm`` row on every ControlChannel open.
    public_grpc_port: int = 50100

    # Internal gRPC: only orchestrator dials this (ADR-025 Ingress
    # topology).  Carries ``AgentGatewayService.DispatchToAgent`` and
    # ``StreamExecLogs``.  NOT JWT-gated — the cluster-private port
    # IS the trust boundary (docker-compose networking + k8s
    # NetworkPolicy in prod).  Exposing it publicly would let anyone
    # with network reach dispatch op requests to any agent.
    internal_grpc_port: int = 50101

    # HTTP: health probes + Prometheus metrics.  Same shape as every
    # other service in the monorepo.
    http_port: int = 8010

    # state-service holds the authoritative ``developer_vm`` table
    # (T3.2) — the stream handler looks rows up on every hello to
    # confirm the JWT's ``vm_id`` claim is still valid.
    state_service_host: str = "state-service"
    state_service_port: int = 50054

    # forge-service for the agent-initiated request_push_credential
    # handler (T8.3.1.a) — agents request short-lived `git push`
    # credentials JIT, agent-gateway delegates to forge.GetPushCredential.
    forge_service_host: str = "forge-service"
    forge_service_port: int = 50059

    # JWT validation — secret shared with api-gateway so tokens minted
    # at ``Settings → Developer VMs`` (T3.3.b) validate here without a
    # round-trip to state-service.  ``change-me-in-production`` default
    # matches the rest of the compose stack; real deploys override via
    # env (same value that goes into api-gateway's ``JWT_SECRET``).
    jwt_secret: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"

    # Watchdog (T3.6.e, ADR-025): periodically flip silent-online VMs
    # to offline.  Cadence MUST be strictly less than the silence
    # threshold, otherwise a one-tick delay becomes worst-case equal
    # to the whole threshold.  Heartbeat interval on the agent side
    # is 10s (see council-agent Settings.heartbeat_interval_seconds),
    # so 60s silence tolerates ~6 missed heartbeats and a 15s sweep
    # surfaces a disconnect within 75s worst case.
    watchdog_interval_seconds: float = 15.0
    vm_offline_timeout_seconds: int = 60

    # How long an agent's session — its in-flight turns, their watchdogs, their
    # event scoping and their live subscribers — outlives the control stream
    # that was carrying it. A stream ends for reasons that say nothing about
    # whether the agent is working (proxy idle-timeout, dropped TCP, a redial),
    # and its worker keeps running through all of them; ending the turns at
    # that moment reports live work as failed and then discards everything it
    # produces. Sized to cover an agent's reconnect backoff with room to spare
    # while staying well inside ``vm_offline_timeout_seconds``, so a genuinely
    # dead agent is still noticed on the usual schedule.
    agent_reconnect_grace_seconds: float = 30.0

    @model_validator(mode="after")
    def _watchdog_cadence_sane(self) -> Settings:
        if self.watchdog_interval_seconds <= 0:
            raise ValueError(
                "watchdog_interval_seconds must be > 0",
            )
        if self.vm_offline_timeout_seconds <= 0:
            raise ValueError(
                "vm_offline_timeout_seconds must be > 0",
            )
        if self.agent_reconnect_grace_seconds < 0:
            raise ValueError(
                "agent_reconnect_grace_seconds must be >= 0",
            )
        if self.agent_reconnect_grace_seconds >= self.vm_offline_timeout_seconds:
            raise ValueError(
                "agent_reconnect_grace_seconds must be strictly less than "
                "vm_offline_timeout_seconds; a session held past the point "
                "the VM is already marked offline outlives the fact it is "
                "waiting for. "
                f"Got grace={self.agent_reconnect_grace_seconds}s, "
                f"silence={self.vm_offline_timeout_seconds}s.",
            )
        if self.watchdog_interval_seconds >= self.vm_offline_timeout_seconds:
            raise ValueError(
                "watchdog_interval_seconds must be strictly less than "
                "vm_offline_timeout_seconds; otherwise worst-case "
                "detection latency is the full silence window. "
                f"Got interval={self.watchdog_interval_seconds}s, "
                f"silence={self.vm_offline_timeout_seconds}s.",
            )
        return self

    @model_validator(mode="after")
    def _ports_must_differ(self) -> Settings:
        if self.public_grpc_port == self.internal_grpc_port:
            raise ValueError(
                "public_grpc_port and internal_grpc_port must differ; "
                f"got {self.public_grpc_port} on both — exposing the "
                "internal RPC on the public port would skip the JWT "
                "gate and let anyone dispatch ops to any agent.",
            )
        return self
