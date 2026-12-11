"""Config tests for telemetry-service."""
from __future__ import annotations

import pytest
from ai_council_telemetry.config import Settings


def test_default_ports() -> None:
    s = Settings()
    assert s.service_name == "telemetry-service"
    assert s.grpc_port == 50058
    assert s.http_port == 8008


def test_default_database_url_points_to_telemetry_db() -> None:
    s = Settings()
    assert s.database_url.endswith("/telemetry")
    assert s.database_url.startswith("postgresql+asyncpg://")


def test_env_var_overrides_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "AI_COUNCIL_DATABASE_URL",
        "postgresql+asyncpg://test_user:test_pass@db:5432/telemetry_test",
    )
    s = Settings()
    assert s.database_url == (
        "postgresql+asyncpg://test_user:test_pass@db:5432/telemetry_test"
    )


def test_env_var_overrides_grpc_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AI_COUNCIL_GRPC_PORT", "51058")
    s = Settings()
    assert s.grpc_port == 51058
