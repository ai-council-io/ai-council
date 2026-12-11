"""The RBAC catalog: the uniform view/edit product plus per-feature actions."""
from __future__ import annotations

from authz_service.catalog import (
    ACTIONS,
    CHAT_FEATURE,
    DISMISS_ACTION,
    FEATURE_ACTIONS,
    OPERATE_ACTION,
    PROJECT_CREATE,
    PROJECT_FEATURE,
    PROJECT_FEATURES,
    PUBLISH_ACTION,
    REVIEW_FEATURE,
    RUN_ACTION,
    SETTINGS,
    SETTINGS_FEATURES,
    VIEW_ONLY_FEATURES,
    WILDCARD_SCOPE,
    GrantSpec,
    actions_for,
    full_access_grants,
    is_grantable,
)


def test_operate_is_not_in_the_uniform_action_product() -> None:
    """``ACTIONS`` is multiplied by every feature, so a feature-specific action
    there would mint nonsense grants like ``code:operate``."""
    assert OPERATE_ACTION not in ACTIONS
    assert FEATURE_ACTIONS[CHAT_FEATURE] == (OPERATE_ACTION,)


def test_full_access_includes_chat_operate() -> None:
    grants = full_access_grants()
    assert (
        GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, CHAT_FEATURE, OPERATE_ACTION)
        in grants
    )


def test_operate_is_granted_on_chat_only() -> None:
    operate = [g for g in full_access_grants() if g.action == OPERATE_ACTION]
    assert [g.feature for g in operate] == [CHAT_FEATURE]


def test_every_project_feature_gets_view_and_all_but_the_view_only_get_edit() -> None:
    grants = {(g.feature, g.action) for g in full_access_grants()
              if g.resource_type == PROJECT_FEATURE}
    for feature in PROJECT_FEATURES:
        assert (feature, "view") in grants
        assert ((feature, "edit") in grants) is (feature not in VIEW_ONLY_FEATURES[PROJECT_FEATURE])


def test_the_view_only_features_are_the_ones_nothing_can_be_given_to_change() -> None:
    """ADR-120. Compliance only reads; license, AI backends and analysis sources are
    installation-wide and stay with the platform admin, whom no role can create. An ``edit``
    cell on any of them would be a tick that authorises nothing."""
    expected = {
        PROJECT_FEATURE: frozenset({"compliance"}),
        SETTINGS: frozenset({"license", "backends", "analysis_sources"}),
    }
    assert expected == VIEW_ONLY_FEATURES
    for resource_type, features in VIEW_ONLY_FEATURES.items():
        known = PROJECT_FEATURES if resource_type == PROJECT_FEATURE else SETTINGS_FEATURES
        assert features <= set(known), "a view-only feature the catalog does not know"
        for feature in features:
            assert actions_for(resource_type, feature)[:1] == ("view",)
            assert "edit" not in actions_for(resource_type, feature)
    grants = full_access_grants()
    assert GrantSpec(SETTINGS, "", "license", "view") in grants
    assert GrantSpec(SETTINGS, "", "license", "edit") not in grants
    assert GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, "compliance", "edit") not in grants


def test_is_grantable_is_exactly_what_full_access_holds() -> None:
    """One producer: the check that refuses a write and the role that holds everything read
    the same catalog, so a key cannot be refused by one and granted by the other."""
    held = {(g.resource_type, g.feature, g.action) for g in full_access_grants()}
    for resource_type, feature, action in held:
        assert is_grantable(resource_type, feature, action)
    # The shapes that are NOT in the catalog, one per way of being absent.
    assert not is_grantable(SETTINGS, "license", "edit")  # a removed cell
    assert not is_grantable(PROJECT_FEATURE, "code", "operate")  # a per-feature action elsewhere
    assert not is_grantable(PROJECT_FEATURE, "c4", "view")  # a retired feature
    assert not is_grantable(SETTINGS, "code", "view")  # a feature of another resource type
    assert not is_grantable(PROJECT_CREATE, "disk", "view")  # the wrong action for a source
    assert not is_grantable("vm", "", "view")  # not a catalog resource at all


def test_grants_are_unique() -> None:
    """set_permission upserts on this key; duplicates would be silent no-ops but
    signal a catalog bug."""
    grants = full_access_grants()
    keys = {(g.resource_type, g.scope_id, g.feature, g.action) for g in grants}
    assert len(keys) == len(grants)


def test_ticketing_has_dedicated_resources() -> None:
    """Tickets get their OWN project feature + settings area (ADR-056), not the
    borrowed ``knowledge`` / ``document_sources`` grants they launched on."""
    grants = full_access_grants()
    assert GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, "tickets", "view") in grants
    assert GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, "tickets", "edit") in grants
    assert GrantSpec(SETTINGS, "", "ticket_sources", "view") in grants
    assert GrantSpec(SETTINGS, "", "ticket_sources", "edit") in grants


def test_settings_and_create_sections_are_untouched() -> None:
    grants = full_access_grants()
    assert any(g.resource_type == SETTINGS and g.action == "edit" for g in grants)
    assert any(g.resource_type == PROJECT_CREATE and g.action == "create" for g in grants)


def test_review_is_a_project_feature_with_its_own_actions() -> None:
    """Code review is granted like any other feature (view/edit) plus three actions
    of its own: starting a run, publishing its findings to the forge, and marking a
    finding as not an issue (ADR-162)."""
    assert REVIEW_FEATURE in PROJECT_FEATURES
    assert FEATURE_ACTIONS[REVIEW_FEATURE] == (RUN_ACTION, PUBLISH_ACTION, DISMISS_ACTION)
    for action in (RUN_ACTION, PUBLISH_ACTION, DISMISS_ACTION):
        assert action not in ACTIONS


def test_full_access_includes_review_run_publish_and_dismiss() -> None:
    grants = full_access_grants()
    for action in (RUN_ACTION, PUBLISH_ACTION, DISMISS_ACTION):
        assert (
            GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, REVIEW_FEATURE, action)
            in grants
        )


def test_run_and_publish_are_granted_on_review_only() -> None:
    """The mirror of the chat:operate rule — a per-feature action must not leak
    into the uniform product, where it would mint grants like ``code:run``."""
    for action in (RUN_ACTION, PUBLISH_ACTION):
        holders = [g.feature for g in full_access_grants() if g.action == action]
        assert holders == [REVIEW_FEATURE]


def test_the_graph_feature_replaced_the_retired_pages() -> None:
    """ADR-114. The C4, Dependencies and Expert Review pages were removed, and the
    grant that used to be called ``c4`` always governed more than C4: the entity
    graph, the branch list and the agent's ``get_dependency_graph``. It is
    ``graph`` now, and the two features with nothing left to gate are gone —
    a grant that authorises no capability reads as a working feature to whoever
    greps the catalog later. Stored rows are carried by migration 0009."""
    assert "graph" in PROJECT_FEATURES
    assert {"c4", "dependencies", "expert_review"}.isdisjoint(PROJECT_FEATURES)
    grants = full_access_grants()
    assert GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, "graph", "view") in grants
    assert GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, "graph", "edit") in grants


def test_dismiss_is_granted_because_the_judgement_is_now_stored() -> None:
    """Until ADR-162 this test pinned the ABSENCE of ``dismiss``: no human judgement
    was stored against a finding, so a grant would have authorised nothing. The
    judgement is stored now (a `:ReviewDismissal` node keyed by the finding's
    fingerprint on its line), so the right to make it is a real, separate grant —
    marking a finding "not an issue" changes what everyone reads about a change."""
    assert DISMISS_ACTION == "dismiss"
    assert GrantSpec(
        PROJECT_FEATURE, WILDCARD_SCOPE, REVIEW_FEATURE, DISMISS_ACTION,
    ) in full_access_grants()
