"""Every permission the authz catalog grants is demanded by a check that could refuse it.

WHAT THIS DOES NOT DO. It proves that SOME check asks for each grant, never that the right one
does: `chat:view` was demanded by the `/query` route while the AI Chat itself answered anyone who
could see the project, and this test would have passed over it. Nor does it see a demand made
through a wrapper whose feature is its own parameter (the walk reads helpers' callers only), so a
grant demanded that way is reported as idle — the loud direction. How call sites are found, in the
services and in the UI, and what each walk cannot read, is described in `_permission_sites.py`.

Why it exists (ADR-120): measured 2026-09-21, 16 of the catalog's 46 grants were demanded by no
service at all — `code:edit`, `chat:edit`, `settings:license:view`, `settings:profile:view`, and
twelve more. An administrator could tick any of them in the role matrix, the matrix saved it, and
nothing changed for anybody: a control that reads as working exactly where people look. The
catalog is what the matrix draws, so a grant it offers must be one some check reads.

A grant may be demanded by the UI alone only when the server holds nothing behind it — a page of
static text. Such a grant is declared below with its reason, and the declaration is held both
ways: it must be asked for by the UI, and it must NOT be asked for by a service (then it is not
UI-only any more, and the declaration is a stale excuse).

A grant may also be demanded only by what a paid build adds to a service (ADR-230): its name stays
in the open catalog, the check that reads it is absent from the open tree. Such a grant is
declared the same way, and held to it: no open service may demand it.

The same walk over the UI holds its literal asks to the catalog: a `can('settings', 'x', 'view')`
naming a key no role can hold hides its control from every member of every company, while
platform admins, who bypass the check, see it — the ADR-119 failure, on the other side of the wire.
"""

from __future__ import annotations

import pytest
from authz_service.catalog import PROJECT_FEATURE

from tests.unit.test_authz_service._permission_sites import (
    Demand,
    grantable,
    service_demands,
    ui_demands,
    ui_demands_in,
)

# Grants no server-side check can demand, because the server holds nothing behind them — each
# with the reason. The test below holds each entry to that claim, in both directions.
_ONLY_THE_UI_READS: dict[Demand, str] = {
    ("settings", "backends", "view"): (
        "Settings → AI Backends is static instructions (ADR-025 §1.6: vendor keys never pass "
        "through Council); no route serves it, so hiding the page is all the grant can do"
    ),
}


# Grants only a paid build's extension demands — each with the extension and the reason.
_ONLY_AN_EXTENSION_READS: dict[Demand, str] = {
    ("settings", "license", "view"): (
        "only a paid extension of api-gateway reads this right (OC-1.3); the "
        "name of the right stays in the open catalog (rule 5 of the OC program)"
    ),
    ("settings", "document_sources", "view"): (
        "only the document-source routes of a paid api-gateway extension read this right "
        "(OC-5.5); the name stays in the open catalog (rule 5 of the OC program)"
    ),
    ("settings", "document_sources", "edit"): (
        "only the document-source routes of a paid api-gateway extension read this right "
        "(OC-5.5); the name stays in the open catalog (rule 5 of the OC program)"
    ),
    ("settings", "analysis_sources", "view"): (
        "only the analysis-source routes of a paid api-gateway extension read this right "
        "(OC-5.7, step g); the name stays in the open catalog (rule 5 of the OC program)"
    ),
    ("project_feature", "settings", "view"): (
        "the only server checks of it are the reads of a project's document sources and their "
        "ingest journal, which a paid api-gateway extension serves (OC-5.5); every open check of "
        "project settings asks for `edit`. The name stays in the open catalog (rule 5)"
    ),
}


def _idle(offered: set[Demand], demanded: set[Demand]) -> list[str]:
    """The grants a role can hold that no check asks for, leaving out the declared ones."""
    declared = set(_ONLY_THE_UI_READS) | set(_ONLY_AN_EXTENSION_READS)
    return sorted(":".join(g) for g in offered - demanded - declared)


def _demanded_by_services() -> set[Demand]:
    demands, _ = service_demands()
    return {d for _, d in demands}


def _demanded_by_the_ui() -> set[Demand]:
    demands, _ = ui_demands()
    return {d for _, d in demands}


def test_every_permission_the_catalog_grants_is_demanded() -> None:
    idle = _idle(grantable(), _demanded_by_services())
    assert idle == [], (
        "the authz catalog offers grants that no check reads — an admin can tick them in the role "
        "matrix and nothing changes for anybody. Wire each into the check it names, or remove it "
        "from the catalog (and its stored rows, with a migration):\n" + "\n".join(idle)
    )


@pytest.mark.parametrize("grant", sorted(_ONLY_THE_UI_READS), ids=":".join)
def test_a_grant_declared_ui_only_is_read_by_the_ui_and_by_no_service(grant: Demand) -> None:
    assert grant in grantable(), f"{':'.join(grant)} is declared UI-only but the catalog does not offer it"
    assert grant in _demanded_by_the_ui(), (
        f"{':'.join(grant)} is declared UI-only, but no UI check asks for it either — it is idle"
    )
    assert grant not in _demanded_by_services(), (
        f"{':'.join(grant)} is declared UI-only, but a service demands it now — drop the declaration"
    )


@pytest.mark.parametrize("grant", sorted(_ONLY_AN_EXTENSION_READS), ids=":".join)
def test_a_grant_declared_for_an_extension_is_offered_and_demanded_by_no_open_service(grant: Demand) -> None:
    assert grant in grantable(), f"{':'.join(grant)} is declared for an extension but the catalog does not offer it"
    assert grant not in _demanded_by_services(), (
        f"{':'.join(grant)} is declared for an extension, but an open service demands it now — drop the declaration"
    )


def test_the_ui_asks_are_found() -> None:
    """A walk that read nothing would pass every check below over an empty set."""
    demands, _ = ui_demands()
    found = {d for _, d in demands}
    assert len(demands) >= 15, len(demands)
    assert ("project_create", "disk", "create") in found  # `can(...)` in a component
    assert ("settings", "forges", "view") in found  # `can(...)` inside JSX, in the layout
    assert (PROJECT_FEATURE, "settings", "view") in found  # `<RequireProjectFeature>` in the router


def test_every_ui_ask_site_is_readable() -> None:
    _, unreadable = ui_demands()
    assert unreadable == [], "\n".join(unreadable)


def test_every_permission_the_ui_asks_for_can_be_granted() -> None:
    demands, _ = ui_demands()
    offered = grantable()
    missing = sorted({f"{site}  {':'.join(d)}" for site, d in demands if d not in offered})
    assert missing == [], (
        "the UI asks for a permission no role can hold — the control is hidden from every member "
        "and shown to platform admins, who bypass the check:\n" + "\n".join(missing)
    )


def test_an_idle_grant_is_caught() -> None:
    """Control: a grant offered and asked for by nobody is named; one somebody asks for is not."""
    offered = {(PROJECT_FEATURE, "code", "view"), (PROJECT_FEATURE, "code", "edit")}
    assert _idle(offered, {(PROJECT_FEATURE, "code", "view")}) == ["project_feature:code:edit"]
    assert _idle(offered, offered) == []


def test_the_ui_walk_reads_each_literal_form() -> None:
    """Control: the three forms the gate claims to read, and a role gate it must not read."""
    demands, unreadable = ui_demands_in(
        "const a = can('settings', 'vms', 'view')\n"
        "const b = can(\n  'project_feature',\n  'chat',\n  'edit',\n  id,\n)\n"
        '<RequireProjectFeature feature="chat">\n'
        '<RequireProjectFeature feature="chat" action="edit">\n'
        '<RequirePermission resourceType="settings" feature="backends" action="view">\n'
        "<RequirePermission requireAdmin>\n",
        "fake.tsx",
    )
    assert unreadable == []
    assert [d for _, d in demands] == [
        ("settings", "vms", "view"),
        (PROJECT_FEATURE, "chat", "edit"),
        (PROJECT_FEATURE, "chat", "view"),
        (PROJECT_FEATURE, "chat", "edit"),
        ("settings", "backends", "view"),
    ]
    assert [site for site, _ in demands][:2] == ["fake.tsx:1", "fake.tsx:2"]


def test_the_owner_aware_project_check_is_read_too() -> None:
    """Control: `canOnProject(project, 'chat', 'edit')` is a project_feature ask; a non-literal
    one is reported unless declared."""
    demands, unreadable = ui_demands_in(
        "const a = canOnProject(project, 'chat', 'edit')\n"
        "const b = canOnProject(task?.project, 'code', 'edit')\n"
        "const c = canOnProject(project, feature, 'view')\n",
        "fake.tsx",
    )
    assert [d for _, d in demands] == [
        (PROJECT_FEATURE, "chat", "edit"),
        (PROJECT_FEATURE, "code", "edit"),
    ]
    assert unreadable == ["fake.tsx:3 canOnProject(...): cannot tell which permission it asks for"]


def test_a_call_in_a_comment_is_not_an_ask() -> None:
    """Control: prose that mentions `can()` is neither a demand nor an unreadable site — and the
    `//` of a URL does not open a comment that would hide the ask after it."""
    assert ui_demands_in(
        "// the server's gate: tickets:edit (can() also covers admins)\n"
        "/** `can('settings', 'vms', 'view')` in a doc comment */\n"
        "const url = 'https://example.com'; const ok = can('settings', 'forges', 'view')\n",
        "fake.ts",
    ) == ([("fake.ts:3", ("settings", "forges", "view"))], [])


def test_an_ask_the_ui_walk_cannot_read_is_reported_unless_declared() -> None:
    """Control: a non-literal ask fails by name; the declared form passes; a bare marker fails."""
    source = (
        "items.filter((item) =>\n"
        "  // permission-key: each item's own feature, from the list above\n"
        "  can('project_feature', item.feature, 'view', pid),\n"
        ")\n"
        '<RequireProjectFeature feature={name}>\n'
    )
    demands, unreadable = ui_demands_in(source, "fake.tsx")
    assert demands == []
    assert unreadable == ["fake.tsx:5 <RequireProjectFeature>: cannot tell which permission it asks for"]
    _, bare = ui_demands_in(
        source.replace("permission-key: each item's own feature, from the list above", "permission-key:"),
        "fake.tsx",
    )
    assert "fake.tsx:3 can(...): cannot tell which permission it asks for" in bare
    assert any(line.startswith("fake.tsx:2 a `// permission-key:` marker") for line in bare)
