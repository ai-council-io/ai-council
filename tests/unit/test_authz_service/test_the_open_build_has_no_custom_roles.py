"""The open build creates, edits and deletes no role and edits no permission matrix (OC-D20).

Custom roles and the matrix editor belong to a build's extension (ADR-230): the contract's
own methods refuse with FAILED_PRECONDITION and name the feature, and the refusal comes
before the store is touched. The built-in roles (Viewer, Developer, Full Access) are seeded
by the service itself and are not reached through these RPCs.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from unittest.mock import MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.authz.v1 import (
    CreateRoleRequest,
    DeletePermissionRequest,
    SetPermissionRequest,
    SoftDeleteRoleRequest,
    UpdateRoleRequest,
)
from authz_service.servicer import AuthzServiceImpl

_CALLS: dict[str, Callable[[AuthzServiceImpl], Awaitable[object]]] = {
    "create_role": lambda s: s.create_role(CreateRoleRequest(company_id="c-1", name="Contractor")),
    "create_project_role": lambda s: s.create_role(
        CreateRoleRequest(company_id="c-1", name="Contractor", project_id="p-1"),
    ),
    "update_role": lambda s: s.update_role(UpdateRoleRequest(role_id="r-1", name="x")),
    "soft_delete_role": lambda s: s.soft_delete_role(SoftDeleteRoleRequest(role_id="r-1")),
    "set_permission": lambda s: s.set_permission(SetPermissionRequest(
        role_id="r-1", resource_type="project_feature", scope_id="*",
        feature="code", action="view", effect=1,
    )),
    "set_vm_permission": lambda s: s.set_permission(SetPermissionRequest(
        role_id="r-1", resource_type="vm", scope_id="vm-7", action="view", effect=1,
    )),
    "delete_permission": lambda s: s.delete_permission(DeletePermissionRequest(
        role_id="r-1", resource_type="project_feature", feature="code", action="view",
    )),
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
    with pytest.raises(grpclib.GRPCError) as role:
        await _CALLS["create_role"](svc)
    with pytest.raises(grpclib.GRPCError) as matrix:
        await _CALLS["set_permission"](svc)
    assert str(role.value.message).startswith("Custom roles are not part")
    assert str(matrix.value.message).startswith("Editing a role's permissions is not part")
