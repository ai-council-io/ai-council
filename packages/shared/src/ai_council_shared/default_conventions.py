"""Loader for the universal default conventions seeded into every project.

The YAML at ``ai_council_shared/resources/default_conventions.yml`` is the single
source of truth. graph-service reads this list to seed a project's Neo4j graph
both on project creation and on startup (idempotent backfill). Keeping the
parsed list in ``shared`` lets any service (and tests) reuse the exact same
definitions instead of re-declaring them.

The ``seeded_default`` marker property stamped onto every seeded convention
carries :data:`DEFAULT_CONVENTION_MARKER` so operators can distinguish
Council-provided defaults from hand-authored conventions, and so a future
version bump can re-sync only the un-edited defaults.

The YAML's ``retired:`` block declares rules the set has superseded — typically
weaker restatements of a rule the set now seeds as ``must``. Retirement disables
the old node rather than deleting it (see ``graph_service.domain.conventions``).
:func:`load_retired_conventions` enforces the invariant that every retired rule
names an *active* default as its successor, so seeding (which runs first) always
installs the replacement before the old rule is switched off.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any, get_args

import yaml

from ai_council_shared._resources import resource_path
from ai_council_shared.convention_binding import ConventionScope, binding_contract_refusal

_DEFAULT_YAML = resource_path("default_conventions.yml")

# Marker property value written onto every seeded convention node, and stamped as
# ``retired_by`` onto every node this set switches off. Bump the suffix in
# lockstep with the YAML ``version`` when the default set changes.
DEFAULT_CONVENTION_MARKER = "council-default@v24"

_VALID_SEVERITY = frozenset({"must", "should", "note"})
_VALID_CATEGORY = frozenset({"architecture", "code", "naming", "security", "performance"})
#: The scopes the product knows. Which of them a default can USE is the binding contract's call
#: (see :func:`_validate`), not this list's: it once held `{"entity", "project"}` and so accepted
#: an entity default — inert in every project, a default has no conditions — while refusing
#: `path`, the one scope `path_globs` exist for.
_KNOWN_SCOPE = frozenset(get_args(ConventionScope))


@dataclass(frozen=True)
class DefaultConvention:
    """A single universal convention definition (stack-neutral)."""

    name: str
    description: str
    severity: str
    category: str
    scope: str
    #: `scope: path` only — the paths this rule governs, matched against the
    #: request path (ADR-111). Defaulted so every existing entry parses unchanged.
    #:
    #: A default rule ships to EVERY project of every installation, so a glob here
    #: must hold wherever an agent works. `scripts/hooks/**` is THIS repository's
    #: layout; a customer's Claude Code hooks live under `~/.claude`, outside their
    #: repository entirely, so a default narrowed to that glob would become
    #: undeliverable for them rather than merely quieter. That is why the shipped
    #: set still uses none, and why moving a default onto path scope is the owner's
    #: call rather than a mechanical consequence of this field existing.
    path_globs: tuple[str, ...] = ()


@dataclass(frozen=True)
class RetiredConvention:
    """A rule this default set has superseded.

    ``superseded_by`` names the active default that took over its job. The
    successor must exist in the same set, so seeding always installs the
    replacement before retirement switches the old rule off.
    """

    name: str
    superseded_by: str


@lru_cache(maxsize=1)
def _load_raw() -> dict[str, Any]:
    """Parse the packaged YAML once; both blocks read from this."""
    raw = yaml.safe_load(_DEFAULT_YAML.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(
            f"default_conventions.yml must be a mapping (got {type(raw).__name__})",
        )
    return raw


def _validate(dc: DefaultConvention) -> None:
    if not dc.name.strip():
        raise ValueError("default convention name must be non-empty")
    if not dc.description.strip():
        raise ValueError(f"default convention {dc.name!r} has empty description")
    if dc.severity not in _VALID_SEVERITY:
        raise ValueError(
            f"default convention {dc.name!r} has invalid severity {dc.severity!r} "
            f"(allowed: {sorted(_VALID_SEVERITY)})",
        )
    if dc.category not in _VALID_CATEGORY:
        raise ValueError(
            f"default convention {dc.name!r} has invalid category {dc.category!r} "
            f"(allowed: {sorted(_VALID_CATEGORY)})",
        )
    if dc.scope not in _KNOWN_SCOPE:
        raise ValueError(
            f"default convention {dc.name!r} has invalid scope {dc.scope!r} "
            f"(allowed: {sorted(_KNOWN_SCOPE)})",
        )
    # Seeded into every project at once and WITHOUT conditions — the YAML has no field for them —
    # so the contract every write is judged by (ADR-148) is applied to the whole set here.
    refusal = binding_contract_refusal(
        dc.scope, has_conditions=False, globs=list(dc.path_globs),
    )
    if refusal:
        raise ValueError(f"default convention {dc.name!r}: {refusal}")


@lru_cache(maxsize=1)
def load_default_conventions() -> tuple[DefaultConvention, ...]:
    """Parse and validate the packaged default-convention set.

    Returns an immutable tuple so callers can safely share the cached result.
    Raises ``ValueError`` on a malformed entry so a bad edit fails loudly at
    load time (and in tests) rather than silently seeding garbage into prod.
    """
    entries = _load_raw().get("conventions", [])
    if not isinstance(entries, list) or not entries:
        raise ValueError(
            f"default_conventions.yml must define a non-empty 'conventions' list "
            f"(got {type(entries).__name__})",
        )
    result: list[DefaultConvention] = []
    seen_names: set[str] = set()
    for entry in entries:
        dc = DefaultConvention(
            name=str(entry["name"]).strip(),
            description=str(entry["description"]).strip(),
            severity=str(entry.get("severity", "should")),
            category=str(entry.get("category", "architecture")),
            scope=str(entry.get("scope", "project")),
            path_globs=tuple(str(g) for g in (entry.get("path_globs") or ())),
        )
        _validate(dc)
        # Names must be unique: the seed FQN is derived from the slugified name,
        # so two entries with the same name would collide onto one node.
        key = dc.name.lower()
        if key in seen_names:
            raise ValueError(f"duplicate default convention name: {dc.name!r}")
        seen_names.add(key)
        result.append(dc)
    return tuple(result)


def _parse_retired(
    entries: list[Any],
    active_names: set[str],
) -> tuple[RetiredConvention, ...]:
    """Validate and build the retired set against the active default names.

    Raises ``ValueError`` on a malformed entry so a bad edit fails at load time
    (and in tests) rather than silently disabling the wrong node in prod — or,
    worse, disabling a rule whose replacement was never seeded.
    """
    result: list[RetiredConvention] = []
    seen: set[str] = set()
    for entry in entries:
        rc = RetiredConvention(
            name=str(entry["name"]).strip(),
            superseded_by=str(entry["superseded_by"]).strip(),
        )
        if not rc.name:
            raise ValueError("retired convention name must be non-empty")
        if rc.name in active_names:
            raise ValueError(f"convention {rc.name!r} is both active and retired")
        if rc.superseded_by not in active_names:
            raise ValueError(
                f"retired convention {rc.name!r} names superseded_by "
                f"{rc.superseded_by!r}, which is not an active default",
            )
        # Names must be unique: the retire FQN is derived from the slugified
        # name, so two entries with the same name would target one node twice.
        key = rc.name.lower()
        if key in seen:
            raise ValueError(f"duplicate retired convention name: {rc.name!r}")
        seen.add(key)
        result.append(rc)
    return tuple(result)


@lru_cache(maxsize=1)
def _load_retired_cached() -> tuple[RetiredConvention, ...]:
    entries = _load_raw().get("retired", []) or []
    if not isinstance(entries, list):
        raise ValueError(
            f"default_conventions.yml 'retired' must be a list "
            f"(got {type(entries).__name__})",
        )
    active_names = {dc.name for dc in load_default_conventions()}
    return _parse_retired(entries, active_names)


def load_retired_conventions() -> tuple[RetiredConvention, ...]:
    """Parse and validate the rules this default set has superseded.

    Empty when the set retires nothing. Returns an immutable tuple so callers
    can safely share the cached result.
    """
    return _load_retired_cached()
