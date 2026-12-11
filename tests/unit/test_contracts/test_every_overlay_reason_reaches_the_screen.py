"""Every staleness reason the producer can emit has wording on the screen.

`_staleness_reason` (graph-service) answers WHY a branch overlay is out of date,
and the branches screen turns that answer into a badge through `OVERLAY_LAG` — a
record keyed on the producer's reason strings. The two live in different
languages, in different services, and nothing connects them.

There are TWO such surfaces, not one, and that is the sharpest part of this: the
same reasons are worded again in graph-service's own `_OVERLAY_LAG`, for the prose
a reader gets back from a question about a branch. That copy was complete and the
screen's was not — two implementations of one idea, and the incomplete one was the
one the screen read. Both are checked here, against the same producer.

So `OVERLAY_LAG` is a hand-maintained registry whose completeness is required for
correctness, which is the shape `Correctness must not depend on a hand-maintained
registry` forbids. This gate is that convention's option 2: the list stays, and
forgetting it becomes impossible.

## What forgetting costs — ARMED, not yet firing (measured 2026-09-02)

`recipe_changed` was added as a THIRD staleness axis (OVERLAY_RECIPE) and never
reached the screen. `OVERLAY_LAG['recipe_changed']` is `undefined`, the component
reads `if (!lag) return null`, and the row renders with NO badge — identical to a
branch whose overlay is current.

The stored data is already in the state that triggers it:

    branches                       4943      <- control: the query sees a population
    with an overlay watermark       232
    ...of those, carrying NO recipe 232      <- absent recipe != OVERLAY_RECIPE
    ...carrying a recipe              0

**But the LIVE screen is currently correct, and saying otherwise was an error of
exactly the kind this gate is about.** Asked for one project, the running server
answered `never_computed` 48 / `base_moved` 6 / current 16 of 70, and the screen
matched it badge for badge. No `recipe_changed` at all — because the serving
graph-service process started before this code was written, so it runs an older
`_staleness_reason`.

That is measured from the CONSEQUENCE, not from a version string: the same
branches store no recipe, and under the code in this tree an absent recipe cannot
answer `base_moved`. (A `docker exec python -c "import ..."` says nothing here —
exec starts a NEW process reading current disk, not the one serving requests.)

So the defect is armed and fires on the next graph-service restart, when all 232
flip to `recipe_changed` at once. The first draft of this docstring claimed they
already had — data and code measured, the ANSWER inferred.

## Why this gate does not make the screen safe on its own

It fires at build time, so it cannot see a graph-service deployed AHEAD of the
ui image — a real state, since they are separate images released together but
restarted apart. That case is held by the component's own fallback badge, which
renders an unrecognised reason as unrecognised rather than as silence. Two
layers, because each is blind to what the other catches.

## What it cannot see at all

Whether the WORDING is right. A reason mapped to a label that says the opposite
passes here; that half is held by the per-reason tests in
`BranchesPage.test.tsx`.
"""

from __future__ import annotations

import ast
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
GRAPH_DOMAIN = ROOT / "services" / "graph-service" / "src" / "graph_service" / "domain"
PRODUCER = GRAPH_DOMAIN / "branches.py"
ANSWER = GRAPH_DOMAIN / "edge_versioning.py"
SCREEN = ROOT / "ui" / "src" / "features" / "branches" / "components" / "BranchesPage.tsx"

#: The function whose returns ARE the vocabulary.
_PRODUCER_FN = "_staleness_reason"

#: graph-service's own reason→prose record, the second surface that words them.
_ANSWER_RECORD = "_OVERLAY_LAG"

#: `""` is returned for a CURRENT overlay — the absence of a lag, not a lag whose
#: wording anybody owes. Excluding it here is the one judgement this gate makes.
_MEANS_CURRENT = ""


def _module_string_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level names bound to a string literal."""
    found: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if not (isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                found[target.id] = node.value.value
    return found


def _reasons_the_producer_can_emit() -> set[str]:
    """Every non-empty string `_staleness_reason` can return.

    Read from its RETURNS rather than from the `OVERLAY_*` constants: a reason
    returned as a bare literal, or a constant declared and never returned, would
    both make a constant-based list disagree with what the wire actually carries.
    """
    tree = ast.parse(PRODUCER.read_text(encoding="utf-8"))
    constants = _module_string_constants(tree)

    fn = next(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
            and node.name == _PRODUCER_FN
        ),
        None,
    )
    assert fn is not None, (
        f"{_PRODUCER_FN} is gone from {PRODUCER.name}. It was the producer of every "
        "staleness reason; if it was renamed, point this gate at the new name — a "
        "gate that cannot find its subject certifies everything."
    )

    reasons: set[str] = set()
    for node in ast.walk(fn):
        if not isinstance(node, ast.Return) or node.value is None:
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            reasons.add(value.value)
        elif isinstance(value, ast.Name) and value.id in constants:
            reasons.add(constants[value.id])
    return reasons - {_MEANS_CURRENT}


def _reasons_the_screen_knows() -> set[str]:
    """The keys of `OVERLAY_LAG`, read from the branches screen's own source."""
    source = SCREEN.read_text(encoding="utf-8")
    start = source.index("const OVERLAY_LAG")
    # The record ends at the first `}` in column 0 after it — the file's own
    # formatting, and the same shape every other top-level const here uses.
    end = source.index("\n}\n", start)
    return set(re.findall(r"^  ([a-z_]+): \{", source[start:end], re.MULTILINE))


def _reasons_the_answer_knows() -> set[str]:
    """The keys of graph-service's own `_OVERLAY_LAG`.

    The SECOND surface that words these reasons — it goes into the prose a reader
    gets back from a question about a branch. It happens to be complete today, and
    nothing held it there: it is the same hand-maintained registry as the screen's,
    one service over, and the two drifted apart without either looking wrong.
    """
    tree = ast.parse(ANSWER.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(isinstance(t, ast.Name) and t.id == _ANSWER_RECORD for t in node.targets):
            continue
        assert isinstance(node.value, ast.Dict), (
            f"{_ANSWER_RECORD} is no longer a dict literal, so its keys cannot be "
            "read statically. Point this walk at whatever replaced it."
        )
        return {
            key.value
            for key in node.value.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }
    raise AssertionError(
        f"{_ANSWER_RECORD} is gone from {ANSWER.name}; a walk that cannot find its "
        "subject certifies everything."
    )


#: Every surface that turns a reason into words for a person. Named, because the
#: whole defect was that one of them was forgotten while the other stayed right.
SURFACES = {
    "branches screen (OVERLAY_LAG, BranchesPage.tsx)": _reasons_the_screen_knows,
    f"branch answer ({_ANSWER_RECORD}, {ANSWER.name})": _reasons_the_answer_knows,
}


def test_the_walk_finds_a_vocabulary_at_all() -> None:
    """A gate whose walk finds nothing certifies everything."""
    reasons = _reasons_the_producer_can_emit()
    assert len(reasons) >= 5, (
        f"only {len(reasons)} staleness reasons found in {_PRODUCER_FN}: "
        f"{sorted(reasons)}. The walk is broken, and a broken walk passes every "
        "assertion below."
    )
    for surface, read in SURFACES.items():
        known = read()
        assert "never_computed" in known, (
            f"{surface} parsed as {sorted(known)} — the oldest reason is missing, so "
            "the parse is reading the wrong block rather than reporting a gap."
        )


@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_every_reason_the_producer_emits_has_wording(surface: str) -> None:
    """Forgetting is loud: a new reason fails the build until somebody words it."""
    missing = sorted(_reasons_the_producer_can_emit() - SURFACES[surface]())

    assert not missing, (
        f"{missing} can reach {surface}, which has no entry for them. On the screen "
        "the lookup then yields undefined, the component falls through, and a STALE "
        "overlay renders exactly like a current one — the row LOSES its badge rather "
        "than gaining a wrong one, so nothing looks broken. Add the wording."
    )


@pytest.mark.parametrize("surface", sorted(SURFACES))
def test_no_wording_outlives_the_reason_it_explains(surface: str) -> None:
    """A key the producer can no longer emit is wording nobody can reach."""
    stale = sorted(SURFACES[surface]() - _reasons_the_producer_can_emit())

    assert not stale, (
        f"{surface} explains {stale}, which {_PRODUCER_FN} can no longer return. "
        "Dead wording reads as coverage: the next person to add a reason sees a "
        "populated record and assumes it is kept current. Remove it, or fix the walk."
    )
