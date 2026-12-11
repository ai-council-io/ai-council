"""An activity's declared return type must admit the payload it really returns.

Temporal checks that annotation on the WORKFLOW side, while decoding the
activity's result into the workflow's coroutine. A hint narrower than the
payload therefore does not fail where anyone can see it:
``_workflow_instance._convert_payloads`` raises before the coroutine resumes, so
the ``try/except Exception`` the workflow wraps the call in cannot catch it, the
workflow TASK fails, and Temporal retries a failing task forever.

That is how ``version_project_edges`` — annotated ``dict[str, int]`` while
graph-service answers with ``at``, ``scope``, ``kinds``, ``full_scope`` and
``branch`` alongside the counts — stranded every analysis at the last layer with
its graph already stored: 61%, "L10", running, for days. The step is explicitly
non-critical and still took the run down with it.

So the payload here is built by the real producer rather than typed out: a key
added to ``reconcile_edges`` tomorrow is covered by construction, which is the
only version of this test that keeps working.
"""
from __future__ import annotations

import ast
import inspect
import pathlib
from typing import Any, get_type_hints

import pytest
from graph_service.domain import edge_versioning
from orchestrator_service.activities.version_edges import version_project_edges
from temporalio.converter import DataConverter

from tests.unit.test_orchestrator.build_population import activity_modules

PID = "a5000000-0000-4000-8000-000000000005"


class _EmptyGraph:
    """A graph with no edges: enough to reach the payload, which is the subject."""

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401, ARG002
        return []


async def _real_reconcile_payload() -> dict[str, Any]:
    """What graph-service puts on the wire, composed the way the servicer does."""
    result = await edge_versioning.reconcile_edges(
        _EmptyGraph(), PID,
        kinds=["DEPENDS_ON"],
        at="2026-08-18T13:05:13Z",
        full_scope=True,
    )
    # servicer.reconcile_edge_versions adds the line it reconciled.
    return {**result, "branch": ""}


@pytest.mark.asyncio
async def test_the_reconcile_payload_decodes_against_the_declared_return_type() -> None:
    payload = await _real_reconcile_payload()
    hint = get_type_hints(version_project_edges)["return"]
    converter = DataConverter.default.payload_converter

    decoded = converter.from_payloads(converter.to_payloads([payload]), [hint])

    assert decoded[0] == payload


@pytest.mark.asyncio
async def test_the_payload_carries_more_than_counts() -> None:
    """Guards the test above from passing because the payload went int-only.

    If the extra fields are ever dropped, the decode assertion stops proving
    anything and this says so instead of going quietly green.
    """
    payload = await _real_reconcile_payload()

    non_ints = {k: v for k, v in payload.items() if not isinstance(v, int)}
    assert non_ints, f"expected non-int fields in {sorted(payload)}"


# ----------------------------------------------------------------------------
# The same defect, as a rule over the whole package rather than one activity.
#
# The test above proves ONE payload decodes. It cannot see the next activity
# that forwards a service's JSON under a narrower hint, and the author who
# writes that hint is the same author who would have to remember to add it to a
# list here — the failure mode `Correctness must not depend on a
# hand-maintained registry` exists for. So the roster is read off the package
# and the subjects are found by SHAPE: an activity that returns the object it
# got from ``json.loads(<resp>.json_payload)`` is returning a producer's
# payload, and its annotation must therefore admit whatever that producer
# sends.
#
# Narrow hints elsewhere are fine and deliberately not flagged:
# ``resolve_authors_to_emails`` BUILDS its dict (with str values), so its type
# is its own promise to keep rather than a bet on another service's payload.
# ----------------------------------------------------------------------------

_REQUIRED_ANNOTATION = "dict[str, Any]"


def _is_activity(node: ast.AST) -> bool:
    """Whether ``node`` is decorated with ``@activity.defn`` (bare or called)."""
    if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
        return False
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute) and target.attr == "defn":
            return True
    return False


def _names_bound_to_a_service_payload(fn: ast.AST) -> set[str]:
    """Locals assigned from ``json.loads(<something>.json_payload)``."""
    bound: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Assign) or not isinstance(node.value, ast.Call):
            continue
        call = node.value
        if not (
            isinstance(call.func, ast.Attribute)
            and call.func.attr == "loads"
            and "json_payload" in ast.unparse(call)
        ):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                bound.add(target.id)
    return bound


def _payload_forwarding_activities() -> list[tuple[str, str, str]]:
    """``(module, function, annotation)`` for every activity that returns a payload."""
    found: list[tuple[str, str, str]] = []
    for module in activity_modules():
        source = inspect.getsourcefile(module)
        if source is None:  # pragma: no cover — namespace package, not our shape
            continue
        for node in ast.walk(ast.parse(pathlib.Path(source).read_text())):
            # The isinstance is what lets the reads below see a function node;
            # ``_is_activity`` checks the same thing but cannot narrow across the
            # call boundary.
            if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
                continue
            if not _is_activity(node):
                continue
            payload_names = _names_bound_to_a_service_payload(node)
            if not payload_names:
                continue
            returns_payload = any(
                isinstance(inner, ast.Return)
                and isinstance(inner.value, ast.Name)
                and inner.value.id in payload_names
                for inner in ast.walk(node)
            )
            if returns_payload:
                annotation = (
                    ast.unparse(node.returns) if node.returns is not None else "MISSING"
                )
                found.append((module.__name__, node.name, annotation))
    return sorted(found)


def test_the_payload_forwarding_roster_is_not_empty() -> None:
    """A parametrised gate over an empty roster is a green test that checks nothing."""
    assert _payload_forwarding_activities(), (
        "no activity was recognised as returning a service payload — the shape "
        "this gate matches on has drifted, and it is now checking nothing"
    )


@pytest.mark.parametrize(
    ("module_name", "function_name", "annotation"),
    _payload_forwarding_activities(),
    ids=[f"{mod}.{fn}" for mod, fn, _ in _payload_forwarding_activities()],
)
def test_an_activity_that_forwards_a_payload_annotates_it_as_any(
    module_name: str, function_name: str, annotation: str,
) -> None:
    assert annotation == _REQUIRED_ANNOTATION, (
        f"{module_name}.{function_name} returns a service's JSON "
        f"payload but is annotated {annotation!r}. Temporal checks that "
        "annotation while DECODING the result inside the workflow, so a hint "
        "narrower than the payload fails where no `try/except` can reach it: "
        "the workflow task fails to activate and Temporal retries it forever. "
        f"Annotate it {_REQUIRED_ANNOTATION!r} and let the producer decide "
        "what it sends."
    )
