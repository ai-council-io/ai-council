"""Declared degradation must survive the gateway hop.

`degraded` (AM-1.6.b-1) is produced in rag-service and read by mcp-server, and the REST
edge in between projects the proto field by field into a `response_model`. Pydantic drops
what a schema does not declare, so a marker that exists on the wire simply stops existing
one hop before the reader — and nothing fails while it happens.

That hop has eaten a new field three times in this repo (`deleted_at`, `deleted`, and
`branches`, which crossed four services and died three separate times). `degraded` had no
test on it at all: the note in the schema said "declared here, not merely forwarded",
which is a comment, not a mechanism.

What makes losing THIS field worse than losing another is what the reader does next. The
whole point of the marker is to stop an agent reading an empty section as a fact. Dropped
here, the answer arrives looking complete — which is the original defect, restored at the
last hop, with the mechanism to prevent it fully built upstream.
"""
from __future__ import annotations

import ast
import inspect

import pytest
from api_gateway.schemas.enforcement import (
    BriefMeOnResponse,
    CheckConventionsResponse,
    DegradedSourceSchema,
    FindSimilarResponse,
)

_MARKER = {"kind": "knowledge", "target": "file/repo/pay.py", "detail": "connection refused"}

#: Every response that carries markers, so a fourth one added later is a one-line change
#: here rather than a test nobody remembers to write. `FindSimilarResponse` joined with
#: AF-74: `find_similar_implementations` is the call an agent makes BEFORE writing code,
#: so an outage arriving as "this project has nothing like that" is the marker's most
#: expensive possible loss.
_CARRIERS = (BriefMeOnResponse, CheckConventionsResponse, FindSimilarResponse)


def test_the_marker_schema_keeps_all_three_parts() -> None:
    """`kind` alone is not actionable — the reader needs what and why."""
    source = DegradedSourceSchema(**_MARKER)

    assert source.model_dump() == _MARKER


@pytest.mark.parametrize("model", _CARRIERS, ids=lambda m: m.__name__)
def test_a_marker_survives_validation(model: type) -> None:
    """The hop that drops fields: nested validation inside the response model."""
    validated = model.model_validate({"degraded": [_MARKER]})

    assert validated.model_dump()["degraded"] == [_MARKER], (
        f"{model.__name__} dropped the declaration, so the answer reaches the agent "
        "looking complete"
    )


@pytest.mark.parametrize("model", _CARRIERS, ids=lambda m: m.__name__)
def test_no_marker_is_an_empty_list_not_an_absence(model: type) -> None:
    """A healthy answer still carries the key, saying plainly that nothing failed."""
    assert model.model_validate({}).model_dump()["degraded"] == []


def test_the_route_maps_it_out_of_the_proto() -> None:
    """The other half: the schema can declare a field the route never fills in.

    Read from the route's own AST rather than restated, so a fourth response built there
    without `degraded=` fails this without anyone editing the list above.

    This used to compare two COUNTS — how many carrier constructors the source text held
    against how many times it said `degraded=`. That is a proxy and not the property
    (audit AF-172): a construction that dropped the field passed as long as some unrelated
    line elsewhere in the module said `degraded=`, and the two numbers only had to be in
    the right order, never attached to each other. Now every construction is found and
    each one is asked about its own keywords, so the failure names the line.
    """
    from api_gateway.routes import enforcement  # noqa: PLC0415

    tree = ast.parse(inspect.getsource(enforcement))
    wanted = {model.__name__ for model in _CARRIERS}
    built = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in wanted
    ]

    assert built, "the gate found no responses to check and would pass vacuously"
    silent = sorted(
        f"{node.func.id} at line {node.lineno}"  # type: ignore[union-attr]
        for node in built
        if not any(kw.arg == "degraded" for kw in node.keywords)
    )
    assert not silent, (
        "these responses are built without `degraded=`, so they answer as if they were "
        "complete:\n  " + "\n  ".join(silent)
    )
