"""The RPC that opens a developer machine to companies (RN-D21).

A class of its own, mixed into ``servicer.StateServiceImpl``, which only assembles the areas. Thin,
as every handler there: the set and its audit row are ``vm_company_storage``'s, the wire shape
``developer_vm_wire``'s. Who may ask is the gateway's to decide — a platform admin.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.state.v1 import (
    SetDeveloperVmCompaniesRequest,
    SetDeveloperVmCompaniesResponse,
)

from state_service.developer_vm_wire import vm_to_proto
from state_service.request_checks import require_uuid

if TYPE_CHECKING:
    from state_service.repository import StateRepository


class VmCompanyRpcs:
    """``SetDeveloperVMCompanies``."""

    _repo: StateRepository

    async def set_developer_vm_companies(
        self, set_developer_vm_companies_request: SetDeveloperVmCompaniesRequest,
    ) -> SetDeveloperVmCompaniesResponse:
        req = set_developer_vm_companies_request
        require_uuid(req.vm_id, "vm_id")
        for company_id in req.company_ids:
            require_uuid(company_id, "company_ids")
        vm = await self._repo.set_developer_vm_companies(
            vm_id=req.vm_id, company_ids=sorted(set(req.company_ids)), actor_id=req.actor_id,
        )
        if vm is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"Developer VM not found: {req.vm_id}",
            )
        return SetDeveloperVmCompaniesResponse(vm=vm_to_proto(vm))
