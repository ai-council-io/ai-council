"""The one contract for how a convention binds — and for the pairings that would bind nothing.

## What this does not do

* **It does not judge whether a condition MATCHES anything.** A well-formed pattern can bind zero
  entities, and that is not always a mistake: a `has_smell` rule waits for the smell, a rule may
  target code the next analysis brings in. The create answer's binding diagnostics say what
  bound; this module only refuses what can never bind.
* **It does not see stored state.** An update that names only `scope` is not judged, because the
  stored conditions are graph-service's and invisible here. Such an update can still leave an
  entity rule without conditions; `binds_nothing` reports it afterwards.
* **It governs WRITES through the gateway and the MCP tool, nothing else.** Bundle imports and the
  default-convention seed write through their own paths, and what the store already holds is
  read back through the gateway's tolerant view models — older rows may carry shapes refused here.

## Why one module

The format lived in three places and they disagreed. The gateway's input model was flat — every
field optional, `type` a free string — so a typo in `type`, an `fqn_match` without a `pattern`, a
pattern that does not compile and an operator that is neither AND nor OR were all accepted; then
`graph_service.domain.conventions._build_match_cypher` skipped the condition with a log line (an
unknown operator became OR), and the rule bound less than its author wrote. The MCP tool described
the format in a docstring Claude Code cut off at 2048 characters (`mcp_server.tool_contract`), and
its refusals named the offending key but never the right shape, so a customer's agent assembled the
format from three consecutive refusals (2026-09-23).

Now the gateway validates with these models and the MCP tool publishes them as its input schema:
one definition, and a refusal that carries the fix — for the short form, the rewrite of the input
the author actually sent.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ai_council_shared.pattern_matching import normalize_pattern_for_match

ConventionScope = Literal["entity", "project", "path"]
ConventionSeverity = Literal["must", "should", "note"]
ConventionCategory = Literal["architecture", "code", "naming", "security", "performance"]
ConventionAudience = Literal["authoring", "review", "both"]

#: Printed by every refusal that has to show the shape. A test validates it against the model, so
#: a refusal can never teach a shape the contract then refuses.
CANONICAL_BINDING_EXAMPLE = (
    '{"operator": "AND", "conditions": '
    '[{"type": "fqn_match", "pattern": "services/api-gateway/src/"}]}'
)


def _compiles(pattern: str, *, target: str) -> str:
    """The pattern, if the binding engine can use it — the same normalisation it binds with."""
    if not pattern.strip():
        msg = "pattern is blank — it would match nothing"
        raise ValueError(msg)
    if normalize_pattern_for_match(pattern, target=target) is None:
        try:
            re.compile(pattern)
        except re.error as exc:
            reason = str(exc)
        else:
            reason = "it cannot be turned into a match"
        msg = f"pattern {pattern!r} is not a usable regular expression: {reason}"
        raise ValueError(msg)
    return pattern


class _Condition(BaseModel):
    # A key this kind does not read is a typo or a guess at a format that does not exist.
    model_config = ConfigDict(extra="forbid")


class FqnMatch(_Condition):
    """An entity whose FQN contains `pattern`."""

    type: Literal["fqn_match"]
    pattern: str = Field(
        ...,
        description=(
            "Substring of the entity FQN (plain text, glob or regex). FQNs carry the repository "
            "segment: file/<repo>/ui/src/..., python_class/<repo>.services..."
        ),
    )

    @field_validator("pattern")
    @classmethod
    def _usable(cls, value: str) -> str:
        return _compiles(value, target="fqn")


class NameMatch(_Condition):
    """An entity whose bare name matches `pattern`; anchors mean what they say."""

    type: Literal["name_match"]
    pattern: str = Field(..., description="Regex over the entity name, e.g. ^create_app$.")

    @field_validator("pattern")
    @classmethod
    def _usable(cls, value: str) -> str:
        return _compiles(value, target="name")


class NodeTypeMatch(_Condition):
    """An entity carrying any of the graph labels."""

    type: Literal["node_type_match"]
    labels: list[str] = Field(..., min_length=1, description="Graph labels, e.g. Class, File.")


class HasProperty(_Condition):
    """An entity whose property `key` equals `value`."""

    type: Literal["has_property"]
    key: str = Field(..., min_length=1)
    value: str


class HasSmell(_Condition):
    """An entity a detected smell of these types points at."""

    type: Literal["has_smell"]
    smell_types: list[str] = Field(..., min_length=1)


class HasPattern(_Condition):
    """An entity implementing a detected pattern of these types."""

    type: Literal["has_pattern"]
    pattern_types: list[str] = Field(..., min_length=1)


class DependencyMatch(_Condition):
    """An entity depending on (outgoing) or depended on by (incoming) an FQN matching `pattern`."""

    type: Literal["dependency_match"]
    pattern: str = Field(..., description="Substring of the FQN on the other end of the edge.")
    direction: Literal["outgoing", "incoming"] = "outgoing"

    @field_validator("pattern")
    @classmethod
    def _usable(cls, value: str) -> str:
        return _compiles(value, target="fqn")


_CONDITION_MODELS = (
    FqnMatch, NameMatch, NodeTypeMatch, HasProperty, HasSmell, HasPattern, DependencyMatch,
)

BindingCondition = Annotated[
    FqnMatch | NameMatch | NodeTypeMatch | HasProperty | HasSmell | HasPattern | DependencyMatch,
    Field(discriminator="type"),
]

#: Every kind a condition may be — read off the models, so a kind cannot be added in one place.
CONDITION_TYPES: tuple[str, ...] = tuple(
    get_args(model.model_fields["type"].annotation)[0] for model in _CONDITION_MODELS
)

#: The field that carries a kind's value, used to rewrite a short-form condition into the
#: canonical one. `has_property` has two and no short form to rewrite.
_SHORT_FORM_FIELD = {
    "fqn_match": "pattern",
    "name_match": "pattern",
    "dependency_match": "pattern",
    "node_type_match": "labels",
    "has_smell": "smell_types",
    "has_pattern": "pattern_types",
}
_LIST_FIELDS = frozenset({"labels", "smell_types", "pattern_types"})


def _rewrite(kind: str, value: object) -> dict[str, Any] | None:
    field = _SHORT_FORM_FIELD.get(kind)
    if field is None:
        return None
    if field in _LIST_FIELDS and not isinstance(value, list):
        value = [value]
    return {"type": kind, field: value}


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


class BindingConditions(BaseModel):
    """What an `entity` convention binds to: an operator over a non-empty list of conditions."""

    model_config = ConfigDict(extra="forbid")

    operator: Literal["AND", "OR"] = Field(
        "AND", description="AND: an entity must match every condition; OR: any one of them.",
    )
    conditions: list[BindingCondition] = Field(
        ...,
        min_length=1,
        description="Each condition names its kind in `type`; the other keys depend on the kind.",
    )

    @model_validator(mode="before")
    @classmethod
    def _canonical_shape(cls, data: object) -> object:
        """Answer a mis-shaped body with the fix, and read what an older writer sends.

        Refusals built here carry the canonical rewrite of the input itself — the difference
        between one round trip and three. A `null` value counts as absent: every condition stored
        through the old flat model carries seven of them, and the UI's edit form sends the stored
        JSON back as it was.
        """
        if isinstance(data, cls):
            return data
        if not isinstance(data, dict):
            msg = (
                "binding_conditions must be an object with an operator and a list of "
                f"conditions, for example {CANONICAL_BINDING_EXAMPLE}"
            )
            raise ValueError(msg)  # noqa: TRY004 — pydantic reports ValueError as the refusal
        if "conditions" not in data:
            rewritten = [
                cond for kind, value in data.items()
                if (cond := _rewrite(str(kind), value)) is not None
            ]
            if rewritten:
                msg = (
                    "binding_conditions is written in the short form "
                    f"{_dumps(data)}, which is not accepted. The only accepted shape is an "
                    "operator and a list of conditions, each naming its kind in `type` — "
                    f"write: {_dumps({'operator': 'AND', 'conditions': rewritten})}"
                )
            else:
                msg = (
                    f"binding_conditions {_dumps(data)} carries no `conditions` list. The only "
                    f"accepted shape is, for example: {CANONICAL_BINDING_EXAMPLE}"
                )
            raise ValueError(msg)
        out = dict(data)
        if isinstance(out.get("operator"), str):
            out["operator"] = out["operator"].upper()
        conditions = out["conditions"]
        if isinstance(conditions, list):
            out["conditions"] = [_canonical_condition(item) for item in conditions]
        return out


def _canonical_condition(item: object) -> object:
    if not isinstance(item, dict):
        return item
    present = {key: value for key, value in item.items() if value is not None}
    if "type" in present:
        return present
    rewritten = [
        cond for kind, value in present.items()
        if (cond := _rewrite(str(kind), value)) is not None
    ]
    if rewritten:
        msg = (
            f"the condition {_dumps(item)} does not name its kind in `type` — "
            f"write: {', '.join(_dumps(cond) for cond in rewritten)}"
        )
    else:
        msg = (
            f"the condition {_dumps(item)} does not name its kind in `type` — one of "
            f"{', '.join(CONDITION_TYPES)}, for example "
            '{"type": "fqn_match", "pattern": "services/api-gateway/src/"}'
        )
    raise ValueError(msg)


_ENTITY_NEEDS_CONDITIONS = (
    "scope='entity' binds a rule only through binding_conditions, and none were given — "
    "stored like this, the rule would reach no one. Give conditions, for example "
    f"{CANONICAL_BINDING_EXAMPLE}; or choose scope='path' with path_globs for a rule about a "
    "PLACE (it reaches files that do not exist yet), or scope='project' for a rule every file "
    "must follow."
)

_CONDITIONS_NEED_ENTITY = (
    "binding_conditions apply to scope='entity' only — a project rule already reaches every "
    "file and a path rule is matched by its path_globs, so the conditions would never be "
    "evaluated. Drop them, or set scope='entity'."
)

_GLOBS_NEED_PATH = (
    "path_globs apply to scope='path' only — an entity rule binds by its conditions and a "
    "project rule already reaches every file, so the globs would never be consulted. Set "
    "scope='path', or drop the globs."
)

_PATH_NEEDS_GLOBS = (
    "scope='path' needs at least one entry in path_globs — a path rule is matched against the "
    "request path, and with no globs it reaches no file at all. Example: "
    '["scripts/hooks/**", "scripts/install-hooks.sh"].'
)


def binding_contract_refusal(
    scope: str | None,
    *,
    has_conditions: bool | None,
    globs: Sequence[str] | None,
) -> str | None:
    """Why this scope and binding would store a rule that reaches no one — or None when coherent.

    Each scope binds exactly one way: `entity` by its conditions, `path` by its globs, `project`
    by neither. `None` for a half means the request does not say (a partial update), and a rule
    that needs that half is not judged rather than judged on a guess.
    """
    if scope is None:
        return None
    named = [glob for glob in globs or () if glob.strip()]
    if has_conditions and scope != "entity":
        return _CONDITIONS_NEED_ENTITY
    if named and scope != "path":
        return _GLOBS_NEED_PATH
    if scope == "path" and globs is not None and not named:
        return _PATH_NEEDS_GLOBS
    if scope == "entity" and has_conditions is False:
        return _ENTITY_NEEDS_CONDITIONS
    return None


__all__ = [
    "CANONICAL_BINDING_EXAMPLE",
    "CONDITION_TYPES",
    "BindingCondition",
    "BindingConditions",
    "ConventionAudience",
    "ConventionCategory",
    "ConventionScope",
    "ConventionSeverity",
    "DependencyMatch",
    "FqnMatch",
    "HasPattern",
    "HasProperty",
    "HasSmell",
    "NameMatch",
    "NodeTypeMatch",
    "binding_contract_refusal",
]
