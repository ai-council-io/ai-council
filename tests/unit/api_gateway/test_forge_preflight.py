from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.forge.v1 import CheckForgeDestinationsResponse, ForgeDestinationCheck
from api_gateway.routes.system_health import router
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient


@pytest.mark.parametrize(("role", "read_only", "code"), [
    ("user", False, 403), ("company_admin", False, 403), ("admin", True, 403), ("admin", False, 200),
])
def test_platform_only(role: str, read_only: bool, code: int) -> None:
    app = FastAPI()
    app.include_router(router)
    report = CheckForgeDestinationsResponse(
        checked_at="2026-12-16", complete=False, issues=["legacy_gitlab"],
        checks=[ForgeDestinationCheck(
            provider="gitlab", role="web", host="git.test", verdict="internal", refused_ip="10.0.0.1",
        )],
    )
    check = AsyncMock(return_value=report)
    app.state.grpc_pool = SimpleNamespace(forge=SimpleNamespace(check_forge_destinations=check))

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.user_role = role
        request.state.read_only = read_only
        return await call_next(request)

    with TestClient(app) as client:
        response = client.post("/api/v1/admin/system-health/forge-destinations")
    assert response.status_code == code
    if code == 403:
        check.assert_not_awaited()
        assert "git.test" not in response.text
    else:
        check.assert_awaited_once()
        assert response.json() == asdict(report)
