"""Where an appended correction landed, and whether search can see it there.

A correction to a knowledge entry is almost never a rewrite. It is a section appended to
the end — that is how this project works, and it is what the durable-log shape of a
knowledge body encourages. The cost of that habit is structural rather than stylistic:

* the embedded text of an entry is ``title | type | body`` capped at
  ``max_chars_for(ARCHITECTURE_INSIGHTS)`` characters, so prose past that cap is not part
  of what any vector query matches against;
* the claim being corrected usually sits in the head, inside the cap, fully indexed.

So the entry stays retrievable by the statement that was withdrawn and is NOT retrievable
by the withdrawal.

Measured on this base 2026-08-24, and deliberately across three detector settings, because
the population here is defined by a string detector and this base discusses supersession as a
SUBJECT (so a loose detector fires on entries that correct nothing):

    strict   `## Correction` / `## Retraction` headings      n= 33   94 % past the window
    middle   + retracted / withdrawn / «снимаю»              n= 57   89 %
    wide     + supersede + was wrong (the list below)        n=202   81 %

The verdict does not move across a sixfold change in population size: no reasonable setting puts
it under 80 %. The median first occurrence does move (2 185 wide, 4 681 strict) and moves AWAY
from the window in every direction, never toward it. The wide setting is this module's list;
sessions 0d and 6b ran the three independently.

The first published form of this table (82-94 %, n=279 wide) counted 583 soft-deleted entries as
live: it filtered on a `deleted` property that no entry in this base has, so the guard passed
everything. `deleted_at IS NULL` is the filter. Recorded rather than silently replaced, because
the correction moved the population by a third and the verdict not at all — which is the useful
half of the finding.

Identifiers are a partial exception — ``subject_terms`` stamps them from the WHOLE body, so
a correction that names a symbol is reachable by that symbol. Prose is not, and a
withdrawal is prose.

The intervention this module feeds is a hint to the AUTHOR at write time, not to a searcher
at read time, and that choice is measured rather than assumed: on this base a hint offered
to an author is acted on, while a hint offered to a searcher was taken 4 times in 25.

## On the word list being a heuristic

It is one, and the asymmetry is why that is acceptable: a false positive costs one advisory
line to an author who is right there and can ignore it; a false negative costs exactly the
status quo. So the list leans inclusive. It is deliberately bilingual — sessions here write
in Russian and English interchangeably, and a single-language list would silently exempt
half the corrections from the check.

## The share under the rule this module actually applies

The table above was computed before the line-opening requirement existed, so it counts words
used in passing. Re-measured 2026-08-24 with the SHIPPED rule — a marker that opens its own
line — over the 1 484 live entries (`deleted_at`, `archived_at` and `provisional_until` all
NULL; no type excluded):

    carry a DECORATED correction marker           57
    …and it sits past the indexed window          49   (86 %), median offset 4 740

So the full picture, five settings, population varying sixfold:

    setting                                    n     past window   median
    `## Correction` headings only             33        94 %        4 681
    + retracted / withdrawn / «снимаю»        57        89 %        3 771
    every marker, anywhere in a sentence     202        81 %        2 185
    marker opening a line (refuted, see below) 86       85 %        4 003
    marker DECORATED — the shipped rule       57        86 %        4 740

**81-94 % across a sixfold change in what counts as a correction**, and the median moves further
OUT as the rule tightens — against the entry, in favour of the argument. That agreement is the
reason to trust the share at all; no single setting would have earned it.

**The measured share is about corrections that NAME themselves.** Session a4 raised the
obvious objection — that this may measure where the word "correction" sits rather than where
corrections sit — and supplied a negative control: two entries they had banner-corrected that
day, neither of which opens with the word. Run against those bodies, the detector fires on
both, at offsets 200 and 214, on `not a result` / `superseded` and `correction` / `retract`.
So the objection does not hit these two, but its point stands exactly one step further out:
`READ FIRST` alone does not match, and a correction that announces itself only that way is
invisible to the count.

Banner phrases are deliberately NOT in the list, and the reason is MEASURED rather than
argued. The first version of this paragraph claimed a banner sits at the head "by
construction"; a4 refuted that — a banner is a STYLE, not a position, and their own first
repair was appended at byte 5 395 and only lifted to the head an hour later. They named the
negative input, and it came back non-empty:

    entries carrying a banner phrase or glyph          53
    banner past the window                             43
    …and no recognised marker anywhere in the body     32

Read further, those 32 decide the question the other way. Every one of them is reached by the
`⚠` glyph and NOT ONE by an imperative phrase (`READ FIRST`, `STATE OF THIS ENTRY`, `read
before the body`) — so the phrases add nothing measurable. And the glyph, read in place, does
not mean a correction in this base: it introduces legacy table names, a scope caveat, an
"ОБНОВЛЕНО <date>" note. Adding it would fire this hint on documentation.

That cost is not one advisory line. An author who is warned about things that are not
corrections stops reading the warning — precision here buys the mechanism's credibility, which
is the only thing that makes the advisory work at all.
"""
from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Final, NamedTuple

__all__ = [
    "CORRECTION_MARKERS",
    "CorrectionPlacement",
    "placement_of_new_correction",
]

#: Phrases that, in a section APPENDED to an existing body, mean the author is walking
#: something back. Matched case-insensitively on word boundaries.
CORRECTION_MARKERS: Final[tuple[str, ...]] = (
    # English
    "retracted",
    "retraction",
    "retract",
    "superseded",
    "supersedes",
    "withdrawn",
    "was wrong",
    "were wrong",
    "this is wrong",
    "turned out to be wrong",
    "not a result",
    "no longer holds",
    "does not hold",
    "does not reproduce",
    "mistaken",
    "correction",
    "corrected",
    # Russian
    "снято",
    "снимаю",
    "отозвано",
    "отзываю",
    "опровергнут",
    "опровергается",
    "поправка",
    "ретракция",
    "неверно",
    "оказалось неверн",
    "не воспроизводится",
)

#: A marker only counts where it OPENS A LINE — optionally behind markdown decoration
#: (`#`, `>`, `*`, `-`, `**`, a list marker). An author announcing a correction gives it a
#: line; an author writing "mistaken for a bug" in the middle of a sentence is not correcting
#: anything.
#:
#: Measured on this base 2026-08-24, over the 202 live entries whose first marker sits past
#: the indexed window:
#:
#:     first marker OPENS a line            16   ( 8 %)
#:     first marker sits mid-sentence      140   (69 %)
#:
#: Read in place, the mid-sentence ones are overwhelmingly not corrections at all —
#: "mistaken for a bug", "superseded for single-operator use",
#: "неверное — удалять, а не патчить". A loose rule would have fired this advisory on those, and precision here is not
#: a nicety: an author warned about things that are not corrections stops reading the warning,
#: and the mechanism's whole value is that it is read. Same trade as `must_mention` in the
#: recall trigger — a plausible wrong line costs trust in every line after it, a missed one
#: costs a single unflagged entry. Both were settled toward silence.
#:
#: Found because a4 reported the first live false positive on a non-author and named the
#: right question: which is dearer, these false positives or the misses a narrowing causes.
#: They also named the cost: a correction written mid-sentence ("what is written above is
#: wrong") is now missed. That is a deliberate trade, not an oversight.
#: A bare line start is NOT enough, and a live probe proved it: bodies in this base are hard
#: wrapped at about 95 characters, so any word at all can begin a line. The probe appended
#: "…the empty result here was\nmistaken for a bug once…" — ordinary prose, no announcement —
#: and a rule keyed on `\n` fired on it, because the wrap happened to fall before the word.
#:
#: What an author actually does when announcing a correction is DECORATE it: a heading, a
#: blockquote, bold, a list marker. All three banner corrections read out of this base carry
#: one (`## Correction`, `**Поправка 2026-08-19:**`, `> **READ FIRST — …`). Decoration
#: survives re-wrapping; a newline does not.
_LINE_OPENER: Final = r"(?:^|\n)[ \t]*(?:[>#]+|[*\-+]\s|\d+\.\s|\*\*|__)[ \t>#*_]*"

#: The marker itself is group 1, so the reported offset points at the word an author can
#: search for — not at the newline in front of its heading.
_MARKER_RE: Final = re.compile(
    _LINE_OPENER + r"(" + "|".join(re.escape(m) for m in CORRECTION_MARKERS) + r")",
    re.IGNORECASE,
)


class CorrectionPlacement(NamedTuple):
    """A correction that landed where search cannot see it.

    ``at`` is the character offset of the first marker in the NEW body — the number an
    author can act on directly, because it says how far down the reader would have to get.
    ``markers`` names what triggered the verdict, so the author can see the heuristic's
    reasoning instead of being asked to trust it.
    """

    at: int
    indexed_through: int
    markers: tuple[str, ...]
    #: Tokens the TITLE asserts that this edit's CHANGED REGION also carries, and that did not
    #: enter the title with this same edit. Named for what is observed, not for what it might
    #: mean: rewriting a statement is not withdrawing it, and nothing here can tell the two
    #: apart. The earlier name — `title_at_risk` — carried the verdict inside the field, and a
    #: renderer written from it duly stated the verdict as fact.
    title_tokens_in_changed_region: tuple[str, ...] = ()


class _Region(NamedTuple):
    """One region this edit changed: the lines it replaced in ``old`` and wrote in ``new``."""

    old: tuple[int, int]
    new: tuple[int, int]


def _line_offsets(lines: list[str]) -> list[int]:
    offsets, running = [], 0
    for line in lines:
        offsets.append(running)
        running += len(line)
    offsets.append(running)
    return offsets


def _changed_regions(old: str, new: str) -> list[_Region]:
    """Every region of ``new`` this edit produced, paired with the region of ``old`` it replaced.

    Line-level `SequenceMatcher`, which returns the changed regions as a LIST. A single
    common-prefix / common-suffix pair cannot: it yields one region running from the first
    change to the last, and for a scattered edit that is almost the whole body.

    Session a4's case, on a 33 KB entry: banner into the head, a flag beside a claim at
    ~1 400, another at ~5 900, another at ~9 500, one by a table at ~20 000, and a new
    section at the end. Under one prefix/suffix the changed region is thirty kilobytes,
    inside which sit six corrections the same author wrote an hour earlier and was already
    told about. Multi-segment gives six small regions plus the appended one, and only the
    last carries a marker outside the window.

    That is the same principle the two-sided diff was for — an author is charged only for
    what THEY wrote this time — applied to scattered edits instead of to a typo. a4 asked
    for the frequency of scattered edits to be measured before paying for them; the
    measurement is not needed, because this implementation is not more expensive than the
    hand-rolled prefix/suffix it replaces. Lines, not characters: bodies here are markdown,
    a line is the unit an author edits, and character-level matching on a 33 KB body is
    quadratic for no gain.

    The replaced half is kept because a REWRITTEN line is not all new: renaming «## Поправка …»
    rewrites the line and keeps the word — see `_markers_added`.
    """
    old_lines, new_lines = old.splitlines(keepends=True), new.splitlines(keepends=True)
    old_at, new_at = _line_offsets(old_lines), _line_offsets(new_lines)
    return [
        _Region(old=(old_at[i1], old_at[i2]), new=(new_at[j1], new_at[j2]))
        for tag, i1, i2, j1, j2 in SequenceMatcher(
            a=old_lines, b=new_lines, autojunk=False,
        ).get_opcodes()
        if tag in ("replace", "insert") and j2 > j1
    ]


def _markers_added(old: str, new: str, regions: list[_Region]) -> list[re.Match[str]]:
    """The markers this edit WROTE: those in a changed region of ``new`` beyond what the lines it
    replaced already carried, counted word by word.

    A changed region is whole lines, so an edit that rewrites a line rewrites every word on it.
    Renaming «## Поправка 2026-11-10: списки» to «## Поправка 2026-11-10: что осталось» keeps
    the correction it had and adds none; charging the kept word made the advisory tell an author
    to do what the edit had just done (four replacements of ten, the first real use of in-place
    replacement, 2026-11-12). Compared by count, not by presence: a block that held one
    «Поправка» and now holds two added one, and that one — the later — is reported.

    What this does NOT see: a correction reworded with ANOTHER marker («Correction» →
    «Corrected») counts as added, because the words differ.
    """
    before = list(_MARKER_RE.finditer(old))
    after = list(_MARKER_RE.finditer(new))
    added: list[re.Match[str]] = []
    for region in regions:
        held = Counter(
            m.group(1).lower() for m in before if region.old[0] <= m.start(1) < region.old[1]
        )
        for m in after:
            if not region.new[0] <= m.start(1) < region.new[1]:
                continue
            word = m.group(1).lower()
            if held[word]:
                held[word] -= 1
            else:
                added.append(m)
    return added


#: NUMBERS only — three or more characters, or any number carrying a percent sign.
#:
#: Identifiers were in this rule and are deliberately out. In an entry ABOUT a mechanism the
#: identifiers are its SUBJECT: they belong in the title, in the body, and in any correction,
#: because the whole entry is about them. "Present in both" therefore matches them always, and
#: session f2 got three tokens named where one was meant — `list_knowledge`, `name_match`, `410`
#: — of which only the number was withdrawn. A number in a title is an ASSERTION, and repeating
#: it in a correction really does mean it is being revised.
#:
#: Checked against the three real cases of one night: 326, 15.3 %, 410 — every one a number,
#: no identifier among them.
#:
#: The miss this accepts, named by f2 rather than discovered later: a retraction that withdraws
#: a NAME ("it is not `_within_budget` that does this but another call") is not flagged. None
#: occurred in two nights, and the corpus was not swept for one.
#:
#: Short numbers are excluded because a date shreds into them — `2026-08-24` yields `08` and
#: `24`, which collide with everything — and a four-digit year is excluded outright: every entry
#: here is dated, so `2026` on both sides carries no signal. Found by the control test written
#: for exactly that, which failed on the date before the rule was narrowed.
_TITLE_TOKEN: Final = re.compile(r"\b\d[\d.,]{2,}\s?%?|\b\d[\d.,]*\s?%")
_YEAR: Final = re.compile(r"^(?:19|20)\d\d$")

#: Everything a number may be glued to and still be part of ONE name: more digits, the dots and
#: commas inside a version, and the separators identifiers use.
_NAME_RUN: Final = re.compile(r"[0-9.,_-]*$")


def _belongs_to_a_name(text: str, start: int) -> bool:
    """Is the number at *start* part of an identifier rather than a claim?

    **A number inside a NAME is not an assertion** — the requirement session a4 arrived at
    after this check fired on their own correction. Their title read

        [BLOCKER LIFTED 2026-08-24] AM-11.2 stops one line short: the proto could not carry …

    and the advisory answered that the title "still asserts 11.2". It asserts nothing of the
    sort: `11.2` is the roadmap item's name, the withdrawn claim was about the proto, and the
    identifier is stable BY NATURE — it stands in the old title and the new one alike, so
    `still_standing` can never filter it. For an entry named after a roadmap item, every
    correction that mentions that item would fire, forever.

    The reach was measured rather than reasoned: `AM-11.2`, `ADR-063`, `AF-158`, `AM-9.2`,
    `AM-1.6.c-4`, `T-WD-001`, `ADR-081` — nearly every roadmap item, ADR and tracker entry in
    this repository, since three digits is the ordinary width.

    **Two obvious discriminators were proposed and both died on a measured input**, which is
    why this one walks the text instead of matching a prefix:

        v1.2.3     the match starts at `2.3`, after a DOT — no `<letters>-` prefix in sight,
                   yet plainly a version. Kills "a letter-dash prefix marks a name".
        AM_11.2    silent already: `_` is a word character, so `\b` never opens before the
                   digit. Kills "a separator before the number marks a name" — and with it
                   `foo_123` and `test_l1_python_456`, the shape this repository has by the
                   thousand, which were never in scope to begin with.

    So: step left over anything a name may contain, and look at what stopped you. A letter
    means the digits are somebody's name; whitespace, punctuation or the start of the string
    mean they are a measurement.
    """
    left = text[:start]
    run = _NAME_RUN.search(left)
    head = left[: len(left) - len(run.group(0))] if run else left
    return bool(head) and head[-1].isalpha()


def _assertion_tokens(text: str) -> list[str]:
    """Normalised numbers *text* ASSERTS — names excluded (see :func:`_belongs_to_a_name`).

    A LIST, in order of appearance and deduplicated: the caller reads the title's tokens into
    the notice it prints, so a set would make the sentence an author reads come out in a
    different order on every run. Membership tests wrap it in `set(...)` where they need to.
    """
    seen: dict[str, None] = {}
    for m in _TITLE_TOKEN.finditer(text or ""):
        if _belongs_to_a_name(text, m.start()):
            continue
        token = _normalise(m.group(0))
        if token:
            seen.setdefault(token, None)
    return list(seen)


def _title_tokens_the_edit_rewrote(
    title: str, edited: str, old_title: str = "",
) -> tuple[str, ...]:
    """Tokens the title asserts that this correction also mentions.

    A body is corrected by APPENDING, which is one cheap call. A title is corrected by
    REPLACING it, which costs the author a fresh formulation of the subject — and at the
    moment of withdrawing a claim they know the old title is wrong without yet knowing the
    new one. So the title keeps the withdrawn claim, and the title is the only field
    `list_knowledge` filters on.

    Observed three times in one night, each on an author who had just withdrawn the number
    themselves: 326, 15.3 %, and a size figure. Every one was a NUMBER carried in the title
    and re-mentioned in the correction, which is why this checks mechanically rather than
    merely asking. (f2 proposed asking; the mechanical half costs nothing extra and hits the
    three real cases.)
    """
    if not title or not edited:
        return ()
    in_edit = set(_assertion_tokens(edited))
    # A number the author put into the title IN THIS EDIT is the replacement, not the claim
    # being withdrawn. Only a number that SURVIVED the edit can still be a standing claim.
    #
    # Session f2 walked into the false positive: they corrected a body's figures to 0.527/0.941,
    # retracted 0.247/0.801 in an appended section that also names the new pair, and updated the
    # title in the same write. The check found the title's numbers inside the changed region and
    # advised replacing the title — which would have put the WITHDRAWN numbers back. A guard
    # against title/body disagreement was, in that case, the thing creating it.
    #
    # f2 proposed a sharper discriminator — look for the title's numbers inside the RETRACTED
    # text specifically — and it is not computable here: the mechanism sees one changed region
    # and cannot tell which half is the withdrawal and which the replacement. "Did this edit put
    # the number there?" is computable from the two titles, and separates the same cases.
    was_in_title = set(_assertion_tokens(old_title))
    still_standing = was_in_title if old_title and old_title != title else None

    out: dict[str, None] = {}
    for t in _assertion_tokens(title):
        if not t or _YEAR.match(t) or t not in in_edit:
            continue
        if still_standing is not None and t not in still_standing:
            continue
        out.setdefault(t, None)
    return tuple(out)


def _normalise(token: str) -> str:
    r"""Drop the sentence punctuation the digit class swallows.

    `[\d.,]` cannot tell a decimal point from a full stop, so `410.` at the end of a sentence
    and `411,` in a list arrive with their punctuation attached — and then `410` in a title
    never matches `410.` in the correction that withdraws it. Found by the test written for
    f2's real case, which is exactly that sentence.
    """
    return token.strip().rstrip(".,")


def placement_of_new_correction(
    old_content: str | None,
    new_content: str | None,
    *,
    indexed_through: int,
    title: str = "",
    old_title: str = "",
) -> CorrectionPlacement | None:
    """Report a correction THIS EDIT put past ``indexed_through``, or ``None``.

    Covers every write path, because the harm does not care which one was used. The first
    version fired only on a pure append and said so in its docstring — "a rewrite is exempt,
    an author replacing the body has the head in their hands already". Session a4 walked
    straight through the hole within the hour: they rewrote a 33 KB entry twice with
    ``content=``, adding correction text at the bottom both times, and got nothing.

        append  + correction at the end   -> warned
        content= + correction at the end  -> silent, with an identical body

    Worse than a miss: an author who has once seen the advisory on an append can reasonably
    conclude a rewrite is the tidier way to work, and so move to the unchecked path exactly
    when the edit is large.

    What is judged is the CHANGED REGION, not the whole body and not the appended tail:

        appended a correction                 -> region is the tail, marker outside -> warn
        rewrote, hoisting the banner to top   -> region is at the top, inside window -> silent
        fixed a typo above an old correction  -> region is the typo, no marker -> silent
        appended a SECOND correction below one already outside -> region is the tail -> warn

    The last line is why this is not a4's own proposal (compare the FIRST marker's offset
    before and after, warn only if it worsened): under that rule a second invisible
    correction added below an existing one moves no first-marker and passes in silence, and
    that is precisely the case this exists for.
    """
    old = old_content or ""
    new = new_content or ""
    if not new or old == new:
        return None

    regions = _changed_regions(old, new)
    if not regions:
        return None

    # Searched in the WHOLE body so a marker's decoration is read with the context it was
    # written in, then restricted to what this edit produced.
    in_edit = _markers_added(old, new, regions)
    # If this edit ALSO put a correction inside the window, say nothing.
    #
    # Without this the mechanism contradicts its own advice. The advisory says "Mark it where
    # it stands, or put the correction at the top" — and an author who does BOTH, which is the
    # thorough repair, gets warned for the flags they placed beside the claims deep in the
    # body. What matters for findability is whether the head announces that something changed;
    # once it does, a flag at character 9 500 is the other half of the same repair, not a
    # defect. Found by the test written for a4's scattered-repair case, which fired on the
    # repair itself.
    if any(m.start(1) <= indexed_through for m in in_edit):
        return None

    # And say nothing when the indexed head ALREADY carries one, whoever put it there.
    #
    # The check above asks "did THIS edit put a marker in the window". The reader's question
    # is "will someone who finds this entry meet a retraction", and a banner placed by an
    # EARLIER edit answers it just as well. Session a4 hit the gap within the hour: they
    # hoisted a state banner into the first ~340 characters in one edit, appended a correction
    # in the next, and were told their words "are not in what any query matches" — while the
    # head they had just written said exactly that.
    #
    # A false alarm here costs more than a miss elsewhere: an author who stops believing the
    # advisory stops placing the banner at all, and the mechanism's only real output is the
    # author's attention.
    if any(m.start(1) <= indexed_through for m in _MARKER_RE.finditer(new[: indexed_through + 1])):
        return None

    match = next((m for m in in_edit if m.start(1) > indexed_through), None)
    if match is None:
        return None

    # Deduplicated, lowercased, order of first appearance, and only from the changed spans:
    # the author reads this, and the same marker repeated four times says nothing the first
    # one did not.
    seen: dict[str, None] = {}
    for m in in_edit:
        seen.setdefault(m.group(1).lower(), None)
    edited = "".join(new[start:end] for start, end in (r.new for r in regions))
    return CorrectionPlacement(
        at=match.start(1),
        indexed_through=indexed_through,
        markers=tuple(seen),
        title_tokens_in_changed_region=_title_tokens_the_edit_rewrote(title, edited, old_title),
    )
