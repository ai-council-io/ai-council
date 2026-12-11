"""The open build keeps the one company it starts with and manages no list of companies (OC-D8).

authz-service creates the installation's company itself at its first start
(`main._seed_default_company`). Creating another company, suspending or reactivating one and
deleting one belong to a build's extension (ADR-230): the contract's own methods refuse with
FAILED_PRECONDITION and name the feature, and the refusal comes before the store is touched.
Renaming a company and setting its disk root stay open: the one company needs them too.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.authz.v1 import (
    CreateCompanyRequest,
    SoftDeleteCompanyRequest,
    UpdateCompanyRequest,
)
from authz_service.models import Company
from authz_service.servicer import AuthzServiceImpl

_SECOND = "c-2"

_CALLS: dict[str, Callable[[AuthzServiceImpl], Awaitable[object]]] = {
    "create_company": lambda s: s.create_company(CreateCompanyRequest(name="Acme")),
    "suspend_company": lambda s: s.update_company(UpdateCompanyRequest(id=_SECOND, status="suspended")),
    "reactivate_company": lambda s: s.update_company(UpdateCompanyRequest(id=_SECOND, status="active")),
    "suspend_and_rename": lambda s: s.update_company(
        UpdateCompanyRequest(id=_SECOND, name="Renamed", status="suspended"),
    ),
    "soft_delete_company": lambda s: s.soft_delete_company(SoftDeleteCompanyRequest(id=_SECOND)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("call", sorted(_CALLS))
async def test_the_open_build_refuses_before_it_touches_the_store(call: str) -> None:
    repo = MagicMock()
    with pytest.raises(grpclib.GRPCError) as refused:
        await _CALLS[call](AuthzServiceImpl(repo))
    assert refused.value.status == grpclib.const.Status.FAILED_PRECONDITION
    assert "not part of this build of AI Council" in str(refused.value.message)
    assert repo.mock_calls == [], f"{call} reached the store before refusing: {repo.mock_calls}"


@pytest.mark.asyncio
async def test_the_refusal_names_what_is_missing() -> None:
    svc = AuthzServiceImpl(MagicMock())
    refusals: dict[str, str] = {}
    for call in ("create_company", "suspend_company", "soft_delete_company"):
        with pytest.raises(grpclib.GRPCError) as refused:
            await _CALLS[call](svc)
        refusals[call] = str(refused.value.message)

    assert refusals["create_company"].startswith("Creating another company is not part")
    assert refusals["suspend_company"].startswith("Suspending and reactivating a company is not part")
    assert refusals["soft_delete_company"].startswith("Deleting a company is not part")
    assert all("this installation has the one company it was set up with" in m for m in refusals.values())


def _company(**kw: object) -> Company:
    moment = datetime(2026, 1, 1, tzinfo=UTC)
    fields: dict[str, object] = {
        "id": "00000000-0000-0000-0000-000000000001", "name": "Default", "slug": None,
        "status": "active", "created_by": None, "created_at": moment, "updated_at": moment,
        "deleted_at": None,
    }
    fields.update(kw)
    return Company(**fields)


@pytest.mark.asyncio
async def test_the_one_company_is_renamed_and_its_disk_root_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("authz_service.servicer.publish_permissions_changed", AsyncMock())
    repo = MagicMock()
    repo.get_company_by_slug = AsyncMock(return_value=None)
    repo.update_company = AsyncMock(return_value=_company(name="Acme"))
    repo.record_audit = AsyncMock()

    resp = await AuthzServiceImpl(repo).update_company(UpdateCompanyRequest(
        id="00000000-0000-0000-0000-000000000001", name="Acme", slug="acme", disk_root="acme/src",
    ))

    assert resp.company.name == "Acme"
    repo.update_company.assert_awaited_once()
    assert repo.update_company.await_args.kwargs == {
        "name": "Acme", "slug": "acme", "disk_root": "acme/src",
    }
