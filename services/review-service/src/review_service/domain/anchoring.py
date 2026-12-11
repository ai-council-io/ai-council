"""Placing a model's quoted fragment on lines (block B4, stages 1 and 3).

The model does not name a line — it QUOTES code, and the code derives the line
from the quote. That is the whole difference from the two places this project
already turns text into a position (`parse-precommit-output.ts` and
`external_findings.py`): there the TOOL prints the number, here nobody does.

Four stages in falling order of reliability. Stages 1 and 3 need only the diff,
so they serve every review source; stage 2 (search the whole file) needs a tree
and is deferred; stage 4 (ask the model) is last on purpose — asked naively, a
model handed the wrong file's diff returns something SIMILAR, and the finding
then "looks anchored while pointing at an unrelated line".

::

    1  the hunks of the file the finding claims
    2  the whole file                              deferred
    3  the hunks of every OTHER file in the run
    4  the model                                   not built here

**A fragment that could not be placed is a THIRD STATE**, never an absent
finding. Dropping it loses a real finding; pinning it to the first line is a lie.
It travels with a CAUSE, and the causes mean opposite things about the finding —
which is why one shared "unplaced" would misinform the reader about half of them.

The cause field exists in the first version deliberately: adding it later means
re-interpreting every past run that did not record one.

A placed fragment also carries its EXCERPT — the new-side lines of the hunk it was
found in, around the quote (:mod:`review_service.domain.excerpt`). Cut here because
this is the one moment the code knows which lines a finding is about.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

# `Unplaceable` LIVES in `finding`, not here, and is re-exported so every
# existing importer keeps working. It describes why a FINDING has no place —
# finding-domain vocabulary — and the second-pass filter must read it off the
# finding itself. `anchoring` already imports `finding`, so defining it here
# and importing it there would be a cycle.
from review_service.domain.excerpt import Excerpt, NewSideLine, cut_excerpt
from review_service.domain.finding import Place, Unplaceable

#: Diff markers a quoted fragment may or may not carry. The model quotes code,
#: not a diff, so both spellings are the same fragment.
_MARKERS = "+-"


@dataclass(frozen=True)
class Hunk:
    """One hunk of one file's diff.

    ``lines`` are raw diff lines — a leading ``+``, ``-`` or space. ``new_start``
    is the line number the hunk's first NEW-side line has in the new file, so a
    removed line consumes no number.
    """

    file_path: str
    new_start: int
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Anchor:
    """Where to look, or why nobody could say. Exactly one of the two is set.

    ``excerpt`` travels with a ``place`` and never without one: the code a finding was
    placed on. It is ``None`` on an unplaced anchor, and on a placed one only when the
    hunk could not supply the quoted lines — which placement makes unreachable.
    """

    place: Place | None = None
    unplaceable: Unplaceable | None = None
    excerpt: Excerpt | None = None


@dataclass(frozen=True)
class PlacementCounts:
    """What the report prints beside the findings.

    ``placed_share`` is ``None`` over an empty denominator: a share of nothing is
    not a small number, and a zero there reads as "nothing could be placed".
    """

    placed: int
    unplaced: int
    by_cause: dict[Unplaceable, int]

    @property
    def placed_share(self) -> float | None:
        total = self.placed + self.unplaced
        if total == 0:
            return None
        return self.placed / total


def _normalise(line: str) -> str:
    """One spelling for one line: no diff marker, no indentation."""
    return line.lstrip(_MARKERS).strip()


def _new_side_rows(hunk: Hunk) -> list[tuple[int, str]]:
    """(line number in the new file, RAW diff line) for lines that EXIST there.

    The one rule for which lines the new file has, shared by placement and by the
    excerpt so the two can never number a line differently. A removed line is not
    there; neither is a ``\\ No newline at end of file`` note, which sits on neither
    side of a change — counted, it would move every line after it by one.
    """
    rows: list[tuple[int, str]] = []
    number = hunk.new_start
    for raw in hunk.lines:
        if raw.startswith(("-", "\\")):
            continue
        rows.append((number, raw))
        number += 1
    return rows


def _new_side(hunk: Hunk) -> list[tuple[int, str]]:
    """(line number in the new file, normalised text) for lines that EXIST there."""
    return [(number, _normalise(raw)) for number, raw in _new_side_rows(hunk)]


def _new_side_lines(hunk: Hunk) -> list[NewSideLine]:
    """The same lines as a reader sees them: the diff marker off, the code intact.

    Exactly ONE marker character is removed. The code after it may itself begin with
    ``+`` or ``-`` (``-1``, ``++i``), and stripping more would change the code shown. A
    context line whose leading space was lost in transit arrives empty and stays empty.
    """
    return [
        NewSideLine(
            number=number,
            text=(raw[1:] if raw[:1] in ("+", " ") else raw).removesuffix("\r"),
            added=raw.startswith("+"),
        )
        for number, raw in _new_side_rows(hunk)
    ]


def _placed(hunk: Hunk, line: int, length: int) -> Anchor:
    """A place, and the code of the hunk it was found in."""
    return Anchor(
        place=Place(file_path=hunk.file_path, line=line),
        excerpt=cut_excerpt(_new_side_lines(hunk), first_line=line, length=length),
    )


def _removed_side(hunk: Hunk) -> list[str]:
    return [_normalise(raw) for raw in hunk.lines if raw.startswith("-")]


def _find(rows: Sequence[tuple[int, str]], wanted: Sequence[str]) -> int | None:
    """Line number of the first row of a contiguous match, or ``None``."""
    if not wanted:
        return None
    texts = [text for _, text in rows]
    for start in range(len(texts) - len(wanted) + 1):
        if texts[start : start + len(wanted)] == list(wanted):
            return rows[start][0]
    return None


def anchor_fragment(
    fragment: str, *, hunks: Sequence[Hunk], claimed_file: str,
) -> Anchor:
    """Place ``fragment``, or say why it cannot be placed.

    Stage 1 (the claimed file) is tried before stage 3 (every other file), and
    the order is load-bearing rather than tidy: template code legitimately
    appears in several files, so a search over everything at once would resolve
    the commonest case arbitrarily — exactly the case stage 3 exists for.

    Stage 3 refuses on TWO or more matches as well as on none. Picking one swaps
    a wrong position for a different wrong position, and nothing downstream can
    tell that happened.

    A claimed file that was never supplied does NOT short-circuit the search:
    stage 3 can still find the fragment's real home, and relocating it is a
    better answer than refusing. ``FILE_NOT_SUPPLIED`` is the cause only when
    nothing was found anywhere — i.e. when the finding really was not checked.
    """
    wanted = [_normalise(line) for line in fragment.splitlines() if _normalise(line)]
    claimed = [h for h in hunks if h.file_path == claimed_file]

    for hunk in claimed:
        line = _find(_new_side(hunk), wanted)
        if line is not None:
            return _placed(hunk, line, len(wanted))

    elsewhere = [
        (hunk, line)
        for hunk in hunks
        if hunk.file_path != claimed_file
        for line in (_find(_new_side(hunk), wanted),)
        if line is not None
    ]
    if len(elsewhere) == 1:
        hunk, line = elsewhere[0]
        return _placed(hunk, line, len(wanted))
    if len(elsewhere) > 1:
        return Anchor(unplaceable=Unplaceable.AMBIGUOUS)

    if any(_find_removed(hunk, wanted) for hunk in hunks):
        return Anchor(unplaceable=Unplaceable.ONLY_REMOVED)
    # Last, not first: a claimed file nobody supplied still lets stage 3 find the
    # fragment's real home, and relocating it is a better answer than refusing.
    # "Not supplied" is the cause only when the search found nothing anywhere.
    if not claimed:
        return Anchor(unplaceable=Unplaceable.FILE_NOT_SUPPLIED)
    return Anchor(unplaceable=Unplaceable.NOT_IN_DIFF)


def appears_in_change(text: str, hunks: Sequence[Hunk]) -> bool:
    """Whether ``text`` occurs anywhere in this change, either side.

    A DIFFERENT question from :func:`anchor_fragment`, and named apart rather
    than expressed through it. That one asks WHERE a fragment is and refuses the
    cases where an answer would be arbitrary — two files match, the line was
    removed. Those refusals are correct for placing a finding and wrong here: a
    line present in two files is still present, and a removed line is still part
    of the change.

    Reading a placement outcome as presence would also depend on an accident —
    ``anchor_fragment("", claimed_file="")`` returns ``FILE_NOT_SUPPLIED`` for
    "found nothing", which is true only because the claimed list is empty. The
    next reader would have to derive that, and would eventually derive it wrong.

    Both questions share `_normalise` and both sides, so there is still exactly
    one rule for what counts as the same line.

    Its use is the second pass's grounding check: a refutation must quote the
    line that refutes, and a quote that is not in the change is an assertion.
    Failing that check KEEPS the finding, which is the safe direction — the pass
    removes review comments, so every mistake it makes is a defect that ships.
    """
    wanted = [_normalise(line) for line in text.splitlines() if _normalise(line)]
    if not wanted:
        return False
    return any(
        _find(_new_side(hunk), wanted) is not None or _find_removed(hunk, wanted)
        for hunk in hunks
    )


def _find_removed(hunk: Hunk, wanted: Sequence[str]) -> bool:
    removed = _removed_side(hunk)
    if not wanted or len(wanted) > len(removed):
        return False
    return any(
        removed[start : start + len(wanted)] == list(wanted)
        for start in range(len(removed) - len(wanted) + 1)
    )


def placement_counts(anchors: Iterable[Anchor]) -> PlacementCounts:
    """Placed against unplaced, with the causes kept APART.

    A single "2 unplaced" hides that one finding is probably wrong and the other
    probably right — which is the entire reason the causes are named.
    """
    placed = 0
    by_cause: dict[Unplaceable, int] = {}
    for anchor in anchors:
        if anchor.place is not None:
            placed += 1
        elif anchor.unplaceable is not None:
            by_cause[anchor.unplaceable] = by_cause.get(anchor.unplaceable, 0) + 1
    return PlacementCounts(placed=placed, unplaced=sum(by_cause.values()), by_cause=by_cause)
