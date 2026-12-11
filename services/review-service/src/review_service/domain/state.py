"""What a reader gets back when it asks for a line's review state.

There are THREE answers, and this module exists so a caller cannot confuse them
or assemble a fourth:

    reviewed        a run happened. Coverage says what it covered, and an empty
                    findings list means "nothing was raised" — the strongest
                    claim this service makes.
    never reviewed  nobody has run a review on this line. Coverage is ABSENT.
    unavailable     the state could not be read. Coverage is absent, and the
                    reason says why.

**The first two collapse without the distinction, and that is not hypothetical.**
A run over an empty diff finishes with ``selected = 0`` and ``verdict =
"covered"`` — correct, and byte-identical to what an unreviewed line reports from
the counts alone. One says "there was nothing to review", the other says "nobody
looked": opposite claims about whether the line is clean.

So "no findings" must be reachable from exactly one of the three. A failed read
answering with an empty list would report a broken pipe as a clean review; an
unreviewed line doing the same would report silence as a verdict. Those are one
defect pointed at two causes, which is why they are refused in one place instead
of guarded again at every caller.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from review_service.domain.anchoring import PlacementCounts
from review_service.domain.dismissal import Dismissal
from review_service.domain.finding import ReviewFinding
from review_service.domain.grouping import Grouping
from review_service.domain.reconcile import Coverage


@dataclass(frozen=True)
class ReviewState:
    """A line that HAS been reviewed, and what the review found."""

    coverage: Coverage
    findings: tuple[ReviewFinding, ...] = ()
    grouping: Grouping | None = None
    placement: PlacementCounts | None = None
    #: Marks on this line whose finding this review does not raise (ADR-162) — the
    #: reviewer stopped raising it, or raised it again in other words. READ, never
    #: defaulted on a reviewed line: an empty tuple claims there are none.
    unmatched_dismissals: tuple[Dismissal, ...] = ()


@dataclass(frozen=True)
class StateAnswer:
    """One of the three answers above, built only by the functions below.

    ``state`` and ``unavailable_reason`` are never both meaningful: a reason
    means the read failed, so there is nothing to report about; a state means it
    did not. The constructors enforce that — a frozen dataclass cannot, and a
    caller assembling one by hand is exactly the fourth combination this module
    exists to make unavailable.
    """

    state: ReviewState | None = None
    unavailable_reason: str = ""
    #: On an unavailable answer: whether asking again may answer. True when the read
    #: itself failed (the graph did not answer); False when the answer is about the
    #: DATA — the graph knows no such line, or what is stored cannot be decoded — and
    #: a second ask repeats it. Not on the wire: GetReviewState answers with the reason
    #: either way. The publisher is the reader that acts on it, answering UNAVAILABLE
    #: ("ask again") for the first and FAILED_PRECONDITION for the second (ADR-162).
    transient: bool = False
    _built_here: bool = field(default=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self._built_here:
            raise TypeError(
                "a review-state answer comes from reviewed(), never_reviewed() "
                "or unavailable() — assembling one directly is how a failed "
                "read starts looking like a clean review",
            )

    @property
    def was_reviewed(self) -> bool:
        """Whether a run has happened on this line.

        False for BOTH remaining answers, which is why it is never the whole
        question: pair it with :attr:`unavailable_reason` to tell "nobody
        looked" from "we could not tell".
        """
        return self.state is not None


def reviewed(state: ReviewState) -> StateAnswer:
    """A run happened. An empty ``findings`` here means nothing was raised."""
    return StateAnswer(state=state, _built_here=True)


def never_reviewed() -> StateAnswer:
    """Nobody has reviewed this line. Not a failure, and not a clean bill."""
    return StateAnswer(_built_here=True)


def unavailable(reason: str, *, transient: bool) -> StateAnswer:
    """The state could not be read, and the reader is told why — and whether asking
    again may help. `transient` has no default: "the graph did not answer" and "the
    graph knows no such line" read the same to a person and call for different next
    steps, so every site says which one it is.

    An empty reason is refused rather than accepted: it would render exactly as
    :func:`never_reviewed`, turning a broken read into "nobody has looked at this
    line yet" — a wrong answer no downstream surface could detect, because it is
    a legitimate answer for a different line.
    """
    if not reason.strip():
        raise ValueError(
            "an unavailable state needs a reason — without one it is "
            "indistinguishable from a line nobody has reviewed",
        )
    return StateAnswer(unavailable_reason=reason, transient=transient, _built_here=True)


@dataclass(frozen=True)
class ReviewedLine:
    """One QUEUE row: a line that carries review state, and how it grades.

    ``coverage`` is not optional here, unlike on :class:`StateAnswer`, and the
    asymmetry is the design rather than an oversight. There the absence IS the
    answer ("nobody looked"); here the population is defined by the state
    existing, so an unreviewed line is not a row of blanks — it is not a row.
    A reader who assumes the two agree will read a short queue as "everything is
    clean" instead of "almost nothing was looked at".

    ``by_severity`` keys the EMPTY STRING for an ungraded finding, never
    ``info``: ``info`` is the lowest grade a model can assign, and folding the
    two would bury a finding nobody graded among the trivial ones on a list that
    sorts by grade.
    """

    repo_id: str
    branch: str
    coverage: Coverage
    #: OPEN findings only: a finding a person marked "not an issue" (ADR-162) counts in
    #: ``dismissed_count`` instead. The change's own page leaves a marked finding out of
    #: what blocks merging, and a queue card grading it would disagree with that page.
    finding_count: int
    by_severity: Mapping[str, int]
    #: When the state was last written. Empty when the producer did not record
    #: it — rendered as absence, never as "just now".
    updated_at: str = ""
    dismissed_count: int = 0


@dataclass(frozen=True)
class ReviewedLines:
    """The queue, its denominator, and the one reason it might be neither.

    Two absences live here and they are NOT the same:

        lines == ()          nothing has been reviewed. A fact, and the ordinary
                             state of a fresh install.
        lines_total is None  the denominator could not be counted. The listing
                             and the count are two reads, so this can happen
                             beside a perfectly good listing — and a zero here
                             would claim the project has no branches, which
                             cannot be true while `lines` is non-empty.

    ``unavailable_reason`` is the third: the queue could not be read at all.
    Built only by the functions below, for the same reason :class:`StateAnswer`
    is — an empty listing assembled by hand is how "we could not ask" starts
    looking like "nothing needs review".
    """

    lines: tuple[ReviewedLine, ...] = ()
    lines_total: int | None = None
    unavailable_reason: str = ""
    _built_here: bool = field(default=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not self._built_here:
            raise TypeError(
                "a review queue comes from listed() or unlistable() — "
                "assembling one directly is how a failed read starts looking "
                "like a project with nothing to review",
            )


def listed(
    lines: tuple[ReviewedLine, ...], lines_total: int | None,
) -> ReviewedLines:
    """The queue was read. An empty tuple here means nothing has been reviewed."""
    return ReviewedLines(
        lines=lines, lines_total=lines_total, _built_here=True,
    )


def unlistable(reason: str) -> ReviewedLines:
    """The queue could not be read, and the reader is told why.

    An empty reason is refused: it would render exactly as an empty queue, which
    says the opposite thing.
    """
    if not reason:
        raise ValueError(
            "an unreadable queue must carry its reason — without one it renders "
            "as 'nothing has been reviewed', which is the opposite claim",
        )
    return ReviewedLines(unavailable_reason=reason, _built_here=True)
