"""A review finding: one judgement, and zero or more places to look.

The finding model was inherited from external analysis sources, which are
SonarQube-shaped — rule, file, line. That is a LINTER's model. Review breaks it
in three ordinary cases, and the third has no address in principle::

    "these three modules reach the database around the repository"   many places
    "extract these functions into a new module"                      a file that
                                                                     does not exist
    "this MR does two unrelated things, split it"                    no place

**The schema never required one file — measured before deciding** (2026-08-31,
live Neo4j)::

    :Finding carrying a file_path      32516
    :Finding without one                 650    architectural smells, already in prod
    of those, carrying edges         652 of 653

So the constraint lived in the author's head, not in the graph, and pathless
findings have been shipping for months.

Two consequences worth stating, because both are invisible in the linter model:

* **A place is WHERE TO LOOK, never where something will be.** "Extract these
  into `repo.py`" names a file that does not exist; putting it in the address
  sends the reader to a 404 and loses the files they should actually read. The
  proposed path belongs in the judgement's text.
* **A finding with no place says why, and never by its emptiness.** A model finding
  always quotes code, so no place means the quote could not be placed, and the
  cause (`Unplaceable`) is the sentence the reader gets. A finding does not LOSE its
  places: the place is a property of the stored finding, and the review retires a
  finding whose file left the line's change together with its verdict (ADR-171). The
  earlier design — the overlay prune taking the place and leaving the judgement — was
  never what storage did: the prune deleted the finding whole.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ai_council_shared.severity import Severity

from review_service.domain.dismissal import Dismissal
from review_service.domain.excerpt import Excerpt


class Unplaceable(StrEnum):
    """Why a fragment has no place. Each says something different about the finding.

    The VALUE is the sentence a person reads — in the publish window, on the page and in
    the merge request (:func:`no_place_because`). The graph stores the NAME
    (`authored.author_finding`) and the wire a proto enum, so rewording a sentence moves
    nothing stored. A new cause is a new sentence by construction.
    """

    #: Nowhere in the change. The finding is probably wrong.
    NOT_IN_DIFF = "the code it quotes is nowhere in this change"
    #: Template code in several files. Choosing one swaps a wrong position for a
    #: different wrong position, and the reader cannot see that it happened.
    AMBIGUOUS = "the code it quotes is in more than one file of this change"
    #: A quote of a DELETED line. The finding is probably RIGHT — there is simply
    #: no line on the new side to attach it to.
    ONLY_REMOVED = "the code it quotes is on the removed side, so there is no new line to comment on"
    #: The file never reached the reviewer. The finding was not checked at all.
    FILE_NOT_SUPPLIED = "the file it names was not among those the reviewer was shown"


@dataclass(frozen=True)
class Place:
    """Where to look. A file, and a line when there is one.

    ``line`` is optional because an architectural finding is about a package or
    a module rather than a line — 650 such findings already exist in the graph.
    A missing line is not a missing place; it only decides which comment form
    the forge can take.
    """

    file_path: str
    line: int | None = None

    def __post_init__(self) -> None:
        if not self.file_path.strip():
            raise ValueError(
                "a place needs a file — an empty path is not an address, and a "
                "reader sent there learns nothing",
            )


class CommentForm(StrEnum):
    """Which of the forge's two comment shapes a finding is published as.

    ``INLINE`` anchors in the diff and needs exactly one located place.
    ``GENERAL`` is the merge-request comment, and is where everything else goes —
    including a finding with no place at all, which the old model could not
    publish because it could not represent it.
    """

    INLINE = "inline"
    GENERAL = "general"


@dataclass(frozen=True)
class ReviewFinding:
    """One judgement about the change, plus the places it points at.

    ``rule`` names what was applied; ``judgement`` is the sentence a person
    reads. Neither carries a path — that is the whole point of :class:`Place`.

    A finding with no place says WHY by its ``unplaceable`` cause, never by the emptiness
    of ``places`` (:func:`no_place_because`). It cannot LOSE its places: a place is a
    property of the stored finding, and a finding whose file left the line's change goes
    with its verdict (ADR-171).
    """

    rule: str
    judgement: str
    places: tuple[Place, ...] = ()

    #: The PROJECT rule the finding breaks — its address and name — when the reviewer named one
    #: and it is a rule that call was given (`call_scope.CallScope`); both empty otherwise.
    #: Apart from ``rule``, which is the finding's kind and is hashed into its identity: naming
    #: the rule must not give every stored finding a new identity (defect b23c7fb8).
    violates_fqn: str = ""
    violates_name: str = ""

    #: WHY this finding has no place, when it has none. ``None`` when it is placed — and
    #: on a finding stored before the cause was kept.
    #:
    #: A cause and not a boolean, because the four causes say OPPOSITE things: nowhere in
    #: the change (probably wrong), in several files (the code IS here), on the removed
    #: side (probably RIGHT), or in a file the reviewer was never shown (not checked at
    #: all). The second-pass filter reads only the first as a ground for removal, and the
    #: person deciding what to publish reads each as its own sentence.
    unplaceable: Unplaceable | None = None

    #: What the model said ABOUT the judgement, carried rather than re-derived.
    #:
    #: ``severity`` is optional because absence is a THIRD state: a finding read
    #: back from a row that carries no severity was never graded, which is a
    #: different fact from ``INFO`` — the lowest grade a model can assign. The two
    #: are folded by any non-optional field, and `reply.py` SORTS by this scale,
    #: so the fold would quietly bury an ungraded finding among the trivial ones.
    severity: Severity | None = None
    category: str = ""
    suggestion: str = ""
    reasoning: str = ""

    #: What tells this finding from another ACROSS runs, and therefore which
    #: stored node belongs to it. Both halves are carried because an empty string
    #: alone cannot say why it is empty: the proto has declared `fingerprint` and
    #: `fingerprint_unusable_reason` since the message was written, and until
    #: 2026-09-10 nothing assigned either — so the finding a run REPORTED and the
    #: node an overlay would HOLD had no key in common, and the second pass
    #: (which FILTERS) could only be joined against by position.
    #:
    #: Empty `fingerprint` beside a non-empty reason is the honest pair: hashing
    #: an unidentifiable finding as a blank makes two DIFFERENT unknowns sign
    #: alike, and a matching signature reads as "already judged".
    fingerprint: str = ""
    fingerprint_unusable_reason: str = ""

    #: The outcome of the second pass that judged THIS finding — "performed",
    #: "not_performed" or "skipped", the `PassOutcome` values — and EMPTY when
    #: nothing recorded one (a finding stored before 2026-09-23). Per finding and
    #: not per line: a line shows findings of many runs side by side, a reused
    #: unit keeping what an earlier run said, so a line-level stamp would vouch for
    #: findings the pass never saw. Empty is never read as "skipped": a claim about
    #: a pass nobody recorded is a claim nobody made.
    second_pass: str = ""

    #: The problem's name in the reviewer's words (ADR-160) — what a person reads first.
    #: EMPTY for a finding stored before titles were asked for, or one whose reply
    #: carried none; a reader then names it by its category rather than inventing one.
    title: str = ""

    #: The code the finding was placed on: the new-side lines of the hunk its quote was
    #: found in (`domain.excerpt`). ``None`` for an unplaced finding and for one stored
    #: before excerpts were kept — a reader shows no code rather than other code.
    excerpt: Excerpt | None = None

    #: A person's "not an issue" on this finding of this change (ADR-162), joined by
    #: the fingerprint when the line's state is READ. ``None`` when nobody marked it —
    #: and always ``None`` on a finding a run produces, since a mark is never the run's.
    dismissal: Dismissal | None = None


def comment_form(finding: ReviewFinding) -> CommentForm:
    """Which comment shape this finding is published as. Total by construction.

    A finding with several places is ONE judgement and gets ONE general comment.
    Posting it per place would show the reader the same sentence in two files
    and hide that it is a single problem spanning both — which is exactly what
    the multi-place form exists to express.
    """
    if len(finding.places) == 1 and finding.places[0].line is not None:
        return CommentForm.INLINE
    return CommentForm.GENERAL


#: Why a finding has no place when nothing recorded why: one stored before its cause was
#: kept. Said as exactly that — not "about the change as a whole", a claim about the
#: reviewer's intent that nobody recorded (every model finding quotes code, ADR-171).
NO_PLACE_RECORDED = "no place was recorded for it"


def no_place_because(finding: ReviewFinding) -> str:
    """Why this finding has no place, in the words a person reads; EMPTY when it has one.

    The cause's own sentence (`Unplaceable`'s value), so the publish window, the merge
    request and the second pass read one answer rather than each composing its own.
    """
    if finding.places:
        return ""
    return finding.unplaceable.value if finding.unplaceable is not None else NO_PLACE_RECORDED
