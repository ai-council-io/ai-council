"""Scaffold-level smoke tests for task-workspace-service (T-WD-003).

Verifies the wiring without standing up Postgres or Redis: the FastAPI
app exposes the three health endpoints, the cache helpers produce the
ETag-shape ADR-034 promises, and the gRPC servicer surfaces the
forward-looking ``NotImplementedError`` stubs without crashing on
import.  Real RPC behaviour ships in T-WD-005..010.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from task_workspace_service.cache import diff_cache_key, enrichment_cache_key
from task_workspace_service.config import settings
from task_workspace_service.main import create_app

# ---------------------------------------------------------------------------
# Cache key shape
# ---------------------------------------------------------------------------


class TestCacheKeys:
    def test_diff_key_matches_etag_shape(self) -> None:
        key = diff_cache_key("task-uuid", "deadbeef", "cafebabe")
        assert key == "task_workspace:task-uuid:deadbeef:cafebabe"

    def test_enrichment_key_suffixes_diff_key(self) -> None:
        diff = diff_cache_key("task-uuid", "deadbeef", "cafebabe")
        enrich = enrichment_cache_key("task-uuid", "deadbeef", "cafebabe")
        assert enrich == f"{diff}:enrichment"


# ---------------------------------------------------------------------------
# Settings defaults
# ---------------------------------------------------------------------------


class TestSettingsDefaults:
    def test_owns_dedicated_database(self) -> None:
        # ADR-034 § Service shape — own DB, NOT the shared ``ai_council``
        # one.  Drift back to ``ai_council`` would silently mix this
        # service's transient cache snapshots with state-service's
        # canonical task identity.
        assert "ai_council_task_workspace" in settings.database_url

    def test_uses_redis_db_two(self) -> None:
        # rag-service occupies db 0, api-gateway db 1; ADR-034 picks db
        # 2 for this service.  Sharing a db with another service would
        # let either side accidentally KEY-sweep the other's payloads.
        assert settings.redis_url.endswith("/2")

    def test_distinct_ports(self) -> None:
        assert settings.grpc_port == 50059
        assert settings.http_port == 8009


# ---------------------------------------------------------------------------
# HTTP health surface
# ---------------------------------------------------------------------------


@pytest.fixture
def http_client() -> TestClient:
    # The app's lifespan tries to create an async engine + Redis
    # client.  In this smoke test we exercise only the routes that do
    # not touch them (``/health/live`` and ``/health/startup``);
    # ``/health/ready`` is covered by integration tests once the deps
    # exist (T-WD-013).
    app = create_app()
    # TestClient runs the lifespan, so we keep it inside a context to
    # cleanly start/stop.  The lifespan succeeds because creating an
    # ``AsyncEngine`` is non-blocking — the failure modes only surface
    # when a query actually runs.
    return TestClient(app)


class TestHealthRoutes:
    def test_liveness_returns_ok(self, http_client: TestClient) -> None:
        with http_client as client:
            resp = client.get("/health/live")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

    def test_startup_returns_ok(self, http_client: TestClient) -> None:
        with http_client as client:
            resp = client.get("/health/startup")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}


# All four RPCs (GetTaskDiff, InvalidateTaskDiff, EnrichTaskDiff,
# WatchTaskDiff) have shipped.  Their behaviour is covered in the
# dedicated test files: test_get_task_diff.py, test_enrich_task_diff.py,
# test_watch_task_diff.py.
