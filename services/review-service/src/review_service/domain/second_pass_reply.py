"""Turning the second-pass judge's raw reply into a verdict, or into a reason.

The producer of :class:`SecondPassVerdict`. Until this module existed the type
had no maker, so `may_publish_unconfirmed` was false on every run in the product
— the mechanism stood complete and unreachable.

## The one thing this module must never do

Return an empty verdict for a reply it could not read. `apply_second_pass` reads
an empty ``refuted`` with no ``unreadable_reason`` as **PERFORMED, nothing to
remove** — the single answer that lets a run be published into somebody's merge
request without a person confirming each comment. A refusal parsed as "nothing
to remove" would therefore turn a model that declined to look into a clean bill
of health, with every layer above behaving correctly.

So the reply is judged BEFORE it is parsed, through
`claude_bridge.llm_output.unusable_reason` — the project's one judge of model
output that the product reads, never a second copy. Only then is the array
looked for. The same ordering, and the same reason, as
`review_service.domain.turn`: a refusal is also shapeless, so a parser let in
first would report "no array" — true, useless, and it buries the fact that the
model refused.

## Two kinds of damage, and they are not the same kind

The split below is this module's actual content, so it is stated rather than
implied::

    the INDEX is wrong      -> the whole verdict is unreadable
    the EVIDENCE is wrong   -> this one refutation is dropped, the finding kept

An index that is not an integer, or that names a comment nobody showed, is
evidence that the judge's frame of reference is not the list it was given. Every
OTHER number in that reply is then equally suspect — including the ones that
happen to land in range — so reading them would let a miscounted answer remove
real findings.

A quote that is not in the change costs only its own refutation. It is a claim
about ONE comment, and the judge was told plainly that an ungrounded line is
discarded. The finding stands, which is what an unproven refutation should cost.

This differs from `review_service.domain.reply`, which reads the FIRST pass per
item throughout, and the difference is the direction of harm: there an unreadable
item costs a finding nobody gets to see, here a misread index REMOVES a finding
somebody already paid a model to produce.

## What the grounding check buys, and what it does not

`appears_in_change` proves the quoted line is in the diff. It does NOT prove the
line refutes anything — no mechanism can, which is why ground B needs a model at
all. What it removes is the cheapest failure: a refutation with invented
evidence, which is otherwise indistinguishable from a real one.

## Declared boundary: the ungrounded count does not cross the wire

`SecondPassReading.ungrounded` is returned here and LOGGED by the judge. It is
not on `SecondPassVerdict`, not in `SecondPassReport`, and not in the proto. A
number rendered nowhere is furniture, and what matters is already visible where
a person looks — an ungrounded refutation keeps its finding, so the reader sees
the comment itself rather than a counter. Putting it on the wire is a decision
for whoever wants to watch judge quality over time, and it belongs with that
reader rather than being built ahead of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ai_council_shared.agent_job_contract import (
    SECOND_PASS_FIELDS,
    SECOND_PASS_REFUTED_KEY,
)
from claude_bridge.llm_output import find_array_under, unusable_reason

from review_service.domain.anchoring import Hunk, appears_in_change
from review_service.domain.second_pass import SecondPassVerdict

#: Wire keys, READ from the shared contract rather than typed here. The prompt's
#: example is generated from the same map, so the asker and the reader cannot
#: drift. The measured failure this discipline exists for is a well-formed reply
#: whose every item is dropped — which reads as "the judge found nothing to
#: remove", i.e. as permission to publish.
_INDEX = SECOND_PASS_FIELDS["index"]
_EVIDENCE = SECOND_PASS_FIELDS["evidence"]


@dataclass(frozen=True)
class SecondPassReading:
    """The verdict, plus what the reader had to discard to produce it.

    ``ungrounded`` counts refutations whose quoted line is not in the change.
    Zero is a real measurement here and is always available once a verdict was
    read at all — unlike `SecondPassReport.dropped_by_model`, which is ABSENT
    without a verdict. The two are different questions and neither substitutes.
    """

    verdict: SecondPassVerdict
    ungrounded: int = 0


def _unreadable(reason: str) -> SecondPassReading:
    return SecondPassReading(verdict=SecondPassVerdict(unreadable_reason=reason))


def _index_of(item: dict[str, Any], *, shown: int) -> int | str:
    """The 0-based finding this item refutes, or the reason nothing can be read.

    ``bool`` is refused explicitly, and not out of pedantry: it IS an ``int`` in
    Python, so ``True`` would silently become comment number 1 and remove a real
    finding because the model answered the wrong shape.
    """
    raw = item.get(_INDEX)
    if isinstance(raw, bool) or not isinstance(raw, int):
        return (
            f"a refutation carried {_INDEX}={raw!r}, which is not a comment "
            "number — the judge was answering about something other than the "
            "list it was shown, so no number in this reply can be trusted"
        )
    if not 1 <= raw <= shown:
        return (
            f"a refutation named comment {raw} and {shown} were shown, so the "
            "judge was counting a different list — every other number in this "
            "reply is equally unfounded"
        )
    return raw - 1


def read_second_pass_reply(
    text: str, *, shown: int, hunks: list[Hunk],
) -> SecondPassReading:
    """Read one judge reply against the ``shown`` comments it was given.

    ``shown`` is the count the caller PRINTED, not the count it holds: the range
    check is only meaningful against the list the model actually saw.

    Never raises. Every failure becomes an ``unreadable_reason`` a publisher can
    act on — an exception here would take the whole run with it, including the
    findings the first pass already paid a model to produce.
    """
    # On a current worker this sees nothing (ADR-138): the worker judges a refusal by
    # the judge's words and raises it, and hands on the schema object, never empty
    # and carrying no words. Kept for the reply of a worker that predates the
    # structured output, where it is the only judge of the prose that arrives.
    refusal = unusable_reason(text)
    if refusal:
        return _unreadable(f"the second-pass judge did not answer: {refusal}")

    items = find_array_under(text, SECOND_PASS_REFUTED_KEY)
    if items is None:
        return _unreadable(
            f'the reply carried no "{SECOND_PASS_REFUTED_KEY}" array, so nothing '
            "in it could be read as a verdict — which is not the same as a "
            "verdict that refuted nothing"
        )

    refuted: set[int] = set()
    ungrounded = 0
    for item in items:
        if not isinstance(item, dict):
            return _unreadable(
                f"a refutation arrived as {type(item).__name__} rather than an "
                "object, so the reply does not follow the contract at all"
            )
        index = _index_of(item, shown=shown)
        if isinstance(index, str):
            return _unreadable(index)

        evidence = item.get(_EVIDENCE)
        if not isinstance(evidence, str) or not appears_in_change(evidence, hunks):
            # This refutation only. The judge was told an ungrounded line is
            # discarded, and discarding it KEEPS the comment — the direction a
            # filter that removes review comments has to fail in.
            ungrounded += 1
            continue
        refuted.add(index)

    return SecondPassReading(
        verdict=SecondPassVerdict(refuted=frozenset(refuted)),
        ungrounded=ungrounded,
    )


__all__ = ["SecondPassReading", "read_second_pass_reply"]
