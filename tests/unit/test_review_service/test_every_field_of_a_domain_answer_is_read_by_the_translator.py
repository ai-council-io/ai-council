"""Every field of a domain answer is READ where that answer crosses to the wire.

The gateway hop already has a gate: `test_a_review_state_survives_the_gateway`
executes the producer and compares the keys it emits against the schema. That one
answers *is this key declared downstream*. It cannot answer *did the translator
ever look at this field*, because a field the translator never reads is never
emitted — so it is absent from both sides of that comparison and the subtraction
comes out empty. A gate can be derived from the producer, written correctly, and
still be blind for want of an input; measured 2026-09-02, when dropping
`rule_reach` from the gateway schema left all 1589 api-gateway tests green.

This gate asks the other question: the population is the DOMAIN dataclass, and
every field of it must be read in the function that turns it into a proto.

## Why a per-function scan is not enough, and the trap it walks into

`_to_proto` reads none of a Coverage's own fields — it hands the whole object to
`_coverage_to_proto`, and the helper reads them. A scan scoped to the named
function alone reports three false failures (`coverage`, `grouping`, `placement`),
and a false alarm on correct code is how a gate gets weakened rather than fixed.

**Corrected 2026-09-02:** this paragraph said `_coverage_to_proto(state)`, and the
helper now takes the `Coverage` directly (`_coverage_to_proto(state.coverage)`,
four call sites). The gate is unaffected — the one-level-down scan still finds the
helper's reads through the call — but the sentence had become a description of code
that no longer exists, which is the shape this repository spends its time removing.
Kept as a correction rather than a rewrite: a claim about code is a claim with a
date, and erasing it would hide that the date had passed.

The opposite mistake is worse and quieter: scanning the WHOLE module finds every
field name somewhere and reports success always. Both were measured here before
this file existed — the loose scan said "all 23 fields read" and could not have
said anything else.

So the seam is the function PLUS the module-local functions it calls, one level
down. That is the shape of the code: `_to_proto` is a router, the three helpers
are the translators.

## A SIBLING of this gate exists, and the pair is already diverging

`tests/unit/test_forge_service/test_every_field_a_producer_returns_is_read_by_the_translator.py`
is the same idea for the forge seams, written within three minutes of this one by
another session. Not blind duplication — its docstring cites this file's
measurement — but two implementations of one rule, which the tri-state convention
names outright: *"One rule per idea, in one place… the drift is invisible: both
look right in isolation."*

Measured 2026-09-02, and the drift is there on day one:

    theirs   _attributes_read(func_name, *, _depth: int = 1)   recursive
    this     one level, inline                                 hardcoded

At depth 1 the two behave identically. The day a translator delegates through TWO
frames, theirs is a parameter change and this one is a rewrite — and both stay
green in their own directory while disagreeing about the same question.

Consolidation is a JOINT decision (the seam maps genuinely differ per service, so
what duplicates is the machinery, not the rule) and the project has a home for
cross-cutting derived gates: `tests/unit/test_contracts/`. Recorded here rather
than left for someone to discover, because a reader of one copy cannot see the
other — which is exactly how the drift stays invisible.

## What this cannot see, stated where it is read

A field READ and then mapped to the wrong place — `head_sha=mr.merge_commit_sha`
is the recorded instance, one service over. Reading is necessary and not
sufficient; the value tests beside this one carry that half. Neither gate absorbs
the other, which is why this is its own file rather than more assertions in one
that already passes.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import pathlib
from typing import Any

import pytest
from review_service import servicer as review_servicer
from review_service.domain.anchoring import PlacementCounts
from review_service.domain.dismissal import Dismissal
from review_service.domain.excerpt import Excerpt, ExcerptLine
from review_service.domain.finding import ReviewFinding
from review_service.domain.grouping import Grouping
from review_service.domain.knowledge_review_settings import KnowledgeReviewer, Measurement, Measurements
from review_service.domain.reconcile import Coverage, RuleReach
from review_service.domain.review_settings import ReviewerOffer, ReviewModel
from review_service.domain.second_pass import SecondPassReport
from review_service.domain.state import ReviewedLine, ReviewedLines, ReviewState
from review_service.domain.ticket_distill_settings import TicketDistiller, TicketQueue
from review_service.publication import LineCommentOutcome, PublishOutcome

#: The servicer the tests import, read from ITS file: a path computed from this test's location
#: names the shared tree, so a mutation made on a copy put first on the import path would be
#: invisible to the walk while every other test ran the copy.
SERVICER = pathlib.Path(inspect.getsourcefile(review_servicer) or "")

#: Domain answer -> the function that turns it into its proto. Named rather than
#: guessed: a naming rule would silently drop a translator somebody called
#: something else, and this file exists because a gate that cannot see a member
#: reports success over the members it can.
SEAMS: dict[Any, str] = {
    Coverage: "_coverage_to_proto",
    RuleReach: "_coverage_to_proto",
    ReviewFinding: "_finding_to_proto",
    Excerpt: "_excerpt_to_proto",
    ExcerptLine: "_excerpt_to_proto",
    ReviewState: "_to_proto",
    SecondPassReport: "_second_pass_to_proto",
    Grouping: "_grouping_to_proto",
    PlacementCounts: "_placement_to_proto",
    ReviewedLine: "_queue_to_proto",
    ReviewedLines: "_queue_to_proto",
    Dismissal: "_mark_to_proto",
    # What a publication did (ADR-162): the note and each line comment's outcome.
    PublishOutcome: "_publish_outcome_to_proto",
    LineCommentOutcome: "_line_outcome_to_proto",
    # What this installation offers a project (ADR-166): the settings page draws it.
    ReviewerOffer: "_settings_to_proto",
    ReviewModel: "_settings_to_proto",
    # The project's knowledge reviewer and how each offered model measured (KC-2.5, R-KR-38/39).
    KnowledgeReviewer: "_knowledge_settings_to_proto",
    Measurements: "_knowledge_settings_to_proto",
    Measurement: "_knowledge_settings_to_proto",
    # How the project's tickets are distilled and what waits for it (KC-2.18).
    TicketDistiller: "_ticket_settings_to_proto",
    TicketQueue: "_ticket_settings_to_proto",
}

#: Translators this gate deliberately does not walk, with the REASON.
#:
#: The map above is maintained by hand, and on 2026-09-02 that cost exactly what
#: this file's own docstring predicted: a peer added `_queue_to_proto` for a new
#: RPC and the gate did not see it — 9 translators in the servicer, 3 named. A
#: test that names its subject cannot catch the subject nobody added to it.
#:
#: So the map is still named (a naming rule would silently drop a translator
#: somebody called something else), and COMPLETENESS is derived instead: every
#: `_*_to_proto` in the servicer must be a value above or an entry here.
EXEMPT_TRANSLATORS: dict[str, str] = {
    "_post_state_to_proto": (
        "takes one enum member (or None) rather than a dataclass, so there are no fields "
        "to walk; it maps BY NAME off the domain enum, so a new state fails at the lookup "
        "rather than landing as a wrong one"
    ),
    "_severity_to_proto": (
        "takes an enum member rather than a dataclass, so there are no fields to "
        "walk; it is covered by its own test, which maps BY NAME off the shared "
        "scale precisely so a member cannot be forgotten"
    ),
    "_run_to_proto": (
        "its population is RunReport plus RunOutcome, and those are walked by "
        "test_a_run_can_be_asked_for_and_its_answer_survives_the_wire, which "
        "requires a decision per field rather than only a read"
    ),
    "_finding_pass_to_proto": (
        "takes one string, the pass stamp a finding carries, rather than a "
        "dataclass, so there are no fields to walk; it maps BY NAME off "
        "PassOutcome and its absence is pinned by "
        "test_a_stored_finding_says_which_pass_checked_it"
    ),
}

#: A field the translator deliberately does not forward, with the REASON: an
#: exemption with no reason is the thing this gate is written against — see the
#: length assertion below.
EXEMPT: dict[str, str] = {
    "Grouping.groups": (
        "the wire carries GroupingCounts — how many units were grouped and how "
        "many stood alone — never the membership. Sending the groups would ship "
        "the run's internal shape to every reader, and nothing downstream reads "
        "it: the report owes the counts, and the counts are what it forwards"
    ),
    "Measurement.precision_lower": (
        "the bound `default_reviewer` ranks the models by (R-KR-39), read through "
        "`ranked_models` — the settings answer says the outcome (`default_because`, "
        "`default_among`), never the number: its reader had no decision it informed "
        "(KR-33), and a measurement's shares and bounds are panel 07's"
    ),
}

#: A floor against a walk that resolved nothing. Demoted from the main control:
#: it separates zero from something and is blind to "twenty of twenty-three".
#: Completeness comes from the population being `dataclasses.fields`, which is
#: the class itself rather than a list anybody maintains.
_MIN_FIELDS = 15


def _functions() -> dict[str, ast.FunctionDef]:
    tree = ast.parse(SERVICER.read_text(encoding="utf-8"))
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }


def _attributes_read(fn: ast.FunctionDef, functions: dict[str, ast.FunctionDef]) -> set[str]:
    """Attribute names read inside ``fn`` and inside the helpers it calls.

    One level down, deliberately. `_to_proto` is a router: it reads nothing off
    the state itself and hands the whole object to three helpers. Scoped to the
    named function alone this returns three false failures; widened to the whole
    module it returns everything and proves nothing.
    """
    seen: set[str] = set()
    for node in ast.walk(fn):
        if isinstance(node, ast.Attribute):
            seen.add(node.attr)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            callee = functions.get(node.func.id)
            if callee is not None and callee is not fn:
                seen |= {
                    inner.attr for inner in ast.walk(callee)
                    if isinstance(inner, ast.Attribute)
                }
    return seen


def _pairs() -> list[tuple[str, str, str]]:
    """(dataclass name, field name, translator) for every field of every seam.

    Leading-underscore fields are excluded, and by a DERIVED rule rather than a
    named exemption: a private field is not data the answer carries, it is how the
    answer was built. `ReviewedLines._built_here` and `StateAnswer._built_here` are
    construction guards — `compare=False`, `repr=False`, and a `__post_init__` that
    refuses a hand-assembled instance — so a translator forwarding one would put a
    constructor invariant on the wire.

    Named exemptions would work today and go stale on the next such guard; the rule
    holds for every one that follows.
    """
    return [
        (cls.__name__, f.name, fn)
        for cls, fn in SEAMS.items()
        for f in dataclasses.fields(cls)
        if not f.name.startswith("_")
    ]


def test_the_walk_finds_a_population_and_every_translator_exists() -> None:
    """A gate whose walk finds nothing certifies everything."""
    pairs = _pairs()
    assert len(pairs) >= _MIN_FIELDS, (
        f"only {len(pairs)} fields found across {len(SEAMS)} seams — the walk is "
        "broken, and a broken walk passes the assertion below."
    )
    functions = _functions()
    missing = sorted({fn for fn in SEAMS.values() if fn not in functions})
    assert not missing, (
        f"{missing} are named as translators and do not exist in {SERVICER.name}. "
        "A seam this file cannot find is a seam it reports success over."
    )


@pytest.mark.parametrize(("cls", "field", "translator"), _pairs())
def test_the_translator_reads_the_field(cls: str, field: str, translator: str) -> None:
    """A field nobody reads is a field nobody can miss downstream.

    It never reaches the wire, so it is absent from the gateway comparison too —
    which is exactly how `rule_reach` could be deleted from the schema with 1589
    tests green. The loss is silent at every hop because there is nothing to lose.
    """
    key = f"{cls}.{field}"
    if key in EXEMPT:
        pytest.skip(f"declared exemption: {EXEMPT[key]}")

    functions = _functions()
    read = _attributes_read(functions[translator], functions)

    assert field in read, (
        f"{key} is never read by {translator}() nor by the helpers it calls, so "
        "it cannot reach the wire — and nothing downstream can notice, because a "
        "field that is never emitted is missing from both sides of every "
        "declaration check. Forward it, or add it to EXEMPT with a reason."
    )


def test_an_exemption_carries_a_reason_rather_than_a_name() -> None:
    """An exemption with no reason is a rubber stamp.

    **Vacuous while EXEMPT is empty, and that is said out loud rather than left to
    look like coverage.** It arms when somebody adds the first entry; a mutation
    that proves it has to PLANT one.
    """
    thin = sorted(k for k, why in EXEMPT.items() if len(why.split()) < 5)
    assert not thin, (
        f"{thin} are exempt with no reason worth the name. Say why the translator "
        "must not forward the field — 'not needed' is what an oversight looks like."
    )


def test_the_scan_does_not_reach_a_neighbouring_translator() -> None:
    """The control that stops the scan from finding everything everywhere.

    Without it, a walk that accidentally read the whole module would report every
    field as forwarded, forever, and this file would be a green stamp. Measured:
    the module-wide version of this scan did exactly that.
    """
    functions = _functions()
    coverage_reads = _attributes_read(functions["_coverage_to_proto"], functions)

    assert "rule_reach" in coverage_reads, (
        "the scan cannot see a field the coverage translator demonstrably reads — "
        "it is broken, so its silence about the others means nothing"
    )
    assert "judgement" not in coverage_reads, (
        "the coverage translator's scan reached a FINDING's field, so it is not "
        "scoped to its own seam — every assertion above would pass on any code"
    )


def test_every_translator_in_the_servicer_is_classified() -> None:
    """The completeness half, DERIVED from the servicer rather than remembered.

    Measured 2026-09-02: 9 translators, 3 named in `SEAMS`. The six unnamed
    included `_queue_to_proto`, added by another session for a new RPC — a whole
    seam this gate existed to watch and could not see.

    A red here is not "add it to the map": it is "decide whether this translator's
    domain answer has fields that must reach the wire, and say which".
    """
    translators = {name for name in _functions() if name.endswith("_to_proto")}

    assert len(translators) >= 5, (
        f"only {len(translators)} translators found in {SERVICER.name} — the AST "
        "walk is broken, and a broken walk classifies nothing while passing"
    )

    classified = set(SEAMS.values()) | set(EXEMPT_TRANSLATORS)
    unclassified = sorted(translators - classified)
    assert not unclassified, (
        f"{unclassified} translate a domain answer onto the wire and nothing says "
        "whether their fields are watched. Add the domain class to SEAMS, or name "
        "the translator in EXEMPT_TRANSLATORS with the reason it needs no walk."
    )

    stale = sorted(classified - translators - {""})
    assert not stale, (
        f"{stale} is classified here and no longer exists in {SERVICER.name} — the "
        "classification is describing a servicer that moved"
    )


def test_an_exempt_translator_carries_a_reason_rather_than_a_name() -> None:
    """Same bar as the field exemptions above, and NOT vacuous — two entries today.

    An exemption with no reason is a rubber stamp, and this one is reachable: the
    map is non-empty, so a future entry with a thin reason fails here rather than
    arming a check nobody has seen fire.
    """
    thin = sorted(k for k, why in EXEMPT_TRANSLATORS.items() if len(why.split()) < 8)
    assert not thin, (
        f"{thin} are exempt from the walk with no reason worth the name. Say why "
        "the translator's fields need no watching — 'covered elsewhere' is what an "
        "oversight looks like when it is written down."
    )
