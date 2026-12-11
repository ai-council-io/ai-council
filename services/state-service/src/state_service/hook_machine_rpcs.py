"""The hook machine RPCs: a computer's report of its hooks install, the listing, and removing a row.

``ReportHookMachine`` and ``DeleteHookMachine`` act for the person the gateway authenticated — the
owner of the key a computer reported under — and refuse a request that names no one. A listing is
one person's computers, or a tenant lens for the platform administrator's System Health; a request
with neither is refused, so "I could not tell whose" never reads as "everyone's". Mixed into
``servicer.StateServiceImpl``, which only assembles the areas.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    DeleteHookMachineRequest,
    DeleteHookMachineResponse,
    HookMachine,
    HookMachineAgent,
    HookMachineFunction,
    HookMachineReport,
    ListHookMachinesRequest,
    ListHookMachinesResponse,
    ReportHookMachineRequest,
    ReportHookMachineResponse,
)
from ai_council_shared.tenant_scope import company_filter

from state_service.config import settings
from state_service.hook_machine_storage import MachineReport
from state_service.request_checks import require_uuid

if TYPE_CHECKING:
    from state_service import models
    from state_service.repository import StateRepository

#: A computer reports a handful of agents and problems; a report far past this is not a report.
MAX_LISTED = 64


def _report_from_proto(report: HookMachineReport) -> MachineReport:
    if len(report.problems) > MAX_LISTED or len(report.agents) > MAX_LISTED:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"a report names at most {MAX_LISTED} problems and {MAX_LISTED} agents",
        )
    return MachineReport(
        machine_id=require_uuid(report.machine_id, "report.machine_id"),
        platform=report.platform, os_name=report.os_name, program=report.program,
        self_update=report.self_update, problems=tuple(report.problems),
        agents=tuple(
            {"id": a.id, "name": a.name, "installed": list(a.installed), "missing": list(a.missing),
             "not_checked_live": list(a.not_checked_live),
             "functions": [_function_to_row(f) for f in a.functions]}
            for a in report.agents
        ),
        council_version=report.council_version, built_at=report.built_at,
        working_copy=report.working_copy, program_stale=report.program_stale,
    )


def _machine_to_proto(machine: models.HookMachine, owner: models.User) -> HookMachine:
    return HookMachine(
        report=HookMachineReport(
            machine_id=machine.machine_id, platform=machine.platform, os_name=machine.os_name,
            program=machine.program, self_update=machine.self_update, problems=list(machine.problems),
            agents=[
                HookMachineAgent(
                    id=str(a.get("id", "")), name=str(a.get("name", "")),
                    installed=[str(x) for x in a.get("installed", [])],
                    missing=[str(x) for x in a.get("missing", [])],
                    # A row reported before the list existed carries no such key: nothing unchecked.
                    not_checked_live=[str(x) for x in a.get("not_checked_live", [])],
                    # Likewise a row from an install older than the functions: none are known.
                    functions=[_function_from_row(f) for f in a.get("functions", [])],
                )
                for a in machine.agents
            ],
            council_version=machine.council_version, built_at=machine.built_at,
            working_copy=machine.working_copy, program_stale=machine.program_stale,
        ),
        user_id=owner.id, user_name=owner.name or "", user_email=owner.email or "",
        company_id=machine.company_id or "",
        first_seen_at=Timestamp(seconds=int(machine.first_seen_at.timestamp())),
        reported_at=Timestamp(seconds=int(machine.reported_at.timestamp())),
        silent=is_silent(machine.reported_at),
        silent_after_hours=settings.hook_machine_silent_after_hours,
    )


def is_silent(reported_at: datetime, now: datetime | None = None) -> bool:
    """Whether the computer has sent no report for longer than the setting allows."""
    now = now or datetime.now(UTC)
    return now - reported_at > timedelta(hours=settings.hook_machine_silent_after_hours)


def _function_to_row(function: HookMachineFunction) -> dict[str, object]:
    return {"id": function.id, "name": function.name, "what": function.what, "state": function.state,
            "why": list(function.why)}


def _function_from_row(row: dict[str, object]) -> HookMachineFunction:
    why = row.get("why", [])
    return HookMachineFunction(
        id=str(row.get("id", "")), name=str(row.get("name", "")), what=str(row.get("what", "")),
        state=str(row.get("state", "")), why=[str(x) for x in why] if isinstance(why, list) else [],
    )


class HookMachineRpcs:
    """``ReportHookMachine``, ``ListHookMachines``, ``DeleteHookMachine``."""

    _repo: StateRepository

    async def report_hook_machine(
        self, report_hook_machine_request: ReportHookMachineRequest,
    ) -> ReportHookMachineResponse:
        req = report_hook_machine_request
        user_id = require_uuid(req.user_id, "user_id")
        report = _report_from_proto(req.report)
        company_id = require_uuid(req.company_id, "company_id") if req.company_id else None
        machine, first = await self._repo.record_hook_machine(
            user_id=user_id, company_id=company_id, report=report,
        )
        owner = await self._repo.get_user(user_id)
        if owner is None:
            raise grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, f"User not found: {user_id}")
        return ReportHookMachineResponse(machine=_machine_to_proto(machine, owner), first_report=first)

    async def list_hook_machines(
        self, list_hook_machines_request: ListHookMachinesRequest,
    ) -> ListHookMachinesResponse:
        req = list_hook_machines_request
        if req.user_id:
            user_id: str | None = require_uuid(req.user_id, "user_id")
            company_id = None
        else:
            # Its own statement, before any read: an unscoped request is refused here.
            company_id = company_filter(req.scope)
            user_id = None
        rows = await self._repo.list_hook_machines(user_id=user_id, company_id=company_id)
        return ListHookMachinesResponse(machines=[_machine_to_proto(m, owner) for m, owner in rows])

    async def delete_hook_machine(
        self, delete_hook_machine_request: DeleteHookMachineRequest,
    ) -> DeleteHookMachineResponse:
        req = delete_hook_machine_request
        user_id = require_uuid(req.user_id, "user_id")
        machine_id = require_uuid(req.machine_id, "machine_id")
        if not await self._repo.delete_hook_machine(user_id=user_id, machine_id=machine_id):
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, f"No computer {machine_id} of yours is known to Council",
            )
        return DeleteHookMachineResponse()
