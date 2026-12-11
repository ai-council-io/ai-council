"""The computers a hooks install reports from (HK-7.4, HK-D11): one's own in Profile, everyone's in
System Health.

A computer reports itself under the key Council was installed with — ``PUT`` as the key's owner,
never gated by a permission, like one's own profile: a person may not be refused their own
computer's record. Listing one's computers needs Profile · View and removing one Profile · Edit, as
for one's API keys. Every person's computers are for the platform administrator only, beside the
rest of System Health, because a computer belongs to a person, not to a company's view of it.
A thin proxy: what "not fully working" means is the computer's own report, carried as it came.
"""

from __future__ import annotations

import logging

from ai_council_proto.ai_council.state.v1 import (
    DeleteHookMachineRequest,
    HookMachine,
    HookMachineAgent,
    HookMachineFunction,
    HookMachineReport,
    ListHookMachinesRequest,
    ReportHookMachineRequest,
)
from ai_council_shared.tenant_scope import scope_every_company
from fastapi import APIRouter, Depends, HTTPException, Request, status
from grpclib import GRPCError

from api_gateway.dependencies import may_list_across_companies, require_permission, require_platform_admin
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.hook_machines import (
    HookMachineAgentView,
    HookMachineFunctionView,
    HookMachineListResponse,
    HookMachineReportBody,
    HookMachineReportedResponse,
    HookMachineResponse,
)
from api_gateway.timestamps import timestamp_to_iso

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/profile/machines", tags=["profile"])
admin_router = APIRouter(
    prefix="/api/v1/admin/system-health", tags=["admin"], dependencies=[Depends(require_platform_admin)],
)

_machines_view = Depends(require_permission(
    "settings", "profile", "view",
    denial_detail="Listing your computers needs the Profile · View permission",
))
_machines_edit = Depends(require_permission(
    "settings", "profile", "edit",
    denial_detail="Removing one of your computers needs the Profile · Edit permission",
))


def _to_response(machine: HookMachine) -> HookMachineResponse:
    report = machine.report
    return HookMachineResponse(
        machine_id=report.machine_id, platform=report.platform, os_name=report.os_name,
        program=report.program, self_update=report.self_update, problems=list(report.problems),
        agents=[
            HookMachineAgentView(id=a.id, name=a.name, installed=list(a.installed), missing=list(a.missing),
                                 not_checked_live=list(a.not_checked_live),
                                 functions=[HookMachineFunctionView(id=f.id, name=f.name, what=f.what,
                                                                    state=f.state, why=list(f.why))
                                            for f in a.functions])
            for a in report.agents
        ],
        council_version=report.council_version, built_at=report.built_at,
        working_copy=report.working_copy, program_stale=report.program_stale,
        fully_working=not report.problems,
        owner_id=machine.user_id, owner_name=machine.user_name, owner_email=machine.user_email,
        first_seen_at=timestamp_to_iso(machine.first_seen_at),
        reported_at=timestamp_to_iso(machine.reported_at),
        silent=machine.silent, silent_after_hours=machine.silent_after_hours,
    )


def _report(machine_id: str, body: HookMachineReportBody) -> HookMachineReport:
    return HookMachineReport(
        machine_id=machine_id, platform=body.platform, os_name=body.os_name, program=body.program,
        self_update=body.self_update, problems=list(body.problems),
        agents=[
            HookMachineAgent(id=a.id, name=a.name, installed=list(a.installed), missing=list(a.missing),
                             not_checked_live=list(a.not_checked_live),
                             functions=[HookMachineFunction(id=f.id, name=f.name, what=f.what, state=f.state,
                                                            why=list(f.why)) for f in a.functions])
            for a in body.agents
        ],
        council_version=body.council_version, built_at=body.built_at,
        working_copy=body.working_copy, program_stale=body.program_stale,
    )


@router.put("/{machine_id}", response_model=HookMachineReportedResponse)
async def report_machine(machine_id: str, body: HookMachineReportBody, request: Request) -> HookMachineReportedResponse:
    """A computer's report of its hooks install, as the owner of the key it came under."""
    try:
        answer = await request.app.state.grpc_pool.state.report_hook_machine(ReportHookMachineRequest(
            user_id=request.state.user_id, company_id=getattr(request.state, "company_id", "") or "",
            report=_report(machine_id, body),
        ))
    except GRPCError as exc:
        logger.warning("ReportHookMachine to state-service failed", exc_info=True)
        raise grpc_error_to_http_text(exc) from exc
    return HookMachineReportedResponse(machine=_to_response(answer.machine), first_report=answer.first_report)


@router.get("", response_model=HookMachineListResponse, dependencies=[_machines_view])
async def list_my_machines(request: Request) -> HookMachineListResponse:
    """The caller's own computers, newest report first."""
    try:
        answer = await request.app.state.grpc_pool.state.list_hook_machines(
            ListHookMachinesRequest(user_id=request.state.user_id),
        )
    except GRPCError as exc:
        logger.warning("ListHookMachines (own) to state-service failed", exc_info=True)
        raise grpc_error_to_http_text(exc) from exc
    return HookMachineListResponse(machines=[_to_response(m) for m in answer.machines])


@router.delete("/{machine_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=[_machines_edit])
async def remove_my_machine(machine_id: str, request: Request) -> None:
    """Forget one of the caller's computers; it comes back with its next report."""
    try:
        await request.app.state.grpc_pool.state.delete_hook_machine(
            DeleteHookMachineRequest(user_id=request.state.user_id, machine_id=machine_id),
        )
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc


@admin_router.get("/machines", response_model=HookMachineListResponse)
async def list_every_machine(request: Request) -> HookMachineListResponse:
    """Every person's computers, for the platform administrator; newest report first."""
    # The router admits only the platform admin already; the authority is restated where the
    # wide lens is minted, so moving this route to another router cannot open it to anyone else.
    if not may_list_across_companies(request):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Platform admin access required")
    try:
        answer = await request.app.state.grpc_pool.state.list_hook_machines(
            ListHookMachinesRequest(scope=scope_every_company()),
        )
    except GRPCError as exc:
        logger.warning("ListHookMachines (every) to state-service failed", exc_info=True)
        raise grpc_error_to_http_text(exc) from exc
    return HookMachineListResponse(machines=[_to_response(m) for m in answer.machines])
