"""Who may see a developer VM and who may put it to work (ADR-041 phase 8.1, ADR-120).

WHAT THIS DOES NOT DECIDE. The tenant: a VM of another company is hidden by :func:`require_vm`
before the rule is asked — unless that VM is open to the caller's company (RN-D21) — and a platform
admin never reaches the rule. Nor whether the VM can do
the work: a revoked VM is refused by the caller that wants to run something on it, and an offline
one is the task's own business.

One rule, and every reader asks it — the listing (``GET /vms``), the per-VM routes and task
creation. Each used to answer on its own, and the answers drifted: the ``settings:vms:view`` area
grant listed a VM whose load the same caller could not read, an Edit grant without View managed a
VM that was never listed, and starting a task asked nothing at all, so a task could be pointed at
any VM id, another company's included.

* SEE — list it, read its load: its owner, a company manager, the ``settings:vms:view`` area
  grant (the company's whole fleet, read-only), or a ``vm:<id>:view`` grant. Whoever may use a VM
  sees it too: a VM somebody may work on but cannot find is a VM nobody can pick.
* USE — manage it: change its host, update its toolkit, change the companies it is open to,
  revoke it — and run tasks on it: its owner, a company manager, or a ``vm:<id>:edit`` grant.
  Running an agent spends the owner's vendor subscription and executes code in their environment,
  so a View grant never reaches here, and neither does the area grant — a manager's view without
  a manager's hands.
* RUN — run a task on it: whoever may USE it, and every member of a company the VM is open to
  (``DeveloperVM.shared_company_ids``, RN-D21) — whoever opened it chose to spend it on them. The
  local agent the installer registers is open to the default company from its first moment.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any, Literal

from ai_council_proto.ai_council.state.v1 import GetDeveloperVmRequest
from ai_council_shared.authz_resolution import Grant, is_allowed
from fastapi import HTTPException, Request, status
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from api_gateway.authz_cache import permission_cache
from api_gateway.grpc_errors import grpc_error_to_http_text


@dataclass(frozen=True, slots=True)
class VmAccess:
    """What the caller may do with one VM."""

    sees: bool
    uses: bool
    #: The VM is open to the company the caller works in (RN-D21).
    shared: bool = False

    @property
    def runs(self) -> bool:
        """May run a task on it: whoever manages it, or a member of a company it is open to."""
        return self.uses or self.shared


NO_ACCESS = VmAccess(sees=False, uses=False)
FULL_ACCESS = VmAccess(sees=True, uses=True)

_NOT_FOUND = "VM not found"


def vm_access(
    *,
    user_id: str,
    is_company_manager: bool,
    grants: Iterable[Grant],
    vm_id: str,
    vm_owner_id: str,
) -> VmAccess:
    """The rule itself, for a member whose access is enabled (see the module docstring)."""
    if is_company_manager or vm_owner_id == user_id:
        return FULL_ACCESS
    held = tuple(grants)
    uses = is_allowed(held, "vm", vm_id, "", "edit")
    sees = (
        uses
        or is_allowed(held, "settings", "", "vms", "view")
        or is_allowed(held, "vm", vm_id, "", "view")
    )
    return VmAccess(sees=sees, uses=uses)


def open_to_company(access: VmAccess) -> VmAccess:
    """``access`` on a VM open to the company the caller works in (RN-D21): its members see it and
    run tasks on it; managing it stays with whoever ``access`` already lets manage it."""
    return replace(access, sees=True, shared=True)


AccessOf = Callable[[Any], VmAccess]
"""``access_of(vm)`` — the rule, bound to one caller; ``vm`` is a ``DeveloperVm``."""


async def access_for_caller(request: Request) -> AccessOf:
    """The rule bound to the caller of ``request``: resolved once, asked per VM.

    A platform admin may do anything. A suspended member or a suspended company sees nothing,
    their own VMs included — the freeze every permission check applies before any bypass.
    """
    if getattr(request.state, "user_role", "user") == "admin":
        return lambda _vm: FULL_ACCESS
    user_id = getattr(request.state, "user_id", "") or ""
    company_id = getattr(request.state, "company_id", "") or ""
    eff = await permission_cache.get_effective(request.app.state.grpc_pool, user_id, company_id)
    if eff is None or not eff.access_enabled:
        return lambda _vm: NO_ACCESS

    def access_of(vm: Any) -> VmAccess:  # noqa: ANN401 — the betterproto DeveloperVm
        access = vm_access(
            user_id=user_id,
            is_company_manager=eff.is_company_manager,
            grants=eff.grants,
            vm_id=vm.id,
            vm_owner_id=vm.user_id,
        )
        return open_to_company(access) if company_id in vm.shared_company_ids else access

    return access_of


async def require_vm(
    request: Request, vm_id: str, *, to: Literal["see", "run", "use"], refusal: str = "",
) -> Any:  # noqa: ANN401 — returns the betterproto DeveloperVM
    """The VM, once the caller may ``see`` it, ``run`` a task on it or ``use`` it — otherwise the refusal.

    A VM the caller cannot see answers 404 whatever the reason — missing, another company's, or
    simply not theirs — so nobody can probe which ids exist. A VM they can see but not use answers
    403 with ``refusal`` (``{name}`` is the VM's name): the caller already knows the VM exists, and
    a 404 for a row on their own screen would only mislead.
    """
    try:
        resp = await request.app.state.grpc_pool.state.get_developer_vm(
            GetDeveloperVmRequest(vm_id=vm_id),
        )
    except GRPCError as exc:
        if exc.status is GRPCStatus.NOT_FOUND:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND) from exc
        raise grpc_error_to_http_text(exc) from exc
    vm = resp.vm
    if not vm.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    is_admin = getattr(request.state, "user_role", "user") == "admin"
    caller_company = getattr(request.state, "company_id", "") or ""
    home_elsewhere = bool(vm.company_id) and vm.company_id != caller_company
    if not is_admin and home_elsewhere and caller_company not in vm.shared_company_ids:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    access = (await access_for_caller(request))(vm)
    if not access.sees:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    if not {"see": True, "run": access.runs, "use": access.uses}[to]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=refusal.format(name=vm.name),
        )
    return vm
