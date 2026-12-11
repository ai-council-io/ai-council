"""Replaying an imported entry's standing onto the node it lands on (AF-28).

An import carries two different things. The **body** — a convention's text, a
knowledge entry's content — arrives as explicit arguments and goes through the
normal property builders, which hash it and stamp the timestamps. The
**standing** — enabled or not, deleted by whom, retired by policy, provisional
until when, archived and why, where the claim came from — arrives as a map.

It is a map and not a growing list of keyword arguments on purpose. That axis
had four members and gained eight, and every addition needed the same nine
hand-edits along the export seam; nothing failed when one was skipped, which is
how an operator's deletion came to travel into another project as merely
"switched off". A map keyed by Neo4j property name, validated here against the
shared field registry, has one place to edit and refuses what it does not
recognise.

Refusing rather than ignoring matters: a typo'd key silently dropped would be
the same defect again, one level down.
"""

from __future__ import annotations

from collections.abc import Mapping

from ai_council_shared.export import NODE_FIELDS, state_properties

#: Neo4j property names each label may be handed by an import, derived from the
#: field registry — never a second list.
_ALLOWED: dict[str, frozenset[str]] = {
    label: frozenset(f.prop for f in state_properties(fields))
    for label, fields in NODE_FIELDS.items()
}


def carried_state_props(
    label: str, carried_state: Mapping[str, str] | None,
) -> dict[str, str]:
    """Validate an import's carried state and return what to write.

    Only non-empty values are returned. An empty value means "this state is not
    set", and writing it as an empty string would be a different fact: the
    provenance work-ref is the standing example — an empty one would make every
    session entry share one slot and collide in the seed check.

    Raises ``ValueError`` for a property the registry does not declare as carried
    state for this label.
    """
    allowed = _ALLOWED.get(label)
    if allowed is None:
        raise ValueError(f"no carried-state registry for label {label!r}")
    if not carried_state:
        return {}
    unknown = sorted(set(carried_state) - allowed)
    if unknown:
        raise ValueError(
            f"{label}: carried_state has undeclared properties {unknown}; "
            f"add them to the export field registry or stop sending them",
        )
    return {key: value for key, value in carried_state.items() if value}


def state_flag(carried_state: Mapping[str, str] | None, prop: str) -> bool:
    """Read one Neo4j-shaped boolean out of the carried state."""
    if not carried_state:
        return False
    return carried_state.get(prop, "") == "true"


def state_value(carried_state: Mapping[str, str] | None, prop: str) -> str:
    """Read one string out of the carried state, absent as ``""``."""
    if not carried_state:
        return ""
    return carried_state.get(prop, "") or ""


__all__ = ["carried_state_props", "state_flag", "state_value"]
