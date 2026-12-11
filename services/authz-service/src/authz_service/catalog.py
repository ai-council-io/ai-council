"""Canonical RBAC resource/feature catalog + the Full Access grant set.

ADR-041, phase 2.4. This is the single source of truth for the gateable features the
permission matrix (phase 6 UI) draws, the keys ``set_permission`` accepts, and the
system "Full Access" role, which holds every catalog entry (at scope ``'*'`` for
project features). The narrower built-in roles take their keys from here too
(:mod:`authz_service.builtin_roles`). No built-in role is handed to anybody
automatically (strict default-deny, phase 2.4-rev): an admin assigns one.

Every key here must be demanded by some check (ADR-120): a grant nothing reads
is a tick in the matrix that changes nothing. Both directions are gated —
``tests/unit/test_authz_service/test_every_permission_the_gateway_demands_can_be_granted.py``
and ``…/test_every_permission_the_catalog_grants_is_demanded.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

# Resource types (mirror the gateway dependency discriminators).
PROJECT_FEATURE = "project_feature"
SETTINGS = "settings"
PROJECT_CREATE = "project_create"

WILDCARD_SCOPE = "*"

# Per-project features (Code … AI Chat).
PROJECT_FEATURES: tuple[str, ...] = (
    "code",
    # The project graph: the neighbourhood of an entity, the branch list, and
    # the agent's get_dependency_graph. Called ``c4`` until ADR-114 removed the
    # C4 page it was named after; migration 0009 renamed the stored grants.
    "graph",
    "quality",
    "compliance",
    "conventions",
    "knowledge",
    "tickets",
    "chat",
    # Project configuration surface (/projects/:id/settings): repositories,
    # document sources, friendly projects, quality commands, backup, danger
    # zone. ``view`` opens the page; ``edit`` is what every mutating
    # project-config endpoint checks (alongside the owner bypass), so a
    # company can delegate "may configure this project" without transferring
    # ownership.
    "settings",
    # Automatic code review: a model judging a change against the project's
    # conventions. ``view`` reads the findings; ``run`` and ``publish`` are its
    # own actions below, because starting a run costs model time and publishing
    # writes to somebody else's merge request.
    "review",
)

# Settings areas a role can grant access to.
SETTINGS_FEATURES: tuple[str, ...] = (
    "profile",
    "forges",
    "vms",
    "backends",
    "license",
    "user_management",
    "forge_providers",
    "analysis_sources",
    "document_sources",
    "ticket_sources",
)

# Create-project sources (each gateable separately).
PROJECT_CREATE_SOURCES: tuple[str, ...] = ("disk", "forge")

# The uniform actions, applied to every project feature and settings area except the
# view-only ones (:data:`VIEW_ONLY_FEATURES`), which get ``view`` alone.
ACTIONS: tuple[str, ...] = ("view", "edit")

CHAT_FEATURE = "chat"
# ADR-050. Grants the AI Chat its ``operator`` profile: remote mutations (create
# a Jira ticket, call an API) and downloads into the session scratch directory.
# The project tree, ``git push`` and mutating SQL stay denied regardless.
#
# Deliberately NOT added to :data:`ACTIONS`: that tuple is multiplied by every
# feature, which would mint meaningless grants like ``code:operate``. Actions
# that belong to a single feature live in :data:`FEATURE_ACTIONS` instead — this
# is the "action-extensible without a schema change" the model was built for.
OPERATE_ACTION = "operate"

KNOWLEDGE_FEATURE = "knowledge"
# AF-123. Grants the right to export a project's knowledge bundle INCLUDING
# other people's private drafts — the only surface that hands one person's
# unpublished notes to another, and it exists because the alternative is worse:
# a project migrating between installations would silently leave everybody's
# notebooks behind. Everyone else exports their own drafts and is told, in the
# response headers, how many rows were withheld.
#
# A separate action rather than a widening of `knowledge:edit`, for the same
# reason `operate` is separate from `chat:edit`: reading everyone's drafts is
# not "editing knowledge harder", and a company must be able to delegate the
# migration without also handing over the ordinary editing rights (or the other
# way round). Not in ACTIONS, which is multiplied by every feature and would
# mint meaningless grants like `code:export_drafts`.
EXPORT_DRAFTS_ACTION = "export_drafts"

REVIEW_FEATURE = "review"
# Starting a review run: it spends model time on somebody's behalf, so it is
# separately grantable from reading what previous runs found. Reading is
# ``review:view``; this is the right to make the machine work.
RUN_ACTION = "run"
# Writing the findings into the merge request, where the author's colleagues
# read them. A run stays inside Council until somebody with this grant decides
# its output is worth showing — which is why publishing is not "editing review
# harder" and cannot ride on ``review:edit``.
PUBLISH_ACTION = "publish"
# Marking a finding "not an issue" on its change (ADR-162). It changes what every
# reader of that change sees — the finding stops counting against the merge check
# and stops being offered for publication — so it carries its author and is its
# own grant rather than riding on ``review:view``. Until ADR-162 this action was
# absent on purpose: no human judgement was stored, so there was nothing to grant.
DISMISS_ACTION = "dismiss"

# Per-feature actions outside the uniform view/edit product: feature → actions.
FEATURE_ACTIONS: dict[str, tuple[str, ...]] = {
    CHAT_FEATURE: (OPERATE_ACTION,),
    KNOWLEDGE_FEATURE: (EXPORT_DRAFTS_ACTION,),
    REVIEW_FEATURE: (RUN_ACTION, PUBLISH_ACTION, DISMISS_ACTION),
}

# Features with something to READ and nothing a role may be given to CHANGE (ADR-120). Their
# ``edit`` is not in the catalog: the role matrix draws no cell for it and ``set_permission``
# refuses the row, because a tick that authorises nothing reads as a working control.
#   compliance        — the project's compliance page only reads; nothing on the server writes it.
#   license, backends, analysis_sources — installation-wide. Changing them stays with the
#                       platform admin (``require_admin``), whom no role can make.
VIEW_ONLY_FEATURES: dict[str, frozenset[str]] = {
    PROJECT_FEATURE: frozenset({"compliance"}),
    SETTINGS: frozenset({"license", "backends", "analysis_sources"}),
}

CREATE_ACTION = "create"

FULL_ACCESS_ROLE_NAME = "Full Access"


@dataclass(frozen=True)
class GrantSpec:
    resource_type: str
    scope_id: str
    feature: str
    action: str


def actions_for(resource_type: str, feature: str) -> tuple[str, ...]:
    """Every action the catalog grants on one feature of one resource type.

    Empty for a resource type or a feature the catalog does not govern — a per-instance
    grant such as ``vm:<vm_id>`` is written and read by its own module and is not a catalog
    key, so this says nothing about it either way.
    """
    if resource_type == PROJECT_CREATE:
        return (CREATE_ACTION,) if feature in PROJECT_CREATE_SOURCES else ()
    if resource_type == PROJECT_FEATURE:
        known, own = PROJECT_FEATURES, FEATURE_ACTIONS.get(feature, ())
    elif resource_type == SETTINGS:
        known, own = SETTINGS_FEATURES, ()
    else:
        return ()
    if feature not in known:
        return ()
    uniform = ("view",) if feature in VIEW_ONLY_FEATURES.get(resource_type, ()) else ACTIONS
    return (*uniform, *own)


def is_grantable(resource_type: str, feature: str, action: str) -> bool:
    """Whether a role can hold this key: the same answer :func:`full_access_grants` gives."""
    return action in actions_for(resource_type, feature)


def governs(resource_type: str) -> bool:
    """Whether the catalog decides which keys of this resource type exist."""
    return resource_type in (PROJECT_FEATURE, SETTINGS, PROJECT_CREATE)


def full_access_grants() -> list[GrantSpec]:
    """Every grant the Full Access role allows (effect is always allow).

    A key added or removed here reaches the built-in roles of every company at the next
    start of authz-service (``main._backfill_builtin_roles`` brings each to its spec). A key
    added here must also be placed in a tier of :mod:`authz_service.builtin_roles`. Rows a
    company's OWN roles hold for a removed key are not touched and need a migration (0010
    removed the view-only features' ``edit``).
    """
    grants: list[GrantSpec] = []
    for feature in PROJECT_FEATURES:
        for action in actions_for(PROJECT_FEATURE, feature):
            grants.append(GrantSpec(PROJECT_FEATURE, WILDCARD_SCOPE, feature, action))
    for feature in SETTINGS_FEATURES:
        for action in actions_for(SETTINGS, feature):
            grants.append(GrantSpec(SETTINGS, "", feature, action))
    for source in PROJECT_CREATE_SOURCES:
        for action in actions_for(PROJECT_CREATE, source):
            grants.append(GrantSpec(PROJECT_CREATE, "", source, action))
    return grants
