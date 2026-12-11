"""Unit tests for agent-gateway Settings (T3.6.a).

agent-gateway is the Council-side BFF that terminates the VM
agents' ``CouncilAgentService.ControlChannel`` reverse-connect
stream (ADR-025, Ingress topology).  Two gRPC surfaces + one HTTP
surface:

* public gRPC (default 50100) — agents dial from outside the
  Council network with their vm_agent JWT.
* cluster-private gRPC (default 50101) — orchestrator (and future
  Council-internal callers) dial this to dispatch ops to agents
  via ``AgentGatewayService.DispatchToAgent``.
* HTTP (default 8010) — health + metrics.

Config uses ``AI_COUNCIL_AGENT_GATEWAY_*`` env prefix via
``BaseServiceSettings``; default values match the service-ports
table that CLAUDE.md / MEMORY.md expose to ops.
"""
from __future__ import annotations

import pytest


class TestDefaults:
    def test_default_ports_and_service_name(self) -> None:
        from agent_gateway.config import Settings

        settings = Settings()

        assert settings.service_name == "agent-gateway"
        assert settings.public_grpc_port == 50100
        assert settings.internal_grpc_port == 50101
        assert settings.http_port == 8010

    def test_state_service_default_host(self) -> None:
        """agent-gateway consults state-service for developer_vm rows."""
        from agent_gateway.config import Settings

        settings = Settings()

        # Default matches the docker-compose service name used across
        # the monorepo (forge-service uses "state-service:50054" shape
        # too; keep the convention).
        assert settings.state_service_host in {"localhost", "state-service"}
        assert settings.state_service_port == 50054


class TestEnvOverride:
    def test_ports_overridable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AI_COUNCIL_AGENT_GATEWAY_PUBLIC_GRPC_PORT", "60100")
        monkeypatch.setenv("AI_COUNCIL_AGENT_GATEWAY_INTERNAL_GRPC_PORT", "60101")
        monkeypatch.setenv("AI_COUNCIL_AGENT_GATEWAY_HTTP_PORT", "9010")

        from agent_gateway.config import Settings

        settings = Settings()

        assert settings.public_grpc_port == 60100
        assert settings.internal_grpc_port == 60101
        assert settings.http_port == 9010


class TestPortCollisionRejected:
    """Public and internal gRPC ports must differ — same port would
    mean the public side can reach DispatchToAgent too, which breaks
    the ingress topology (internal RPC is not JWT-gated).
    """

    def test_equal_ports_rejected(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pydantic import ValidationError

        monkeypatch.setenv("AI_COUNCIL_AGENT_GATEWAY_PUBLIC_GRPC_PORT", "50100")
        monkeypatch.setenv("AI_COUNCIL_AGENT_GATEWAY_INTERNAL_GRPC_PORT", "50100")

        from agent_gateway.config import Settings

        with pytest.raises(ValidationError) as excinfo:
            Settings()

        msg = str(excinfo.value).lower()
        assert "port" in msg


class TestWatchdogCadence:
    """T3.6.e — watchdog_interval must be strictly less than the
    silence threshold, otherwise worst-case detection latency is the
    whole window.
    """

    def test_defaults_valid(self) -> None:
        from agent_gateway.config import Settings

        settings = Settings()
        assert settings.watchdog_interval_seconds < settings.vm_offline_timeout_seconds
        assert settings.watchdog_interval_seconds == pytest.approx(15.0)
        assert settings.vm_offline_timeout_seconds == 60

    def test_interval_ge_threshold_rejected(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from pydantic import ValidationError

        monkeypatch.setenv(
            "AI_COUNCIL_AGENT_GATEWAY_WATCHDOG_INTERVAL_SECONDS", "60",
        )
        monkeypatch.setenv(
            "AI_COUNCIL_AGENT_GATEWAY_VM_OFFLINE_TIMEOUT_SECONDS", "60",
        )
        from agent_gateway.config import Settings

        with pytest.raises(ValidationError) as excinfo:
            Settings()
        assert "strictly less" in str(excinfo.value).lower()

    def test_zero_interval_rejected(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from pydantic import ValidationError

        monkeypatch.setenv(
            "AI_COUNCIL_AGENT_GATEWAY_WATCHDOG_INTERVAL_SECONDS", "0",
        )
        from agent_gateway.config import Settings

        with pytest.raises(ValidationError):
            Settings()
