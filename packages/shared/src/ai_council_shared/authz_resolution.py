"""Permission-resolution lattice (ADR-041 §3.4) — shared by authz-service and
the api-gateway permission cache (phase 2.2 / phase 2.3).

Pure functions over a plain ``Grant`` value type — no I/O, no ORM — so the same
deny-override logic runs both authz-side (CheckPermission) and gateway-side
(cached in-memory check) without drift.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

# A grant whose ``scope_id`` is this wildcard matches any concrete scope (e.g.
# "all projects in the company"), in addition to an exact scope match.
WILDCARD_SCOPE = "*"


@dataclass(frozen=True, slots=True)
class Grant:
    """A single tri-state permission, decoupled from any storage representation."""

    resource_type: str
    scope_id: str
    feature: str
    action: str
    effect: int  # 1 = allow, 0 = deny


def _matches(
    grant: Grant, resource_type: str, scope_id: str, feature: str, action: str,
) -> bool:
    return (
        grant.resource_type == resource_type
        and grant.feature == feature
        and grant.action == action
        and (grant.scope_id == scope_id or grant.scope_id == WILDCARD_SCOPE)
    )


def resolve_effect(effects: Iterable[int]) -> bool:
    """Combine tri-state grants with the deny-override lattice.

    ``effects`` are the ``effect`` values (1 = allow, 0 = deny) of every grant
    that matches the resource+action; "undefined" is simply the absence of a
    value. Rules (ADR-041): any deny → DENY; otherwise any allow → ALLOW;
    otherwise (all undefined) → DENY.
    """
    materialised = list(effects)
    if any(e == 0 for e in materialised):
        return False
    return any(e == 1 for e in materialised)


def is_allowed(
    grants: Iterable[Grant],
    resource_type: str,
    scope_id: str,
    feature: str,
    action: str,
) -> bool:
    """Whether ``grants`` (a user's permissions) allow the resource+action."""
    effects = [
        g.effect for g in grants if _matches(g, resource_type, scope_id, feature, action)
    ]
    return resolve_effect(effects)
