"""The door the three wire gates cannot watch: the PRODUCER inventing a zero.

`test_a_share_keeps_its_absence_across_the_wire` reads the `.proto` source,
`test_no_reachable_field_can_lose_its_absence` walks the compiled descriptor, and
both answer one question — can an absent number arrive as `0` because the field
has no presence. They are necessary and they are all about the WIRE.

None of them can see a producer that computes `0.0` and hands it to a perfectly
declared `optional double`. Presence is then correct and the VALUE is the lie,
which is strictly worse: the reader gets a confident measurement instead of an
em dash, and nothing in the contract is wrong.

**That is not a hypothetical.** This base already recorded the same failure one
product over: the Martin metrics report `modifiability = 0.0` on 25 of 26
projects, because the inputs are absent and the arithmetic collapses rather than
refusing. The knowledge entry is
`knowledge/note/c8d6f6905b89488fb37674204dfcb63c`.

## What this gate does, and what it cannot do

It DERIVES the population — every field and every property in
`review_service.domain` annotated as a NUMBER THAT CAN BE ABSENT (`int | None`,
`float | None`) — and refuses to run on a population it did not fully classify.
Sub-objects and enum causes are excluded structurally, by their annotation,
rather than by anybody's judgement about what counts as a measurement.

Each classified quantity is then EXECUTED twice:

    absent   an input where the quantity genuinely cannot exist  -> must be None
    present  an input where it can                               -> must not be

The second arm is not decoration. Without it a producer that returned `None`
unconditionally — an absence that is never a measurement — passes every
assertion above, and the panel that reads it shows an em dash forever.

**Its blind spot, stated where it is read:** the gate proves each quantity has
an absent case and a present one; it does NOT prove the producer picks the right
one on every input in between. `rate` over a partially-waived selection is
outside its reach. What it buys is that a quantity added later cannot ship
without somebody deciding, in code that runs, what its absence means.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import inspect
import pkgutil
import typing
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import review_service.domain as domain_package
from ai_council_proto.ai_council.graph.v1 import (
    KnowledgeReviewCalibration,
    KnowledgeReviewQueue,
    ListKnowledgeReviewCalibrationsResponse,
)
from review_service.domain.anchoring import PlacementCounts
from review_service.domain.finding import Place
from review_service.domain.grouping import Grouping, UnitGroup
from review_service.domain.knowledge_review_settings import (
    KnowledgeQueue,
    Measurement,
    Measurements,
    read_knowledge_reviewer,
)
from review_service.domain.reconcile import (
    SUPPLIED_LIST_HAS_NO_DENOMINATOR,
    UNMEASURABLE,
    Coverage,
)
from review_service.domain.review_settings import ReviewerOffer, ReviewModel
from review_service.domain.second_pass import PassOutcome, SecondPassReport
from review_service.domain.state import listed
from review_service.domain.ticket_distill_settings import read_ticket_distiller
from review_service.domain.unit_identity import UnitKey
from review_service.graph_reader import mark_from_row
from review_service.knowledge_measurements import GraphKnowledgeQueues, measurements_from

_NUMBERS = {int, float}


@dataclass(frozen=True)
class Quantity:
    """One number that can be absent, and the two inputs that prove it.

    `why` is prose and carries no weight on its own — the two callables are what
    the gate executes. It exists so the next reader learns what absence MEANS
    here without re-deriving it from the arithmetic.
    """

    why: str
    absent: tuple[tuple[str, Callable[[], object]], ...]
    present: Callable[[], object]


_OFFER = ReviewerOffer(models=(ReviewModel(id="claude-sonnet-5", label="Sonnet 5"),))


def _measured(
    *, tpr_lower: float | None = None, fpr_upper: float | None = None,
    precision_lower: float | None = None,
) -> Measurement:
    """How one model measured, through the ONE producer of measurements, as graph-service answers
    a finished calibration: the bounds it sends, and only those (R-KR-39)."""
    return measurements_from(ListKnowledgeReviewCalibrationsResponse(
        calibrations=[KnowledgeReviewCalibration(
            state="done", prompt_identity="kr-p", model="m", probes=300, tpr_lower=tpr_lower,
            fpr_upper=fpr_upper, precision_lower=precision_lower,
        )],
        live_prompt_identity="kr-p",
    )).by_model["m"]


def _bounded() -> Measurement:
    return _measured(tpr_lower=0.71, fpr_upper=0.012, precision_lower=0.62)


def _coverage(**over: object) -> Coverage:
    base: dict[str, object] = {
        "selected": 4, "reused": 0, "checked": 4, "failed": 0,
        "waived": 0, "verdict": "covered", "reasons": {},
    }
    return Coverage(**{**base, **over})  # type: ignore[arg-type]


def _queue_read(**counts: Any) -> KnowledgeQueue:  # noqa: ANN401
    """What review-service makes of graph-service's answer, through a real encode and decode."""

    class _Graph:
        async def get_knowledge_review_queue(self, _request: object) -> KnowledgeReviewQueue:
            return KnowledgeReviewQueue().parse(bytes(KnowledgeReviewQueue(waiting=5, **counts)))

    return asyncio.run(GraphKnowledgeQueues(_Graph()).of("p"))  # type: ignore[arg-type]


def _counted_by_kind(name: str) -> Quantity:
    return Quantity(
        why=(
            "a graph-service older than the counts by kind sends none of them (KR-27), and a page "
            "reading that as 0 would say «no pairs» of a queue full of them; a true 0 stays a number"
        ),
        absent=(("a server older than the count", lambda: getattr(_queue_read(), name)),),
        present=lambda: getattr(_queue_read(**{name: 0}), name),
    )


#: Every derived quantity, with the inputs that decide it. A new one fails the
#: completeness check below until it appears here — and appearing here is not
#: enough, because both of its arms are run.
_QUANTITIES: dict[str, Quantity] = {
    "knowledge_review_settings.KnowledgeQueue.waiting_code": _counted_by_kind("waiting_code"),
    "knowledge_review_settings.KnowledgeQueue.waiting_pairs": _counted_by_kind("waiting_pairs"),
    "knowledge_review_settings.KnowledgeQueue.taken_today_code": _counted_by_kind("taken_today_code"),
    "knowledge_review_settings.KnowledgeQueue.taken_today_pairs": _counted_by_kind("taken_today_pairs"),
    "reconcile.Coverage.rate": Quantity(
        why=(
            "two different absences, and they say opposite things: nothing was "
            "selected, against a selection the caller composed so no denominator "
            "relates it to the change"
        ),
        absent=(
            ("empty selection", lambda: _coverage(selected=0, checked=0).rate),
            ("supplied list", lambda: _coverage(
                verdict=UNMEASURABLE,
                unmeasurable_reason=SUPPLIED_LIST_HAS_NO_DENOMINATOR,
            ).rate),
        ),
        present=lambda: _coverage().rate,
    ),
    "grouping.Grouping.lone_share": Quantity(
        why="a share over nothing to group is not a small share",
        absent=(("no units", lambda: Grouping(groups=()).lone_share),),
        present=lambda: Grouping(groups=(
            UnitGroup(anchor="a", units=(
                UnitKey(operation="modified", path="a/x.py"),
                UnitKey(operation="modified", path="a/y.py"),
            )),
            UnitGroup(anchor="b", units=(UnitKey(operation="modified", path="b/z.py"),)),
        )).lone_share,
    ),
    "anchoring.PlacementCounts.placed_share": Quantity(
        why="a share over no findings would read as 'nothing could be placed'",
        absent=(("no findings", lambda: PlacementCounts(
            placed=0, unplaced=0, by_cause={}).placed_share),),
        present=lambda: PlacementCounts(
            placed=1, unplaced=1, by_cause={}).placed_share,
    ),
    "second_pass.SecondPassReport.dropped_by_model": Quantity(
        why=(
            "a count over a judgement nobody made; a 0 here is the claim "
            "'checked, nothing wrong', which is what lets an unchecked run publish"
        ),
        absent=(("no verdict", lambda: SecondPassReport(
            outcome=PassOutcome.SKIPPED,
            reason="no second-pass judge is configured",
        ).dropped_by_model),),
        # Deliberately ZERO: it is a real measurement and must stay
        # distinguishable from the absence above, which is the whole contract.
        present=lambda: SecondPassReport(
            outcome=PassOutcome.PERFORMED, dropped_by_model=0,
        ).dropped_by_model,
    ),
    "state.ReviewedLines.lines_total": Quantity(
        why=(
            "the listing and the count are two reads, so the denominator can "
            "fail beside a good listing; a 0 would claim an empty project"
        ),
        absent=(("count failed", lambda: listed(
            lines=(), lines_total=None).lines_total),),
        present=lambda: listed(lines=(), lines_total=7).lines_total,
    ),
    "finding.Place.line": Quantity(
        why=(
            "an architectural finding is about a module, not a line; line "
            "numbering is 1-based, so a 0 here would be an address that cannot "
            "exist rather than a missing one"
        ),
        absent=(("no line", lambda: Place(file_path="a.py").line),),
        present=lambda: Place(file_path="a.py", line=3).line,
    ),
    "dismissal.Dismissal.line": Quantity(
        why=(
            "the line of the finding a mark was put on, kept for the day the review "
            "stops raising it (ADR-162); a finding about the change as a whole had "
            "none, and a 0 would be an address that cannot exist"
        ),
        # Produced by the one decoder of a stored mark, reading the snapshot the
        # write took with `coalesce(toString(f.line), '')`.
        absent=(("finding had no line", lambda: mark_from_row(
            {"fingerprint": "fp", "line": ""}).line),),
        present=lambda: mark_from_row({"fingerprint": "fp", "line": "3"}).line,
    ),
    "knowledge_review_settings.Measurement.precision_lower": Quantity(
        why=(
            "the precision of «replaced» needs both bounds; without either it is not measurable, "
            "and a 0 would rank a model below every measured one when choosing the default"
        ),
        absent=(
            ("a bound missing", lambda: _measured(tpr_lower=0.71).precision_lower),
            ("nothing bounded", lambda: _measured().precision_lower),
        ),
        present=lambda: _bounded().precision_lower,
    ),
    "knowledge_review_settings.KnowledgeReviewer.daily_budget": Quantity(
        why=(
            "no limit on the entries a reviewer is given a day (KC-2.18, R-KR-53); a 0 would read "
            "as 'nothing may be reviewed', which is what switching the review off says instead. "
            "Since KR-6 the ABSENCE of a limit is a choice a person made, and a project that chose "
            "nothing gets the installation's finite default — so the absent case here is the "
            "chosen 'no limit', never a project that said nothing"
        ),
        absent=(
            ("a project that chose no limit", lambda: read_knowledge_reviewer(
                {"knowledge_review": {"daily_budget": None}}, _OFFER, Measurements()).daily_budget),
        ),
        present=lambda: read_knowledge_reviewer(
            {"knowledge_review": {"daily_budget": 25}}, _OFFER, Measurements()).daily_budget,
    ),
    "ticket_distill_settings.TicketDistiller.daily_budget": Quantity(
        why=(
            "no limit on the tickets the agent is given a day (KC-2.18, R-KR-53); a 0 would read "
            "as 'nothing may be distilled', which is what switching the distillation off says instead"
        ),
        absent=(
            ("a project that set nothing", lambda: read_ticket_distiller({}, _OFFER).daily_budget),
            ("a project that set other things", lambda: read_ticket_distiller(
                {"ticket_distill": {"enabled": False}}, _OFFER).daily_budget),
        ),
        present=lambda: read_ticket_distiller(
            {"ticket_distill": {"daily_budget": 25}}, _OFFER).daily_budget,
    ),
}


def _is_optional_number(annotation: object) -> bool:
    """A NUMBER that can be absent — not a sub-object and not an enum cause.

    Read off the annotation rather than from a judgement about what counts as a
    measurement, so `Grouping | None` and `Unplaceable | None` fall out by their
    type instead of by somebody's opinion.
    """
    if isinstance(annotation, str):
        flat = annotation.replace(" ", "")
        return flat in {"int|None", "float|None", "None|int", "None|float"}
    args = typing.get_args(annotation)
    return bool(args) and type(None) in args and any(a in _NUMBERS for a in args)


def _derive() -> dict[str, str]:
    """Every optional number in the domain, walked from the PACKAGE.

    Walked rather than listed: a quantity added to a module nobody remembers is
    exactly the case a hand-written roster misses, and this repository has paid
    for that shape more than once.
    """
    found: dict[str, str] = {}
    for module_info in pkgutil.iter_modules(domain_package.__path__):
        module = importlib.import_module(
            f"review_service.domain.{module_info.name}",
        )
        for class_name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__:
                continue
            prefix = f"{module_info.name}.{class_name}"
            if dataclasses.is_dataclass(cls):
                for field in dataclasses.fields(cls):
                    if _is_optional_number(field.type):
                        found[f"{prefix}.{field.name}"] = "field"
            for name, member in vars(cls).items():
                if not isinstance(member, property) or member.fget is None:
                    continue
                returns = getattr(member.fget, "__annotations__", {}).get("return")
                if returns is not None and _is_optional_number(returns):
                    found[f"{prefix}.{name}"] = "property"
    return found


def test_every_optional_number_in_the_domain_is_classified() -> None:
    """Completeness, in both directions, so the roster cannot drift either way."""
    derived = _derive()

    unclassified = sorted(set(derived) - set(_QUANTITIES))
    assert not unclassified, (
        f"{unclassified} can be absent and nothing here says what that absence "
        "means or proves the producer emits it. A number that cannot be computed "
        "must be None rather than 0 — classify it, with both an input where it "
        "is absent and one where it is not."
    )
    stale = sorted(set(_QUANTITIES) - set(derived))
    assert not stale, (
        f"{stale} is classified here and is no longer an optional number in the "
        "domain. Either it was removed, or its annotation lost its `| None` — "
        "and the second is the defect this file exists to catch."
    )


def test_the_walk_reaches_more_than_one_module() -> None:
    """A floor, because a broken walk clears every assertion above at once.

    An import error or a renamed package would make `_derive()` return `{}`, the
    subtraction empty, and the completeness check green over nothing.
    """
    derived = _derive()
    modules = {name.split(".", 1)[0] for name in derived}

    assert len(derived) >= len(_QUANTITIES), (
        f"the walk found {len(derived)} optional numbers and {len(_QUANTITIES)} "
        "are classified — a walk that lost members makes the check above vacuous"
    )
    assert len(modules) >= 4, (
        f"every optional number came from {sorted(modules)}; the walk is not "
        "crossing the domain package"
    )


def test_each_quantity_is_absent_where_it_cannot_be_computed() -> None:
    """The behaviour, executed. Prose in `why` proves nothing on its own."""
    for name, quantity in sorted(_QUANTITIES.items()):
        for label, build in quantity.absent:
            assert build() is None, (
                f"{name} returned a number on '{label}', where it cannot be "
                f"computed: {quantity.why}. A zero there is a measurement the "
                "reader will act on."
            )


def test_each_quantity_still_reaches_a_value_when_it_can() -> None:
    """The control, and without it every assertion above passes on a dead producer.

    `is not None` rather than truthiness on purpose: `dropped_by_model` is
    legitimately `0` here, and telling that zero from the absence above is the
    entire contract of the field.
    """
    for name, quantity in sorted(_QUANTITIES.items()):
        value = quantity.present()
        assert value is not None, (
            f"{name} is absent even where it CAN be computed — a quantity that "
            "is never a number is not honouring absence, it is missing"
        )
        assert isinstance(value, int | float), (
            f"{name} produced {type(value).__name__} rather than a number"
        )
