"""The built-in roles of the open core (OC-D20, OC-D23): Viewer, Developer, Full Access.

Every key the catalog can grant is placed in exactly one tier — Viewer, what Developer adds, or
Full Access alone — so a key added to the catalog without a decision about who holds it fails
here instead of silently landing on Full Access only. The catalog side is read from its producer,
``full_access_grants()``, not restated.
"""
from __future__ import annotations

from authz_service.builtin_roles import (
    DEVELOPER_KEYS,
    FULL_ACCESS_ONLY_KEYS,
    VIEWER_KEYS,
    builtin_roles,
)
from authz_service.catalog import (
    FULL_ACCESS_ROLE_NAME,
    PROJECT_FEATURE,
    WILDCARD_SCOPE,
    full_access_grants,
)


def _catalog() -> set[tuple[str, str, str]]:
    return {(g.resource_type, g.feature, g.action) for g in full_access_grants()}


def _keys_of(name: str) -> set[tuple[str, str, str]]:
    role = next(r for r in builtin_roles() if r.name == name)
    return {(g.resource_type, g.feature, g.action) for g in role.grants}


def test_every_catalog_key_is_placed_in_one_tier() -> None:
    tiers = (VIEWER_KEYS, DEVELOPER_KEYS, FULL_ACCESS_ONLY_KEYS)
    placed = [key for tier in tiers for key in tier]
    unplaced = _catalog() - set(placed)
    assert not unplaced, f"catalog keys no built-in role decision covers: {sorted(unplaced)}"
    unknown = set(placed) - _catalog()
    assert not unknown, f"tier keys the catalog cannot grant: {sorted(unknown)}"
    assert len(placed) == len(set(placed)), "a key is placed in more than one tier"


def test_the_three_roles_are_viewer_developer_and_full_access() -> None:
    assert [r.name for r in builtin_roles()] == ["Viewer", "Developer", FULL_ACCESS_ROLE_NAME]


def test_viewer_holds_only_its_tier() -> None:
    assert _keys_of("Viewer") == set(VIEWER_KEYS)


def test_developer_is_viewer_plus_its_own_tier() -> None:
    assert _keys_of("Developer") == set(VIEWER_KEYS) | set(DEVELOPER_KEYS)


def test_full_access_holds_the_whole_catalog() -> None:
    assert _keys_of(FULL_ACCESS_ROLE_NAME) == _catalog()


def test_viewer_changes_nothing_in_a_project() -> None:
    """Viewer reads every project page and edits none (OC-D23: «view»)."""
    project = {(f, a) for r, f, a in VIEWER_KEYS if r == PROJECT_FEATURE}
    assert project, "Viewer must open projects"
    assert {a for _, a in project} == {"view"}


def test_developer_holds_no_settings_or_people_management() -> None:
    """OC-D23: Developer works but does not configure the project or manage people."""
    developer = _keys_of("Developer")
    for key in (
        (PROJECT_FEATURE, "settings", "edit"),
        ("settings", "user_management", "view"),
        ("settings", "user_management", "edit"),
        ("settings", "forge_providers", "edit"),
    ):
        assert key not in developer, key


def test_project_grants_are_wildcard_scoped() -> None:
    """A built-in role covers every project of the company (OC-D22): no per-project scope."""
    for role in builtin_roles():
        for grant in role.grants:
            expected = WILDCARD_SCOPE if grant.resource_type == PROJECT_FEATURE else ""
            assert grant.scope_id == expected, (role.name, grant)
