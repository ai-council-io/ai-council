"""Pydantic schemas for convention endpoints."""

from __future__ import annotations

from typing import Self

from ai_council_shared.convention_binding import (
    BindingConditions,
    ConventionAudience,
    ConventionCategory,
    ConventionScope,
    ConventionSeverity,
    binding_contract_refusal,
)
from pydantic import BaseModel, ConfigDict, Field, model_validator

from api_gateway.schemas.stored import StoredView

#: Condition fields holding a single scalar, and those holding a list of them.
#: Named explicitly rather than derived from the annotations: the coercion below
#: is a deliberate statement about which fields may be reshaped, not a rule that
#: silently widens when someone adds a field of a different kind.
_CONDITION_TEXT_FIELDS = ("type", "pattern", "key", "value", "direction")
_CONDITION_LIST_FIELDS = ("labels", "smell_types", "pattern_types")


def _as_text(value: object) -> str:
    """A stored scalar rendered as the string this field is typed as.

    Coerce, never drop: a condition written with ``{"type": 7}`` is odd, but
    ``"7"`` still tells the reader what is stored. Dropping it would hide the
    very defect they need to see — this whole incident began with input that
    was silently reshaped.
    """
    return value if isinstance(value, str) else str(value)


class BindingConditionView(BaseModel):
    """A single binding condition, as it is read back out of the store.

    Total by construction — see :class:`BindingConditionsView`.
    """

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="before")
    @classmethod
    def _representable(cls, data: object) -> object:
        if not isinstance(data, dict):
            # A condition that is not an object at all (a bare string in the
            # list) has no fields to show; ``extra="allow"`` cannot help, and
            # failing here would fail the whole response.
            return {"type": _as_text(data)} if data is not None else {}
        out = {k: v for k, v in data.items() if v is not None}
        for field in _CONDITION_TEXT_FIELDS:
            if field in out:
                out[field] = _as_text(out[field])
        for field in _CONDITION_LIST_FIELDS:
            if field not in out:
                continue
            raw = out[field]
            items = raw if isinstance(raw, list) else [raw]
            out[field] = [_as_text(item) for item in items if item is not None]
        return out

    type: str = ""
    pattern: str | None = None
    labels: list[str] | None = None
    key: str | None = None
    value: str | None = None
    smell_types: list[str] | None = None
    pattern_types: list[str] | None = None
    direction: str | None = None


class BindingConditionsView(BaseModel):
    """Binding conditions as stored — the read side of the shared
    :class:`~ai_council_shared.convention_binding.BindingConditions`.

    A response model must be able to represent everything the store can
    physically hold; strictness belongs on the way in, never on the way out.
    Reusing the write model here made the 2026-07-24 guard retroactive: a
    convention written before it (``{"operator": "AND", "conditions": []}``)
    stopped serialising, and FastAPI's ``ResponseValidationError`` failed the
    WHOLE list — one unreadable row cost a project all 117 of its conventions
    (observed live 2026-07-28). Hence ``extra="allow"`` and no ``min_length``:
    whatever is in Neo4j comes back verbatim, and a rule that binds nothing is
    reported as such via ``ConventionResponse.binds_nothing`` instead of
    taking the endpoint down.

    "Whatever is in Neo4j" has to mean it literally, and dropping ``min_length``
    was only the first half. These fields are still typed, so a stored
    ``{"conditions": "oops"}`` or ``{"operator": 5}`` — shapes older write paths
    and cross-project imports could produce — would fail exactly as loudly. The
    validator below makes the subtree total: values are coerced into the
    declared shape, never dropped, so nothing the store holds can cost a
    project its list.
    """

    model_config = ConfigDict(extra="allow")

    @model_validator(mode="before")
    @classmethod
    def _representable(cls, data: object) -> object:
        if not isinstance(data, dict):
            return {}
        # NULL means "not supplied", so the field default applies — same rule as
        # StoredView, restated here because this model needs ``extra="allow"``.
        out = {k: v for k, v in data.items() if v is not None}
        if "operator" in out:
            out["operator"] = _as_text(out["operator"])
        if "conditions" in out:
            raw = out["conditions"]
            items = raw if isinstance(raw, list) else [raw]
            out["conditions"] = [item for item in items if item is not None]
        return out

    operator: str = "AND"
    conditions: list[BindingConditionView] = Field(default_factory=list)


def _refuse_what_reaches_no_one(
    scope: str | None,
    conditions: BindingConditions | None,
    globs: list[str] | None,
    *,
    partial: bool,
) -> None:
    """One rule for every scope — `ai_council_shared.convention_binding` holds it for this route
    and for the MCP tool alike.

    On a partial update a field that was not sent is not judged: the stored half is graph-service's
    and invisible here, and refusing on a guess would block a legitimate edit.
    """
    has_conditions: bool | None = conditions is not None
    if partial and conditions is None:
        has_conditions = None
    refusal = binding_contract_refusal(scope, has_conditions=has_conditions, globs=globs)
    if refusal:
        raise ValueError(refusal)


class ConventionCreate(BaseModel):
    """Request body for creating a convention."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(..., min_length=1)
    severity: ConventionSeverity = "should"
    category: ConventionCategory = "architecture"
    scope: ConventionScope = "entity"
    # Who the rule is written for. Constrained HERE, on the way in, and never on
    # the way out: a response model that refuses a stored value takes the whole
    # list with it (see :class:`ConventionResponse`).
    audience: ConventionAudience = "authoring"
    #: The write contract shared with the MCP tool — strict here, and deliberately never on the
    #: way out (see :class:`BindingConditionsView`).
    binding_conditions: BindingConditions | None = None
    #: `scope="path"` only: the paths this rule governs. Matched against the
    #: REQUEST path, so a rule here reaches a file that does not exist yet —
    #: which entity binding cannot do, and which is 9.6% of changed files.
    path_globs: list[str] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def _binding_matches_scope(self) -> Self:
        _refuse_what_reaches_no_one(
            self.scope, self.binding_conditions, self.path_globs, partial=False,
        )
        return self


class ConventionUpdate(BaseModel):
    """Request body for updating a convention."""

    name: str | None = None
    description: str | None = None
    severity: ConventionSeverity | None = None
    category: ConventionCategory | None = None
    scope: ConventionScope | None = None
    # None = leave whatever is stored; this is a partial update.
    audience: ConventionAudience | None = None
    binding_conditions: BindingConditions | None = None
    #: None = leave the stored globs alone. An empty LIST is a real instruction
    #: ("this rule governs nothing"), which is why the two are distinguishable
    #: here and collapsed to a JSON string only on the wire.
    path_globs: list[str] | None = Field(None, max_length=50)
    enabled: bool | None = None
    #: The `content_hash` the editor read. When it no longer matches the stored body the edit is
    #: refused with 409 and nothing is written (ADR-148) — the compare-and-set `update_knowledge`
    #: has. Empty = the caller did not read one; accepted unverified, as every caller before it.
    expected_content_hash: str = Field("", max_length=128)

    @model_validator(mode="after")
    def _binding_matches_scope(self) -> Self:
        # Only what THIS request carries: a partial update that touches just the
        # scope cannot see the stored conditions or globs. graph-service, which holds
        # them, judges the merged state with the same rule (ADR-148).
        _refuse_what_reaches_no_one(
            self.scope, self.binding_conditions, self.path_globs, partial=True,
        )
        return self


class BoundEntityItem(StoredView):
    """An entity bound to a convention."""

    fqn: str = ""
    name: str = ""
    node_type: str = ""


class AuthorInfo(StoredView):
    """Author information resolved from user UUID."""

    id: str = ""
    email: str = ""
    name: str = ""


class ConventionResponse(StoredView):
    """Single convention response.

    A :class:`StoredView`: every field defaults, NULL means absent. Same
    invariant as :class:`BindingConditionsView`, one level up — the model must
    represent whatever Neo4j holds, because a row it cannot represent takes the
    whole list with it. graph-service also substitutes defaults for NULL
    columns; this is the belt to those braces, on the side that actually
    decides whether the response survives.
    """

    fqn: str = ""
    name: str = ""
    description: str = ""
    severity: str = "should"
    category: str = "architecture"
    binding_conditions: BindingConditionsView | None = None
    #: Declared HERE as well as on the create model, because this hop drops what
    #: it does not name — five fields on this gateway already. A path rule whose
    #: globs did not survive the response reads, in the editor, as a rule the
    #: operator never wrote.
    path_globs: list[str] = Field(default_factory=list)
    scope: str = "entity"
    # Who the rule is written for: `authoring` | `review` | `both`. Declared here
    # or it does not exist — this response_model drops undeclared keys, so the
    # admin listing would show every rule as authoring while the server withheld
    # the review ones, and nothing anywhere would say so. No `pattern`, on
    # purpose: this is a StoredView, and a read path that refuses a stored value
    # answers 500 for the whole list instead of showing one odd row.
    audience: str = "authoring"
    enabled: bool = True
    authors: list[AuthorInfo] = Field(default_factory=list)
    bound_count: int = 0
    bound_entities: list[BoundEntityItem] | None = None
    # An entity-scope rule with no conditions can never bind — it is delivered
    # to nobody and rebinding will not change that. graph-service computes it;
    # the UI surfaces it so a rule that looks alive and is not gets fixed or
    # deleted, instead of quietly counting as coverage.
    binds_nothing: bool = False
    # Why the STORED rule binds by what its scope ignores — the sentence a write with this binding
    # is refused with today (ADR-148). "" = coherent. Rules written before the contract keep their
    # shape until someone edits the binding, and this is what tells that someone.
    contract_issue: str = ""
    # What an edit sends back as `expected_content_hash` to be refused when the body moved since.
    content_hash: str = ""
    is_draft: bool | None = None
    draft_owner_id: str | None = None
    # Set when a default-convention set superseded this rule: which set version
    # switched it off, and the FQN of the rule that took over its job.
    retired_by: str | None = None
    superseded_by_fqn: str | None = None
    # Set when an OPERATOR deleted this rule. Deleting is reversible — the node,
    # its authorship and its bindings survive and `enabled` can be switched back
    # (AM-1.6.a-followup) — so a reader must be able to tell this apart from the
    # other two ways a rule can be inactive: superseded by policy (`retired_by`,
    # above) and simply switched off (neither field set). They call for different
    # actions: a policy retirement re-enabled by hand is switched off again on the
    # next deploy, an operator deletion is not.
    #
    # Declared here or it does not exist: this response_model drops undeclared
    # fields, so graph-service stamping the node is not enough — the field would
    # die one hop short of the UI and the MCP tool, which is exactly what happened
    # the first time (status read "disabled" for a deleted rule).
    deleted_at: str | None = None
    deleted_by: str | None = None
    # This rule occupies the slot of one of Council's default conventions, and
    # its text no longer matches the default — so future default-set updates
    # will pass it by (the seed never overwrites human work). Without surfacing
    # this, an admin sees an old wording with no explanation for why the update
    # never arrived.
    is_default_slot: bool | None = None
    overrides_default: bool | None = None


class ConventionListResponse(BaseModel):
    """List of conventions response.

    `total`, `by_severity` and `total_bindings` describe the rulebook — what is
    in force — so operator-deleted rules are excluded from all three. Those rules
    are still present in `conventions`, which is what makes them findable and
    restorable, and `deleted` says how many of them there are.
    """

    conventions: list[ConventionResponse]
    total: int = 0
    by_severity: dict[str, int] = Field(default_factory=dict)
    total_bindings: int = 0
    # Declared, not inherited from the payload: this model is used as a
    # `response_model`, and pydantic silently drops undeclared fields. That is
    # exactly how `deleted_at` died one hop short of the reader earlier in this
    # same block.
    deleted: int = 0


class RebindResponse(BaseModel):
    """Response from rebind operation."""

    conventions_processed: int
    total_bindings: int
