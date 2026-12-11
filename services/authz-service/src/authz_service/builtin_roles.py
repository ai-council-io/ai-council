"""The built-in roles every company has: Viewer, Developer and Full Access (OC-D20, OC-D23).

They are system roles: their grants are fixed here and cannot be edited, and a role of this name
is created in every company, assigned to nobody. A role a company makes for itself is a
different thing (custom roles are not part of the open core).

Every key the catalog can grant sits in exactly one of the three tiers below. A key added to
:mod:`authz_service.catalog` without a place here fails
``tests/unit/test_authz_service/test_builtin_roles.py``: who may hold a new permission is a
decision, not a default.
"""

from __future__ import annotations

from dataclasses import dataclass

from authz_service.catalog import (
    FULL_ACCESS_ROLE_NAME,
    PROJECT_CREATE,
    PROJECT_FEATURE,
    SETTINGS,
    GrantSpec,
    full_access_grants,
)

Key = tuple[str, str, str]

#: Reads every page of every project of the company and changes nothing; manages only their own
#: profile and hook machines, which are the person's and not the company's.
VIEWER_KEYS: frozenset[Key] = frozenset({
    *(
        (PROJECT_FEATURE, feature, "view")
        for feature in (
            "code", "graph", "quality", "compliance", "conventions",
            "knowledge", "tickets", "chat", "settings", "review",
        )
    ),
    (SETTINGS, "profile", "view"),
    (SETTINGS, "profile", "edit"),
})

#: What Developer holds beyond Viewer: work in a project (code, knowledge, rules, chat, tickets,
#: running a review), their own connections (forges, VMs, ticket and document sources are the
#: person's credentials), and creating a project from a forge. Not the project's settings, not
#: people, not the installation.
DEVELOPER_KEYS: frozenset[Key] = frozenset({
    *(
        (PROJECT_FEATURE, feature, "edit")
        for feature in (
            "code", "graph", "quality", "conventions", "knowledge", "tickets", "chat", "review",
        )
    ),
    (PROJECT_FEATURE, "review", "run"),
    *(
        (SETTINGS, area, action)
        for area in ("forges", "vms", "ticket_sources", "document_sources")
        for action in ("view", "edit")
    ),
    (SETTINGS, "backends", "view"),
    (PROJECT_CREATE, "forge", "create"),
})

#: Held by Full Access alone: configuring a project, the operator chat, everybody's drafts,
#: publishing and dismissing review findings, managing people, the company's forge application,
#: installation-wide pages, and creating a project from the server's disk.
FULL_ACCESS_ONLY_KEYS: frozenset[Key] = frozenset({
    (PROJECT_FEATURE, "settings", "edit"),
    (PROJECT_FEATURE, "chat", "operate"),
    (PROJECT_FEATURE, "knowledge", "export_drafts"),
    (PROJECT_FEATURE, "review", "publish"),
    (PROJECT_FEATURE, "review", "dismiss"),
    (SETTINGS, "user_management", "view"),
    (SETTINGS, "user_management", "edit"),
    (SETTINGS, "forge_providers", "view"),
    (SETTINGS, "forge_providers", "edit"),
    (SETTINGS, "analysis_sources", "view"),
    (SETTINGS, "license", "view"),
    (PROJECT_CREATE, "disk", "create"),
})


@dataclass(frozen=True)
class BuiltinRole:
    name: str
    description: str
    grants: tuple[GrantSpec, ...]


def _grants(keys: frozenset[Key]) -> tuple[GrantSpec, ...]:
    """The keys as allow-grants, in catalog order; project features cover every project."""
    return tuple(g for g in full_access_grants() if (g.resource_type, g.feature, g.action) in keys)


def builtin_roles() -> tuple[BuiltinRole, ...]:
    """The three roles every company has, from the narrowest to Full Access."""
    return (
        BuiltinRole("Viewer", "Sees every project of the company; changes nothing.", _grants(VIEWER_KEYS)),
        BuiltinRole(
            "Developer",
            "Works in every project of the company; no project settings, no people management.",
            _grants(VIEWER_KEYS | DEVELOPER_KEYS),
        ),
        BuiltinRole(FULL_ACCESS_ROLE_NAME, "Full access to all features.", tuple(full_access_grants())),
    )
