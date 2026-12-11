"""Config smoke tests for forge-service (T1.2, ADR-024)."""
from __future__ import annotations

import pytest


def test_default_ports_match_service_table() -> None:
    """MEMORY.md/CLAUDE.md service-ports table: gRPC 50059, HTTP 8009."""
    from forge_service.config import Settings

    s = Settings()
    assert s.service_name == "forge-service"
    assert s.grpc_port == 50059
    assert s.http_port == 8009


def test_env_prefix_respected(monkeypatch: pytest.MonkeyPatch) -> None:
    """All ports must honour the AI_COUNCIL_ prefix convention."""
    monkeypatch.setenv("AI_COUNCIL_GRPC_PORT", "60059")
    monkeypatch.setenv("AI_COUNCIL_HTTP_PORT", "9009")
    from forge_service.config import Settings

    s = Settings()
    assert s.grpc_port == 60059
    assert s.http_port == 9009


def test_state_service_defaults() -> None:
    from forge_service.config import Settings

    s = Settings()
    assert s.state_service_host == "localhost"
    assert s.state_service_port == 50054
