"""A response model may never be stricter than the store it reads from.

Incident 2026-07-28. ``BindingConditions`` was both the request and the
response model for a convention's binding conditions. A write-side guard added
on 2026-07-24 (``extra="forbid"`` + ``conditions`` ``min_length=1``, to stop the
short ``{"fqn_match": ...}`` form from being silently emptied) therefore became
a READ-side gate, retroactively — and a convention stored three days earlier
with ``{"operator": "AND", "conditions": []}`` stopped serialising. FastAPI's
``ResponseValidationError`` fails the whole payload, so one unreadable row cost
the project all 117 of its conventions with a bare ``Internal Server Error``.

The invariant this pins: **strictness belongs on the way in.** Whatever is
physically in the store must come back out. A constraint on a response model —
``extra="forbid"``, a length bound, a regex — is a promise about data that was
written in the past, possibly by an older version of the code, and the store is
under no obligation to keep it.

The gate walks every ``response_model`` declared by the gateway and the whole
model graph beneath it. Should a genuinely safe exception ever appear, add it
to ``ALLOWED`` with the reason — an entry there is a claim that the store
cannot hold a violating value, and it should be hard to write honestly.
"""

from __future__ import annotations

import typing

import pytest
from annotated_types import MaxLen, MinLen
from api_gateway.main import create_app
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field
from pydantic.fields import FieldInfo

#: ``{model name} -> reason``. Empty by design; see the module docstring.
ALLOWED: dict[str, str] = {}


def _models_in(annotation: object) -> list[type[BaseModel]]:
    """Every pydantic model reachable from a type annotation.

    Unwraps the containers a response actually uses — ``list[X]``, ``X | None``,
    ``dict[str, X]`` — rather than only accepting a bare model class.
    """
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    found: list[type[BaseModel]] = []
    for arg in typing.get_args(annotation):
        found.extend(_models_in(arg))
    return found


def _walk(model: type[BaseModel], seen: set[type[BaseModel]]) -> None:
    if model in seen:
        return
    seen.add(model)
    for field in model.model_fields.values():
        for nested in _models_in(field.annotation):
            _walk(nested, seen)


def _field_constraints(field: FieldInfo) -> list[str]:
    """Constraints that can reject a value the store already holds."""
    names: list[str] = []
    for meta in field.metadata:
        if isinstance(meta, MinLen):
            names.append(f"min_length={meta.min_length}")
        elif isinstance(meta, MaxLen):
            names.append(f"max_length={meta.max_length}")
        elif getattr(meta, "pattern", None) is not None:
            names.append(f"pattern={meta.pattern!r}")
    return names


def strictness_violations(model: type[BaseModel]) -> list[str]:
    """Human-readable reasons ``model`` could refuse to serialise stored data."""
    if model.__name__ in ALLOWED:
        return []
    found: list[str] = []
    if model.model_config.get("extra") == "forbid":
        found.append(f"{model.__name__}: extra='forbid'")
    for name, field in model.model_fields.items():
        found.extend(
            f"{model.__name__}.{name}: {constraint}"
            for constraint in _field_constraints(field)
        )
    return found


def _api_routes(routes: typing.Iterable[object]) -> typing.Iterator[APIRoute]:
    """Yield every ``APIRoute`` reachable from a route list, at any depth.

    ``app.routes`` is not a flat list of ``APIRoute``. Up to FastAPI 0.135 an
    ``include_router`` call copied the child's routes onto the parent, so it was;
    from 0.141 the parent instead holds one opaque ``_IncludedRouter`` per
    include, keeping the child ``APIRouter`` behind ``original_router``. A gate
    that assumed the flat shape silently found ZERO models after the upgrade —
    it only failed loudly because of the emptiness assertion below, which is the
    whole reason that assertion is there.

    So descend through whichever attribute a wrapper exposes rather than
    encoding either layout: this keeps working if FastAPI flattens again.
    """
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        nested = getattr(route, "original_router", None) or getattr(route, "routes", None)
        if nested is not None:
            yield from _api_routes(getattr(nested, "routes", nested))


def _response_model_graph() -> set[type[BaseModel]]:
    seen: set[type[BaseModel]] = set()
    for route in _api_routes(create_app().routes):
        if route.response_model is not None:
            for model in _models_in(route.response_model):
                _walk(model, seen)
    return seen


class TestGatewayResponseModels:
    def test_no_response_model_is_stricter_than_the_store(self) -> None:
        graph = _response_model_graph()
        assert graph, "no response models discovered — the gate would pass vacuously"
        violations = sorted(v for model in graph for v in strictness_violations(model))
        assert not violations, (
            "response models must accept whatever is stored; move the constraint "
            "to the request model or justify it in ALLOWED:\n  "
            + "\n  ".join(violations)
        )


class TestTheGateItself:
    """A gate that cannot fail protects nothing."""

    def test_forbidding_extra_keys_is_caught(self) -> None:
        class Strict(BaseModel):
            model_config = ConfigDict(extra="forbid")

        assert strictness_violations(Strict) == ["Strict: extra='forbid'"]

    @pytest.mark.parametrize(
        ("field", "expected"),
        [
            (Field(..., min_length=1), "min_length=1"),
            (Field(..., max_length=8), "max_length=8"),
            (Field(..., pattern="^a$"), "pattern='^a$'"),
        ],
    )
    def test_value_constraints_are_caught(self, field: object, expected: str) -> None:
        model = type(
            "Constrained", (BaseModel,), {"__annotations__": {"v": str}, "v": field},
        )
        assert strictness_violations(model) == [f"Constrained.v: {expected}"]

    def test_the_shape_that_broke_production_is_caught(self) -> None:
        """The exact pre-fix definition, rebuilt here so the gate is proven
        against the real defect and not only against a toy."""

        class Condition(BaseModel):
            model_config = ConfigDict(extra="forbid")

        class Conditions(BaseModel):
            model_config = ConfigDict(extra="forbid")
            operator: str = "AND"
            conditions: list[Condition] = Field(..., min_length=1)

        assert strictness_violations(Conditions) == [
            "Conditions: extra='forbid'",
            "Conditions.conditions: min_length=1",
        ]
