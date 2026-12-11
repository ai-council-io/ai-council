"""A convention read that cannot be answered refuses. It never answers "no rules".

The project ships a MUST saying an empty result is a fact and must never be filled in from
memory, and another saying a metric that cannot be computed says so rather than reporting
zero. Both convention routes ended with

    return result if isinstance(result, list) else []

which hands the caller "this project has no rules" for any answer that is not a list — the
exact substitution those rules forbid, in the route that delivers them.

The same swap on the brief path was serious enough to earn a banner and an entry (*Declared
degradation on the read path: a failed fetch is no longer served as an empty rulebook*). Here
it survived as a silent expression at the end of a function, because nothing about a
`return … else []` looks like a decision.

Reachable today? No: `graph_json_read` raises on transport and upstream faults, and the domain
function is typed to return a list. Session f2 found the branch and said plainly they had not
measured whether it fires. Fixed anyway — an unreachable working example of a forbidden
substitution is a template, and the next person to copy it will copy it somewhere it fires.
"""
from __future__ import annotations

import pytest
from api_gateway.routes.conventions import _rules_or_refuse
from fastapi import HTTPException


def test_a_list_passes_through() -> None:
    rules = [{"name": "r", "severity": "must"}]

    assert _rules_or_refuse(rules, "any/path") == rules


def test_an_empty_list_is_a_fact_and_is_served() -> None:
    """A project with no project-scope rules is ordinary, and must not raise.

    This is the line between the two cases the old code could not draw: "nothing applies" and
    "nothing could be read" were the same value.
    """
    assert _rules_or_refuse([], "any/path") == []


@pytest.mark.parametrize("answer", [None, {}, {"error": "boom"}, "", 0, "[]"])
def test_anything_that_is_not_a_list_refuses(answer: object) -> None:
    """Including the shapes that look most like emptiness — `None`, `{}`, `""`, `0`.

    Those are the ones a silent fallback swallows most convincingly.
    """
    with pytest.raises(HTTPException) as raised:
        _rules_or_refuse(answer, "any/path")

    assert raised.value.status_code == 503


def test_the_refusal_says_which_of_the_two_things_happened() -> None:
    """The hook prints this detail to the agent, and "empty" versus "unreadable" is the
    whole difference. A 503 with a generic body would move the silence one layer out."""
    with pytest.raises(HTTPException) as raised:
        _rules_or_refuse(None, "any/path")

    assert "not an empty rulebook" in str(raised.value.detail)


def test_no_route_returns_an_empty_list_when_the_shape_is_wrong() -> None:
    """Derived from the file by AST, so a third route added tomorrow is caught too.

    Not a text search: the first version of this check WAS one, and it failed on the
    docstring above, which quotes the very expression it forbids. A gate that reads prose
    cannot tell an example from an instance — the same distinction that made f2's matcher
    "recognise" 116 % by counting citations as deliveries.
    """
    import ast
    import inspect

    from api_gateway.routes import conventions

    offenders: list[str] = []
    for node in ast.walk(ast.parse(inspect.getsource(conventions))):
        # `<something> if isinstance(x, list) else []`
        if not isinstance(node, ast.IfExp):
            continue
        test, orelse = node.test, node.orelse
        if not (isinstance(test, ast.Call)
                and getattr(test.func, "id", "") == "isinstance"):
            continue
        if isinstance(orelse, ast.List) and not orelse.elts:
            offenders.append(f"line {node.lineno}")

    assert not offenders, (
        f"a convention route serves an empty rulebook when the shape is wrong: {offenders}"
    )
