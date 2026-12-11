"""Reading the model's structured answer into findings (block B3).

Findings are assembled from STRUCTURED output, never from prose, and that is a
measured decision rather than a taste: once a model is given tools it stops
"writing" and starts "exploring" — the substance goes into tool calls and the
text becomes a short closing sentence. This project's commit-message generator
broke exactly that way, reading only the text and receiving a stub.

What the model returns per finding::

    title · file path · verbatim fragment · comment · category · severity
    suggestion (optional) · reasoning (optional)

The title is demanded by the schema the CLI holds the model to, and still read as
optional here: dropping a finding because it came without a name would lose a real
problem over a presentation field (`REVIEW_DEMANDED_FIELDS` against
`REVIEW_REQUIRED_FIELDS`).

**No line number, in any form.** The place is computed by matching the quoted
fragment against the diff (:mod:`review_service.domain.anchoring`), so the
fragment must exist there verbatim. That is also a defence: a model that never
names a line cannot point a finding at an arbitrary one.

Two rules pull against each other here on purpose:

* **fall toward silence** — an item that cannot be read must not become an
  invented defect;
* **never be silent about the silence** — every drop is counted with its cause,
  or "the model found nothing" and "we could not read what it found" become one
  empty answer.

``category`` is deliberately a free string for now. Severity is shared with
analyzer findings because the unified feed must sort across both; the CATEGORY
vocabulary for a review finding is a product decision that belongs with that feed
(step 5), and inventing one here would create the second vocabulary this module's
severity choice exists to avoid. Said out loud so the next reader sees a decision
rather than an omission.

## An answer that is not in the shape is NOT a clean review

`read_reply` is the whole-reply half, and it exists because of what the two
readings cost. The model is asked for one object under `findings`; a reply that is
prose, or JSON without that key, carries no items — so reading it as "zero items"
files it as a review that raised nothing, which is the strongest claim this system
makes. That is the same collapse the per-item `dropped` counters exist to prevent,
one level up: silence and a clean bill must never be the same bytes.

The refusal judge runs FIRST and elsewhere (`domain.turn`), because a refusal is
also shapeless and its cause is the better sentence. This module answers the next
question only: the model answered — could we read it?
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from ai_council_shared.agent_job_contract import (
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    Declarations,
    read_declarations,
)
from ai_council_shared.severity import Severity, worst_first
from claude_bridge.llm_output import find_array_under

#: Findings kept per turn, worst first. A long list triages as noise, so the
#: reader gets the worst three — and the number cut travels with them, because a
#: silent truncation loses real findings with nothing saying so.
MAX_FINDINGS = 3

#: Short local alias for the shared wire-key map — see `_read_one`.
_WIRE = REVIEW_FINDING_FIELDS


class Dropped(StrEnum):
    """Why an item the model returned could not be read as a finding.

    Kept apart because they say different things about the model's answer: a
    missing fragment is an unplaceable finding, an unknown severity is a typo,
    and an unreadable item is a broken contract.
    """

    NOT_AN_ITEM = "the item was not a mapping of fields"
    NO_FILE = "the item named no file"
    NO_FRAGMENT = "the item quoted no code, so its place cannot be computed"
    NO_COMMENT = "the item carried no judgement"
    BAD_SEVERITY = "the item's severity is not on the shared scale"


@dataclass(frozen=True)
class RawFinding:
    """One finding as the model stated it, before it is placed.

    There is no ``line`` field and that is structural: the place comes from
    matching ``fragment`` against the diff, and a line field would let the model
    point a finding anywhere while the fragment defence quietly stopped mattering.
    """

    file_path: str
    fragment: str
    comment: str
    category: str
    severity: Severity
    suggestion: str = ""
    reasoning: str = ""
    #: The problem's name in the reviewer's words — what a person reads first. Empty
    #: when the reply carried none; the reader never drops a finding over it.
    title: str = ""
    #: The project rule the finding says it breaks, as the reviewer copied its name. A CLAIM
    #: until the run reads it against the rules that call was given (`call_scope.CallScope`):
    #: then it is that rule's own name, or empty — never a name the call was not given.
    rule_named: str = ""
    #: The address of that rule, set only by that reading; the reader of the reply leaves it
    #: empty, because the reply alone cannot say which rules the call was given.
    violates_fqn: str = ""


@dataclass(frozen=True)
class ReadReply:
    """What one reply yielded, and what it cost to read.

    ``dropped`` is empty for a clean "found nothing" and non-empty when items
    were unreadable — the two end with the same empty ``findings`` and mean
    opposite things.

    ``declarations`` is what the reviewer said it did with each file it was given
    (`REVIEW_EXAMINED_KEY`). ``None`` means the reply carried no such array at all —
    a worker older than the contract that asks for it — which is NOT the same as an
    empty array: that one vouches for nothing, and every unit it leaves out fails.
    """

    findings: tuple[RawFinding, ...]
    dropped: Mapping[Dropped, int]
    over_ceiling: int
    declarations: Declarations | None = None


def _text(item: Mapping[str, object], key: str) -> str:
    value = item.get(key)
    return value.strip() if isinstance(value, str) else ""


def _read_one(item: object) -> RawFinding | Dropped:
    """One item, or the reason it is not one. Never a half-built finding."""
    if not isinstance(item, Mapping):
        return Dropped.NOT_AN_ITEM
    # Wire keys from the shared contract, never spelled here: the prompt's example
    # is generated from the same map, so the two cannot ask for and read different
    # names. They once did, and every finding was dropped as "named no file".
    if not _text(item, _WIRE["file_path"]):
        return Dropped.NO_FILE
    if not _text(item, _WIRE["fragment"]):
        return Dropped.NO_FRAGMENT
    if not _text(item, _WIRE["comment"]):
        return Dropped.NO_COMMENT
    try:
        severity = Severity(_text(item, _WIRE["severity"]))
    except ValueError:
        # Not coerced to a default: a typo turned into `medium` becomes a
        # real-looking finding, and nothing downstream can see it was invented.
        return Dropped.BAD_SEVERITY
    return RawFinding(
        file_path=_text(item, _WIRE["file_path"]),
        fragment=_text(item, _WIRE["fragment"]),
        comment=_text(item, _WIRE["comment"]),
        category=_text(item, _WIRE["category"]),
        severity=severity,
        suggestion=_text(item, _WIRE["suggestion"]),
        reasoning=_text(item, _WIRE["reasoning"]),
        title=_text(item, _WIRE["title"]),
        rule_named=_text(item, _WIRE["rule"]),
    )


def read_findings(items: Sequence[object]) -> ReadReply:
    """Read the model's items into findings, worst first, capped and counted.

    Per ITEM, not per reply: refusing everything over one malformed entry would
    throw away findings the model got right.

    The sort takes its key from ``worst_first.rank`` rather than reproducing the
    order — reproducing it is how a second severity vocabulary starts — and it is
    stable, so equal severities keep the order they arrived in and one reply
    cannot produce two different top-three lists.
    """
    kept: list[RawFinding] = []
    dropped: dict[Dropped, int] = {}
    for item in items:
        read = _read_one(item)
        if isinstance(read, Dropped):
            dropped[read] = dropped.get(read, 0) + 1
        else:
            kept.append(read)

    ranked = sorted(kept, key=lambda f: worst_first.rank(f.severity))
    return ReadReply(
        findings=tuple(ranked[:MAX_FINDINGS]),
        dropped=dropped,
        over_ceiling=max(0, len(ranked) - MAX_FINDINGS),
    )


@dataclass(frozen=True)
class UnreadableReply:
    """The model answered, and the answer was not in the contract's shape.

    Distinct from ``ReadReply`` with empty findings, which means the model looked
    and raised nothing. Collapsing the two would report a clean review over a reply
    nobody could read — and `Dropped` already keeps that distinction per ITEM, so
    losing it for the whole reply would be inconsistent as well as wrong.
    """

    reason: str


def read_reply(text: str) -> ReadReply | UnreadableReply:
    """Read a whole reply: find the findings array, then read its items.

    The array is located with :func:`claude_bridge.llm_output.find_array_under` —
    the SAME function the host worker's validator reaches through
    ``agent_runner.find_summary``, over the same text. One scanner, two callers
    with different inputs; a private one here would be a second reader of one
    model answer, drifting from the validator that accepted the reply.

    The LAST object carrying the key wins, which matters here specifically: the
    activity self-corrects once, so a reply can carry a rejected answer followed
    by the corrected one, and reading the first would act on the answer that was
    already refused.
    """
    items = find_array_under(text, REVIEW_FINDINGS_KEY)
    if items is None:
        return UnreadableReply(reason=(
            f'the reply carried no "{REVIEW_FINDINGS_KEY}" array, so nothing in '
            f"it could be read as a review — this is not a clean result"
        ))
    # Located by the same scanner, and read by the contract's ONE reader of it — the
    # host worker's validator asks the same function whether every file was declared,
    # so the two cannot disagree about a file spelled `./a.py`.
    examined = find_array_under(text, REVIEW_EXAMINED_KEY)
    return replace(
        read_findings(items),
        declarations=None if examined is None else read_declarations(examined),
    )
