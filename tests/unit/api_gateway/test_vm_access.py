"""Who may see a developer VM and who may put it to work — the one rule every reader uses.

ADR-041 phase 8.1 shared VMs through per-VM grants; ADR-120 opened the company's whole fleet for
reading to the ``settings:vms:view`` area grant. The listing, the per-VM routes and task creation
each answered "may this caller see / use this VM" on their own, and the answers drifted: the area
grant listed a VM whose load the caller could not read, an Edit grant without View managed a VM
that was never listed, and task creation asked nothing at all.
"""

from __future__ import annotations

from ai_council_shared.authz_resolution import Grant
from api_gateway.vm_access import FULL_ACCESS, VmAccess, open_to_company, vm_access

_ME = "user-1"


def _access(*grants: Grant, owner: str = "someone-else", manager: bool = False) -> VmAccess:
    return vm_access(
        user_id=_ME,
        is_company_manager=manager,
        grants=grants,
        vm_id="vm-1",
        vm_owner_id=owner,
    )


def test_the_owner_sees_and_uses_their_vm() -> None:
    assert _access(owner=_ME) == VmAccess(sees=True, uses=True)


def test_a_company_manager_sees_and_uses_every_vm() -> None:
    assert _access(manager=True) == VmAccess(sees=True, uses=True)


def test_no_grant_neither_sees_nor_uses_someone_elses_vm() -> None:
    assert _access() == VmAccess(sees=False, uses=False)


def test_the_area_grant_reads_the_fleet_and_works_on_none_of_it() -> None:
    assert _access(Grant("settings", "", "vms", "view", 1)) == VmAccess(sees=True, uses=False)


def test_a_view_grant_on_the_vm_shows_it_and_does_not_put_it_to_work() -> None:
    # Running an agent spends the owner's vendor subscription and executes code in their
    # environment; a grant labelled View must not hand that over.
    assert _access(Grant("vm", "vm-1", "", "view", 1)) == VmAccess(sees=True, uses=False)


def test_an_edit_grant_uses_the_vm_and_therefore_sees_it() -> None:
    # A VM somebody may work on but not find is a VM nobody can pick.
    assert _access(Grant("vm", "vm-1", "", "edit", 1)) == VmAccess(sees=True, uses=True)


def test_an_edit_grant_on_every_vm_reaches_this_one() -> None:
    assert _access(Grant("vm", "*", "", "edit", 1)) == VmAccess(sees=True, uses=True)


def test_an_edit_grant_on_another_vm_does_not_reach_this_one() -> None:
    assert _access(Grant("vm", "vm-2", "", "edit", 1)) == VmAccess(sees=False, uses=False)


def test_a_deny_on_edit_keeps_the_vm_readable_and_idle() -> None:
    access = _access(
        Grant("settings", "", "vms", "view", 1),
        Grant("vm", "*", "", "edit", 1),
        Grant("vm", "vm-1", "", "edit", 0),
    )
    assert access == VmAccess(sees=True, uses=False)


def test_a_company_the_machine_is_open_to_runs_tasks_there_and_manages_nothing() -> None:
    """RN-D21: a member of a company in the machine's set puts it to work without any grant — the
    local agent is open to the default company right after install. Changing its host, its toolkit
    or its companies, or revoking it, stays with whoever manages it."""
    access = open_to_company(_access())

    assert access == VmAccess(sees=True, uses=False, shared=True)
    assert access.runs


def test_a_machine_open_to_the_company_keeps_whoever_manages_it_managing() -> None:
    assert open_to_company(_access(Grant("vm", "vm-1", "", "edit", 1))).uses
    assert open_to_company(FULL_ACCESS) == VmAccess(sees=True, uses=True, shared=True)


def test_whoever_manages_a_machine_runs_tasks_on_it_and_a_view_grant_does_not() -> None:
    assert _access(owner=_ME).runs
    assert _access(Grant("vm", "vm-1", "", "edit", 1)).runs
    assert not _access(Grant("vm", "vm-1", "", "view", 1)).runs
    assert not _access().runs
