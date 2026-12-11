"""Static checks on the docker-compose wiring for task-workspace-service
(T-WD-013, ADR-034).

These tests parse ``infrastructure/docker-compose.yml`` and the postgres
``bootstrap.sh`` script as text — no real compose run.  They catch the
drift class «I added a config field but forgot the env var», «I changed
the port and only one of two places saw it», «bootstrap creates the
role but not the database».
"""
from __future__ import annotations

from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE = _REPO_ROOT / "infrastructure" / "docker-compose.yml"
_BOOTSTRAP = _REPO_ROOT / "infrastructure" / "postgres" / "bootstrap.sh"


@pytest.fixture(scope="module")
def compose_text() -> str:
    return _COMPOSE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def bootstrap_text() -> str:
    return _BOOTSTRAP.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# task-workspace-service service block
# ---------------------------------------------------------------------------


class TestTaskWorkspaceServiceBlock:
    def test_service_block_exists(self, compose_text: str) -> None:
        assert "task-workspace-service:" in compose_text, (
            "task-workspace-service section missing from docker-compose.yml"
        )

    def test_dockerfile_path_correct(self, compose_text: str) -> None:
        # Build context resolves the new Dockerfile we created in T-WD-003.
        assert (
            "services/task-workspace-service/Dockerfile" in compose_text
        )

    def test_database_url_points_to_own_database(self, compose_text: str) -> None:
        # Database name is load-bearing — it MUST be the dedicated
        # ai_council_task_workspace DB (not the shared ai_council).
        # Owner must be the dedicated role bootstrap creates.
        assert "task_workspace_user" in compose_text
        assert "ai_council_task_workspace" in compose_text
        # Driver is the same async asyncpg one state-service uses.
        assert "postgresql+asyncpg://task_workspace_user:" in compose_text

    def test_redis_url_uses_db_2(self, compose_text: str) -> None:
        # rag=0, gateway=1, task-workspace=2 (ADR-034).  Sharing a db
        # with another service would let either side accidentally
        # KEY-sweep the other's payloads.
        assert "redis://redis:6379/2" in compose_text

    def test_grpc_and_http_ports_match_config_defaults(
        self, compose_text: str,
    ) -> None:
        # Pin the port pair that ADR-034 reserved for this service.
        assert 'AI_COUNCIL_GRPC_PORT: "50059"' in compose_text
        assert 'AI_COUNCIL_HTTP_PORT: "8009"' in compose_text


# ---------------------------------------------------------------------------
# postgres-bootstrap wiring
# ---------------------------------------------------------------------------


class TestPostgresBootstrap:
    def test_compose_passes_password_env_var(self, compose_text: str) -> None:
        # The init container needs the password to provision the role.
        assert "TASK_WORKSPACE_USER_PASSWORD:" in compose_text

    def test_bootstrap_requires_password_env(self, bootstrap_text: str) -> None:
        # Bootstrap fails fast (set -u) if the password env is missing —
        # easier to debug than a silent ALTER ROLE with empty password.
        assert "TASK_WORKSPACE_USER_PASSWORD:?" in bootstrap_text

    def test_bootstrap_creates_role(self, bootstrap_text: str) -> None:
        # Idempotent CREATE ROLE — re-deploys must not crash on
        # existing role.
        assert "CREATE ROLE task_workspace_user" in bootstrap_text

    def test_bootstrap_creates_database(self, bootstrap_text: str) -> None:
        assert "CREATE DATABASE ai_council_task_workspace" in bootstrap_text

    def test_bootstrap_grants_privileges(self, bootstrap_text: str) -> None:
        # The role must be able to connect + own the schema for alembic
        # to run migrations on first deploy.
        assert "GRANT CONNECT ON DATABASE ai_council_task_workspace" in bootstrap_text
        assert "GRANT ALL PRIVILEGES ON SCHEMA public TO task_workspace_user" in bootstrap_text


# ---------------------------------------------------------------------------
# Cross-service consistency
# ---------------------------------------------------------------------------


class TestCrossServiceConsistency:
    def test_dependent_services_reference_correct_host(
        self, compose_text: str,
    ) -> None:
        # api-gateway + rag-service config defaults point at
        # ``task-workspace-service:50059``.  When the compose explicitly
        # overrides the host (e.g. for a side-deploy), the port must
        # still match.  Today the compose lets defaults stand — verify
        # the service's own GRPC port is 50059 so callers' defaults
        # work without any explicit ENV override.
        # No explicit AI_COUNCIL_TASK_WORKSPACE_SERVICE_HOST overrides
        # in the compose => confirms the «defaults stand» path.
        # If a future change adds an override, this test is the canary.
        assert "AI_COUNCIL_TASK_WORKSPACE_SERVICE_HOST" not in compose_text, (
            "If you add a host override, also update the dependent services' "
            "configs to match — and update this test to verify the new pin."
        )
