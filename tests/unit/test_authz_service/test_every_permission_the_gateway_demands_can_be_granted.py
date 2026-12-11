"""Every permission a service demands is one the authz catalog can grant.

WHAT THIS DOES NOT DO. It reads WHICH (resource, feature, action) a call site asks for and checks
that a role could ever hold it. It does not check that a route asks for the RIGHT one — a graph
route gated on `code:view` passes here. It judges only the resource types the catalog governs
(`project_feature`, `settings`, `project_create`): a per-instance grant such as `vm` is written and
read by one module and is not a catalog key. The opposite direction — a grant the catalog offers
that no check reads, a tick in the role matrix that changes nothing — is its own gate,
`test_every_permission_the_catalog_grants_is_demanded.py` (ADR-120), which also holds the UI's
literal asks to the catalog.

Why the direction it does check matters: a key the gateway demands and the catalog does not know
cannot be granted to anyone. Platform admins bypass the check, so every admin-driven test and
screen stays green while every other member of every company is refused — the failure is
invisible exactly where people look. ADR-114 renamed `c4` to `graph` in the catalog, a migration
and the gateway at once; nothing but this test holds the three together.

How the call sites are found — derived from the code, followed through names and constants, and
reported by name when they cannot be read unless the site declares why (`# permission-key:
<reason>`) — is described where it is implemented, `_permission_sites.py`. The one declared site
in the tree is a visibility test that iterates the caller's OWN grants and so demands nothing.
The MCP server's display hints (`TOOL_PERMISSION_HINTS`) are checked as well — a hint naming a key
nobody can hold sends a refused user to ask for the impossible.
"""

from __future__ import annotations

from authz_service.catalog import PROJECT_FEATURE
from mcp_server.enforcement import TOOL_PERMISSION_HINTS

from tests.unit.test_authz_service._permission_sites import (
    demands_in,
    grantable,
    service_demands,
)


def test_the_gateway_demands_are_found() -> None:
    demands, _ = service_demands()
    # A walk that lost its helpers or its alias would find nothing and pass everything.
    assert len(demands) >= 55, len(demands)
    assert (PROJECT_FEATURE, "graph", "view") in {d for _, d in demands}
    # The alias form (`_proj = require_project_permission` in main.py) is the one that gates
    # whole routers; losing it would drop most of the population without failing the floor alone.
    assert any(site.startswith("services/api-gateway/src/api_gateway/main.py:") for site, _ in demands)
    # A demand made outside the gateway, through a module constant: the chat operator mode.
    assert (PROJECT_FEATURE, "chat", "operate") in {
        d for site, d in demands if site.startswith("services/claude-bridge/")
    }


def test_every_demand_site_is_readable() -> None:
    _, unreadable = service_demands()
    assert unreadable == [], "\n".join(unreadable)


def test_every_permission_the_gateway_demands_can_be_granted() -> None:
    demands, _ = service_demands()
    offered = grantable()
    missing = sorted({f"{site}  {':'.join(d)}" for site, d in demands if d not in offered})
    assert missing == [], (
        "the gateway demands a permission the authz catalog cannot grant — every member of every "
        "company is refused it, and platform admins bypass the check, so no admin-driven test "
        "notices:\n" + "\n".join(missing)
    )


def test_every_mcp_permission_hint_names_a_grantable_key() -> None:
    offered = grantable()
    wrong = sorted(
        f"{tool}: {hint}"
        for tool, hint in TOOL_PERMISSION_HINTS.items()
        if (PROJECT_FEATURE, *hint.split(":", 1)) not in offered
    )
    assert len(TOOL_PERMISSION_HINTS) >= 10
    assert wrong == [], "\n".join(wrong)


def test_a_retired_key_is_caught() -> None:
    """Control: the shape ADR-114 had to avoid, a router still gated on the renamed key."""
    demands, unreadable = demands_in(
        "_proj = require_project_permission\n"
        "app.include_router(r, dependencies=[Depends(_proj('c4', 'view'))])\n",
        "fake.py",
    )
    assert unreadable == []
    assert [d for _, d in demands if d not in grantable()] == [(PROJECT_FEATURE, "c4", "view")]


def test_a_key_chosen_at_run_time_is_followed() -> None:
    """Control: both branches of a conditional are demands, and a wrong one is caught."""
    demands, unreadable = demands_in(
        "async def route(request, body):\n"
        "    kinds: list[str] = []\n"
        "    if body.a:\n"
        "        kinds.append('knowledge')\n"
        "    action = 'view' if body.dry_run else 'edit'\n"
        "    for kind in kinds:\n"
        "        await enforce_project_permission(request, pid, feature=kind, action=action)\n"
        "    source = 'forge' if body.remote else 'nowhere'\n"
        "    await enforce_permission(request, resource_type='project_create', feature=source, action='create')\n",
        "fake.py",
    )
    assert unreadable == []
    found = {d for _, d in demands}
    assert (PROJECT_FEATURE, "knowledge", "view") in found
    assert (PROJECT_FEATURE, "knowledge", "edit") in found
    assert [d for d in sorted(found) if d not in grantable()] == [("project_create", "nowhere", "create")]


def test_a_site_may_say_out_loud_why_it_has_no_key() -> None:
    """Control: the declared form passes; a bare or misplaced marker does not."""
    reason = "# permission-key: each candidate comes from the caller's own grants"
    declared = (
        "def visible(grants, pid):\n"
        "    return any(\n"
        f"        {reason}\n"
        "        is_allowed(grants, 'project_feature', pid, feature, action)\n"
        "        for feature, action in pairs(grants)\n"
        "    )\n"
    )
    assert demands_in(declared, "fake.py") == ([], [])
    _, bare = demands_in(declared.replace(reason, "# permission-key:"), "fake.py")
    assert len(bare) == 2, bare  # the call is unreadable again, and the marker is reported
    _, stale = demands_in(
        "# permission-key: nothing here\nrequire_project_permission('code', 'view')\n", "fake.py",
    )
    assert stale == [
        "fake.py:1 a `# permission-key:` marker with no reason, or above no call the gate cannot read",
    ]


def test_a_key_that_cannot_be_followed_is_reported() -> None:
    """Control: a key taken from the request is refused, not skipped."""
    demands, unreadable = demands_in(
        "async def route(request, body):\n"
        "    await enforce_project_permission(request, pid, feature=body.kind, action='view')\n",
        "fake.py",
    )
    assert demands == []
    assert len(unreadable) == 1
    assert "fake.py:2" in unreadable[0]
