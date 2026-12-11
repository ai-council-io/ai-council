"""A measurement answers with material OR with a reason, and never with both.

`review_service.change_measurer._outcome_of` classifies a measurement the
workflow ANSWERED by reading one field: a non-empty `reason` is the doer saying
no, so the attempt is REFUSED. That is only sound while the producer cannot
return material and a reason together — a partial measurement classified as
REFUSED would throw away files that were genuinely read.

The contract's own docstring (`ai_council_shared.workflows.review_change`)
defines two combinations and is silent about the third:

    files empty,     reason empty   -> the two ends do not differ: a real run
    files empty,     reason set     -> nothing was read
    files NON-empty, reason set     -> not defined anywhere

Raised by the peer session `ai-council-f1`, reading the classifier against the
contract it trusts. The answer is that the third combination is unreachable —
measured below rather than asserted in prose, because the classifier lives in a
DIFFERENT SERVICE from the producers and says of itself "no second opinion about
it here". An invariant one service relies on and another service maintains by
discipline is the shape this project already refuses.

## What this gate is, and what it is not

It reads the construction sites through the AST, so a site added tomorrow is
judged without anyone remembering this file. It does not execute them: a site
that builds the object from variables whose values it cannot see is counted as
compliant, and that limit is why the floor below matters more than the pass.

**The population is every production root, not "the orchestrator".** The first
version swept `services/orchestrator/src` because that is where the workflow
lives — and `ai-council-f1` measured that review-service ITSELF constructs three
measurements, two of them within a few lines of `_outcome_of`, at exactly the
seam where a refusal is rebuilt into a measurement. A mutation there passed the
narrow sweep and fails this one. The subject is "any measurement the classifier
will read", so the population is every place that can build one.

**It proves something about the TREE, not about the OBJECT, and that gap cannot
be closed here.** Temporal decodes this dataclass BY FIELD NAME, so an instance
can exist that no site in this repository constructed — a payload from a worker
of another version, or a hand-crafted one. Every AST sweep is blind to that by
construction. What limits the damage is the classifier erring in the safe
direction on such an instance: REFUSED wastes a read, it does not invent one.
Named by `ai-council-f1`.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]

#: The producers, and the keyword that carries their material.
_MEASUREMENTS = {
    "ReviewChangeMeasurement": "files",
    "ReviewHunksMeasurement": "hunks",
}


def _production_roots() -> list[Path]:
    """Every place production code lives, derived rather than named.

    `proto-gen` is excluded because it is regenerated from `.proto` and holds no
    hand-written construction; everything else under `services/*/src` and
    `packages/*/src` can build one of these and therefore has to be judged.
    """
    roots = [
        src
        for parent in (_ROOT / "services", _ROOT / "packages")
        for src in parent.glob("*/src")
        if src.parent.name != "proto-gen"
    ]
    assert len(roots) >= 8, f"the production roots could not be found: {roots}"
    return roots


def _sites() -> list[tuple[Path, int, str, set[str]]]:
    """Every construction of a measurement in production code, with its keywords."""
    found: list[tuple[Path, int, str, set[str]]] = []
    for root in _production_roots():
        for path in root.rglob("*.py"):
            body = path.read_text(encoding="utf-8")
            # A cheap pre-filter: parsing every production file costs seconds,
            # and a file that never names the type cannot construct one.
            if not any(name in body for name in _MEASUREMENTS):
                continue
            tree = ast.parse(body, filename=str(path))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                name = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if name not in _MEASUREMENTS:
                    continue
                keywords = {kw.arg for kw in node.keywords if kw.arg is not None}
                found.append((path, node.lineno, name, keywords))
    return found


def test_the_sweep_reaches_the_producers_at_all() -> None:
    """The floor. A sweep that finds nothing passes every assertion below.

    Fourteen sites when this was written, across six modules in two services.
    The floor is what it takes to be sure the walk ran, not a count anybody
    maintains — and it is deliberately well below fourteen, because a floor that
    tracks the true count turns every legitimate addition into a red build.
    """
    sites = _sites()
    assert len(sites) >= 10, (
        f"this gate walks production code for measurement constructions and "
        f"found {len(sites)} — if the producers moved, everything below is "
        f"green over code nobody read"
    )
    assert {name for _, _, name, _ in sites} == set(_MEASUREMENTS), (
        "both measurement types must be reached; one missing means the other's "
        "result says nothing about it"
    )


def test_no_producer_sets_material_and_a_reason_together() -> None:
    """The invariant the classifier in review-service depends on.

    A site that set both would be a partial measurement, and `_outcome_of`
    reading only `reason` would call it REFUSED — discarding files that were
    read, with the run reported as unmeasurable.
    """
    both = [
        (str(path.relative_to(_ROOT)), line, name)
        for path, line, name, keywords in _sites()
        if "reason" in keywords and _MEASUREMENTS[name] in keywords
    ]
    assert not both, (
        f"these sites answer with material AND a reason, which nothing "
        f"downstream can read: {both}. `_outcome_of` in review-service "
        f"classifies on `reason` alone, so the material would be thrown away."
    )


def test_a_refusal_is_seen_and_an_answer_is_seen() -> None:
    """The positive control, in both directions.

    Without it the assertion above is satisfied by a tree where no site sets a
    reason at all, or none sets material — either of which would mean the sweep
    is looking at the wrong constructor rather than at a clean invariant.
    """
    sites = _sites()
    with_reason = [s for s in sites if "reason" in s[3]]
    with_material = [s for s in sites if _MEASUREMENTS[s[2]] in s[3]]

    assert with_reason, "no producer refuses — the sweep is reading the wrong thing"
    assert with_material, "no producer answers — the sweep is reading the wrong thing"
