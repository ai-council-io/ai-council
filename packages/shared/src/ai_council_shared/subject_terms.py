"""The identifiers a reader would search for to find an entry — derived from its body.

## The problem this exists for

Measured on this project 2026-08-23, over 1553 live knowledge entries: **a title carries one of
its body's most distinctive identifiers about 15% of the time.** `instability` and `abstractness`
occur in ZERO of 1046 titles, after four sessions spent a day on the metrics those two words name.

Titles state the CONCLUSION ("Absence is collapsed at the last hop") and the lexical index reads
titles, so an agent searching for the SUBJECT finds nothing — which is the owner's own framing of
the memory problem: *the model does not even know the implementation exists.*

Restoring entry bodies to the vector index did not move it (see
`knowledge/decision/8bc7672c38a042d5ac5c270644c54998`: the top-5 hit rate on 120 blind intents was
1 of 120 before the repair and 1 of 120 after). Nothing downstream of the writing fixes this.

## Why the most FREQUENT identifier, and why identifiers only

Both halves were measured against a shuffle control — the same rule applied to title/body pairs
that were deliberately mismatched. A rule that measures the PAIRING collapses under a shuffle; a
rule that merely measures the shared vocabulary does not:

    composition          rule                       real    shuffled   separation
    every word           most frequent in corpus    32.4 %    31.4 %        1.0
    every word           one of 5 corpus-rarest     12.4 %     0.1 %       12.3
    identifiers only     most frequent in body      15.3 %     0.3 %       15.1   <- this
    identifiers only     one of 5 corpus-rarest      7.0 %     0.1 %        7.0

The first row is what "most frequent" becomes over ordinary words: `project` and `entry` are
frequent in every body and are the subject of none, so shuffled pairs score the same.
:data:`_IDENTIFIER` admits only `snake_case`, `camelCase` and decision tags, which excludes bare
words by shape rather than by a list — and a list is what this project forbids, because a
maintained vocabulary drifts and cannot cross a second language.

The corpus-rarity rule scores better under one composition and worse under this one. It is not
used here for a reason that matters more than the separation: rarity needs document frequency over
every body in the base, which cannot be computed while one entry is being written. This rule needs
nothing but the entry itself.

## The shipped composition, measured — and the third axis nobody had named

Re-measured by session f2 on 1555 live entries after the shapes below were widened, because a
shipped rule that differs from the measured one has no number attached to it:

    composition                      limit   real   shuffled   sep    silent
    identifiers, no PascalCase           1  10.4 %     0.0 %   10.4    2.8 %
    identifiers, no PascalCase           3  16.3 %     0.1 %   16.1    2.8 %
    THIS FILE (+Pascal +acronym)         1  15.4 %     0.2 %   15.2    1.0 %
    THIS FILE (+Pascal +acronym)         3  24.1 %     0.1 %   24.0    1.0 %

At the shipped `DEFAULT_LIMIT` the separation is 24.0, the widest measured on this question, and
the rule falls silent three times less often. 134 of 1555 entries (8.6 %) are reached only by the
PascalCase and acronym branches.

**The MATCHER is a fourth axis, and the first table drawn of it was half wrong — instructively.**
That table appeared to show the winner changing sides under a stemmed matcher (this rule collapsing
to 4.5 while corpus-rarity won at 13.8). Two of its cells were invalid: the stemmed matcher split
the TITLE into tokens while leaving the TERM whole, so a COMPOUND identifier could not match even
when the title contained it verbatim —

    term `avg_lcom`  vs  title "avg_lcom is never zero" -> {avg, lcom} ∩ {avg_lcom, avg_lco} = ∅

Made symmetric, that cell goes from 4.5 to 31.4. Strictness measured properly — the same
vocabulary on both sides, matching on word boundaries instead of substrings — costs 0.3 points and
changes no ordering:

    composition        rule     | substring | word-boundary
    every word         frequent |    1.2    |     -0.2
    every word         rare     |   10.2    |      9.3
    THIS FILE          frequent |   15.2    |     14.9
    THIS FILE          rare     |    7.7    |      7.5

So the requirement is not "re-choose the rule whenever the matching changes". It is that **the
matcher must be SYMMETRIC with the composition**. An asymmetric one is not stricter — it is blind
to a whole class of terms, and nothing in its output says so: the shuffle control honestly
collapses, the separation is honestly small, and the whole thing looks like a careful negative
result. A blind instrument and a real negative are indistinguishable from the numbers alone.

:func:`title_carries_subject` matches by substring against the same identifier vocabulary it
reports, which is symmetric, and there this rule leads with room to spare.

Anyone quoting a cell of any of these tables must name FOUR things — composition, rule, matcher,
strictness. Three sessions spent a day discovering that naming fewer is how one instrument becomes
three under one name.

## Shapes this deliberately still misses, named rather than left to be found

    parseHTML, toJSON, getID    camelCase ending in an acronym — the branch needs a lowercase
                                letter after every capital, so a trailing run of capitals cuts it
    L9, L2, L3                  a layer name: one capital and a digit
    gRPC                        lowercase, then two capitals

Left unfixed, and measured rather than argued. Session f2 ran both candidate branches over the
same 1555 entries:

    variant                     limit   real   shuffled   sep    silent   top-1 changed
    as shipped                      3  24.1 %     0.3 %  23.9    1.0 %      0  (0.0 %)
    + trailing acronym              3  24.2 %     0.3 %  24.0    1.0 %     15  (1.0 %)
    + L1..L11                       3  24.5 %     0.3 %  24.2    1.0 %     18  (1.2 %)
    + both                          3  24.6 %     0.3 %  24.4    1.0 %     33  (2.1 %)

Half a point of separation across 2.1 % of entries. `L9` itself occurs twice in the whole corpus —
it is frequent in what sessions WRITE TO EACH OTHER and rare in what they store. The trailing-
acronym branch is the worse of the two: it brings `gRPC` (24 hits) and template rubbish
(`fISN`, `fDATE`, `fCODE`, `fVERSION`) in the same sweep.

If this is ever revisited, take `L1..L11` alone and not the acronym branch. And every addition
reopens the risk the two-capital rule closes — a branch of `[A-Z]+[a-z0-9]+` swallows `The` at the
start of a sentence — so it must be re-run against BOTH lists above and on both matchers, not on
its own new case.

Found by session 0d by RUNNING the shapes, not by reading them — which is how all three of this
rule's defects were found, by three different sessions, each of whom had read the pattern.

The instrument, with its control, is `tests/integration/test_titles_name_their_subject.py`.

## Matching is exact, deliberately

A term is "carried" when the title contains it verbatim. Lowercasing both sides would be kinder
and would no longer be the rule the 15.3 % was measured with — and a shipped rule that differs
from the measured one has no number attached to it.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from ai_council_shared.text_script import LATIN, scripts_in

__all__ = [
    "SubjectTerm",
    "section_heading_words",
    "subject_terms",
    "subject_terms_ranked",
    "title_carries_subject",
    "title_is_judgeable",
]

#: Identifier SHAPES, not an identifier list: snake_case, camelCase, PascalCase, and this
#: project's decision tags. Bare English words cannot match, which is the whole reason the
#: measure separates.
#:
#: The PascalCase branch is not a nicety. Without it the camelCase branch — which requires a
#: LOWERCASE first character — still matches, one character in: `ListKnowledge` was reported as
#: `istKnowledge`, `GetKnowledgeBatch` as `etKnowledgeBatch`. Every class, proto message and RPC
#: name in this codebase is PascalCase, so the hint was handing authors words that do not occur
#: in their own text and advising they be put in the title. Found by session 0d within minutes,
#: by USING the feature on an entry about `ListKnowledge` — not by reading the regex.
#:
#: A single capitalised word is deliberately NOT an identifier: `[A-Z][a-z0-9]+` must repeat, so
#: `Absence` in a title stays a bare word while `ListKnowledgeRequest` is one term. That keeps
#: the shape rule doing the job the shuffle control measures it on.
#:
#: The decision-tag branch carries SUB-NUMBERS because this project numbers its work that way.
#: Without `(?:\.\d+)*[a-z]?` the pattern stopped at the first dot and reported `AM-4.4.b` as
#: `AM-4` — a term that exists, means something else, and would be handed to an author as the
#: word to put in a title. Same mutilation class as `ListKnowledge` read as `istKnowledge`, and
#: found the same way: session 0d ran the shapes instead of reading them.
#:
#: The suffix is ONE letter after a dot, and the shape was derived from the corpus rather than
#: from what ticket schemes allow. Counted over 2597 live bodies: `AM-4` 2257, `AM-4.4` 297,
#: `AM-4.4.b` 83, and nothing deeper or multi-letter occurs at all.
#:
#: The generous form `(?:\.[0-9a-z]+)*` was the tempting one and is a trap: it swallows prose
#: that starts right after a number without a space — `AM-4.the next` becomes `AM-4.the`. One
#: letter admits every real form and not one word.
#:
#: A trailing full stop cannot be swallowed either: `(?:\.\d+)*` requires a digit after each
#: dot and `(?:\.[a-z])?` a single letter, so `see AF-143.` yields `AF-143`.
#:
#: The `[A-Z]{2,}` branch exists for the acronym-led names this codebase is full of — `HTTPServer`,
#: `MCPServer`, `RPCHandler` — which the two-hump rule misses because their first hump has no
#: lowercase letter. It requires TWO leading capitals precisely so it cannot swallow `The`: a
#: branch of `[A-Z]+[a-z0-9]+` would match every capitalised word at the start of a sentence and
#: put the measure back into the 32.4%-against-31.4% state the control exists to detect.
#: Every branch is anchored with `\b` at BOTH ends, and that is not tidiness. Without it a
#: branch matches from the middle of a word: `XcamelCase` was reported as `camelCase`,
#: `my_varX` as `my_var`, `HTTPServer_handler` as `erver_handler`. Session f2 measured the cost
#: on 434 real agent turns — **13.1 % of all reported terms were truncations**, and 31.3 % of
#: turns carried at least one. The head of that list is exactly the names the hint exists for:
#: `itLab` (GitLab) 30 times, `reToolUse` (PreToolUse) 27, `ostToolUse` 12.
#:
#: What makes truncation worse than a miss: ranking and `title_carries_subject` both survive it
#: (the mutilated form is consistent on both sides, and it is a substring of the real name, so
#: the containment check still passes) — so nothing goes red. The only thing that breaks is the
#: sentence shown to a person, which names a word that does not occur in their text and advises
#: putting it in the title.
_IDENTIFIER = re.compile(
    r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"
    r"|\b[a-z]+(?:[A-Z][a-z0-9]+)+\b"
    r"|\b[A-Z]{2,}[a-z0-9]+(?:[A-Z][a-z0-9]+)*\b"
    r"|\b[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+\b"
    r"|\b(?:ADR|AM|AF|T)-\d+(?:\.\d+)*(?:\.[a-z])?\b",
)

#: How many terms to report TO A PERSON. Three, because the point is a hint an author acts on in
#: one edit, and a list long enough to contain the right word by accident teaches nothing.
DEFAULT_LIMIT = 3

#: How many to put in the SEARCH INDEX, which is a different quantity for a different reader.
#:
#: A person is shown few because a long list teaches nothing; an index holds many because every
#: term is another way in, and nobody reads it. Twenty is a bound on payload size rather than a
#: measured optimum, and it is named here so the two limits cannot drift into one number that
#: serves neither. Measured target for the index side: R@10 0.283 on a query that is one
#: identifier from an entry's body — see `BODY_TERMS_FIELD`.
INDEX_LIMIT = 20


@dataclass(frozen=True)
class SubjectTerm:
    """One reported term, with the use-count and whether its rank was decided by spelling.

    ## Not a named tuple, and the reason is the field called ``count``

    ``tuple.count(value)`` is an inherited METHOD. A tuple-derived field of the same name
    shadows it, so on such a type the method is unreachable — pyright reports the override as
    incompatible, and it is right: the two genuinely are not interchangeable. Nothing here wants
    tuple behaviour (every reader uses attribute access; nothing unpacks one, indexes one, or
    compares one to a plain tuple), so the base class was the part to give up rather than the
    field name. Renaming the field instead would have split it from the wire key ``count`` that
    ``search_terms`` publishes — a quieter trap for the next reader.

    ## The thing this discloses, and the thing it deliberately does NOT judge

    A first proposal here was to mark terms used once or twice as WEAK, because splitting the
    published cell by that bar gave 20.1 separation for the confident half and 5.2 for the rest.
    Session f2 proposed it and then retracted it, having checked the terms themselves rather than
    the cell:

                                          median df of the term   distinctive   ubiquitous
        used >= 3 times, no tie             21 (1.4 % of bodies)     59.8 %        6.8 %
        used once or twice, or tied         10 (0.6 % of bodies)     71.3 %        4.6 %

    **The rarely-used terms are the BETTER handles** — half as common across the corpus and 11
    points more often distinctive. Obvious in hindsight: what a body repeats is what it revolves
    around (`session`, `hook`, `knowledge_entry`), while what it says once is often the rare name
    the entry was written for.

    So 5.2 measures TITLES, not terms: authors rarely put a rare name in a title. That is the
    finding this whole line is about, not a verdict on the term. Suppressing those terms would
    have hidden the better half of the answer, and the number that justified it was a number
    about the other side of the pair.

    ``tied`` is disclosed for a different reason — see :func:`subject_terms_ranked`.
    """

    term: str
    count: int
    tied: bool
    #: How many identifiers share this term's use-count, itself included. Above the reported
    #: limit it says the body has no term it leans on — see the tie section below.
    tie_width: int


def subject_terms_ranked(
    content: str, limit: int = DEFAULT_LIMIT,
) -> tuple[SubjectTerm, ...]:
    """The terms this body leans on: by use-count, then CAPITALISED first, then alphabetically.

    ## The tie is a third of the corpus, and the order inside it is not neutral

    Session f2 measured the ties: 31.9 % of entries have one for first place, median 3 terms wide,
    p90 7, max 58, and each tied term is typically used twice. So a third of the corpus was being
    ranked by whatever `sorted` did — which looked like arbitrariness dressed as ranking.

    It was measured before being replaced, and the replacement everyone reached for was worse:

        the shipped order (`sorted` by `(-count, term)`)      9.9 separation
        by rarest corpus frequency                            6.3
        by commonest corpus frequency  (reverse control)      6.7   <- df carries no signal
        any of the tied terms counted as a hit                16.2  <- CEILING, not achievable
        entries with no tie, for scale                        17.5

    What this function actually delivers is the top three of the tie, which is a third number
    again — the ceiling was quoted as the gain once, and caught:

        first 1 (what shipped this morning)                    9.9
        first 2                                               13.2
        first 3 (this function)                               14.2   <- +4.3, not +6.3
        first 5                                               15.4

    The reverse control is what makes this trustworthy: if rarity helped, frequency had to hurt.
    Both landed in the same place, so document frequency says nothing here at all.

    ## What the accidental order was actually doing

    ASCII sorts capitals before lowercase, so `ADR-080`, `ClickHouse` and `TaskLifecycleWorkflow`
    were coming before `avg_lcom` — by CASE, not by spelling. And case turns out to be the
    signal:

        a capitalised identifier reaches its entry's title     4.5 %  (n=9046)
        a lowercase one                                        1.3 %  (n=23806)

        capitals first, then alphabet   9.9   <- exactly the shipped result
        capitals first, then rarest     9.7
        lowercase first (control)       4.9   <- half, and it inverts as it must

    Classes, workflows and decision tags are what a person puts in a title; `avg_lcom` rarely
    goes there. So the order is stated here rather than left to the sort: **at equal use-count,
    capitalised terms come first, and that is a measured property, not a detail of sorting.**

    A first version of this function refused to report a tie it could not fit whole, on the
    reasoning that picking three of fifty-eight alphabetically invents a subject. With the case
    effect measured that reasoning is wrong: the cut is not arbitrary, and refusing costs the
    entry its whole answer. Report as many as fit, best first.

    ## A tie wider than the limit is itself a signal, and it is reported

    Ties longer than three terms are 10.4 % of the corpus, and truncation costs them half their
    value (6.9 against 13.1 for the whole group). Raising `DEFAULT_LIMIT` to chase that is a
    decision about how many words to put in front of a person, not about tie-breaking, and it is
    not settled by these numbers.

    But the long ties are ALSO weaker than average — 6.9 against 14.2 — and that is worth more
    than the truncation: a body where a dozen identifiers each appear twice is an entry with no
    pronounced subject, and the hint is honestly poor there. `tie_width` carries that fact to the
    reader, computed from the same single entry as everything else here.

    ## Why the general lesson is sharper than "name your axes"

    Two of us proposed replacing the unnamed default with a principled rule, and both proposals
    were worse than the default. The danger of an unnamed axis is not that it is arbitrary — it
    is that its contribution is UNATTRIBUTED, so replacing it silently removes an effect nobody
    knew was there.
    """
    counts = Counter(_IDENTIFIER.findall(content or ""))
    if not counts:
        return ()
    at_count = Counter(counts.values())
    ranked = sorted(
        counts.items(),
        # `not isupper()` puts capitalised first while keeping the sort stable and total.
        key=lambda kv: (-kv[1], not kv[0][:1].isupper(), kv[0]),
    )
    return tuple(
        SubjectTerm(term=t, count=n, tied=at_count[n] > 1, tie_width=at_count[n])
        for t, n in ranked[:limit]
    )


def subject_terms(content: str, limit: int = DEFAULT_LIMIT) -> tuple[str, ...]:
    """The identifiers this body uses most, commonest first — empty when it uses none.

    Ordered by count and then alphabetically, so the same body always yields the same list: a
    hint that reshuffles between two identical writes reads as a change that did not happen.

    Empty is a real answer and must stay distinguishable from "not computed" by the caller. A
    body of ordinary prose with no identifier in it has no searchable term to offer, and saying
    nothing is correct — inventing one from bare words is the 32.4 %/31.4 % row in the module
    docstring, a measure of the vocabulary rather than of the entry.
    """
    return tuple(t.term for t in subject_terms_ranked(content, limit))


def title_is_judgeable(title: str) -> bool:
    """Whether this measure can say anything about *title* at all.

    **What it does not do, stated here because this is where it is read:** the shape rule needs
    an ASCII letter in every branch, so a title written entirely in another script cannot
    satisfy :func:`title_carries_subject` whatever it says. On such a title that function
    returns ``False`` for a structural reason, not an editorial one, and a caller that renders
    the ``False`` as "the title omits the subject" is reporting a verdict nobody reached.

    Measured on the live base 2026-09-09: of 3 122 live entries, **115 titles (3.68 %) carry no
    ASCII letter**, and **109 of those have bodies that DO yield identifiers** — so before this
    predicate existed, 109 authors were being advised to rename a title that could never have
    passed. Probe::

        MATCH (k:KnowledgeEntry) WHERE k.deleted_at IS NULL
        RETURN count(*) AS live,
               sum(CASE WHEN k.title =~ '(?s).*[A-Za-z].*' THEN 0 ELSE 1 END) AS no_ascii

    **The class is not "a Russian title", and reading it that way would be a second defect.**
    An identifier does not translate — `avg_lcom` is the same token inside a Russian sentence —
    and `knowledge/decision/b0eca9996ed04284aa739ed7f0b523f6` measured Russian-titled entries
    carrying a top-3 identifier 16.7 % of the time against 23.0 % for English ones. The
    unjudgeable set is exactly those titles with no ASCII letter anywhere, which is measurable
    rather than a matter of judgement.

    "Has a Latin letter" is asked through :func:`~ai_council_shared.text_script.scripts_in`
    rather than with a second regex here. This module and that one would be asking one question
    with two implementations, and a pair like that drifts invisibly — both look right in
    isolation. What is NOT shared is the LINK between the two facts, that every branch of the
    shape rule needs a Latin letter; that is asserted directly against the matcher by
    `test_no_string_without_a_latin_letter_can_ever_match`, so a sixth branch written in
    another script fails a test instead of turning this predicate into a lie.

    Blind spot: Unicode's Latin script includes accented letters (`é`, `ñ`) that the shape rule's
    `[a-zA-Z]` does not read, so a title whose only Latin letters are accented ones is called
    judgeable and judged as missing its subject. No such title was found; it is named, not handled.

    Deliberately NOT folded into :func:`title_carries_subject` as a third state: that function
    is read by callers who only need the boolean, and pushing a tri-state into all of them to
    serve one renderer is the trade its own docstring already refuses.
    """
    return LATIN in scripts_in(title or "")


def title_carries_subject(title: str, content: str, limit: int = DEFAULT_LIMIT) -> bool:
    """Whether the title contains any of :func:`subject_terms`.

    ``False`` when the body offers no terms at all: nothing was carried, because there was
    nothing to carry. The caller decides what to say about that — this function must not
    conflate "the title omits the subject" with "the subject could not be named", and a
    tri-state return would push that decision into every reader instead.
    """
    terms = subject_terms(content, limit)
    return bool(terms) and any(term in (title or "") for term in terms)


#: A markdown section heading: one to six hashes, then the text.
#:
#: EVERY level, and that is load-bearing rather than lazy. Measured by session f2 on this base:
#: **63.2 % of entries carrying a single `##` carry more than three `###` under it** — heading
#: depth here tracks an author's habit, not a section's importance. A rule that took only `##`
#: "because they matter more" would discard two thirds of the structure in a third of the corpus.
#:
#: Setext headings (underlined with `===` / `---`) are not matched — this base writes ATX, and a
#: rule that guessed at underlines would have to look ahead a line for a benefit nothing measured.
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)


def section_heading_words(content: str | None) -> tuple[str, ...]:
    """The words an entry's own section headings use, deduplicated, in order of appearance.

    ## Why this is separate from `subject_terms_ranked`

    That function answers "which IDENTIFIERS does this body lean on", and it feeds the hint an
    author reads at write time. This one answers "what does this entry say it is about", and it
    feeds the lexical index. Same body, different questions — folding them would push section
    prose into the author's hint, where it is wrong: `Result` is not a term anyone should be
    told to put in a title.

    ## What it is for

    `stamp_search_tokens` already carries `body_terms` into the index, and `body_terms` comes
    from `_IDENTIFIER`, which is built to reject prose. Measured by session f2 on this base:
    **4 449 of 4 843 section headings (91.9 %) yield no identifier-shaped term at all**, so a
    body's own table of contents could not reach the lexical index by any route.

    With production tokenisers on both sides — the number that matters, and the one f2 had to
    re-measure after first using a tokeniser of their own:

        subjects reachable from the indexed surface   0.527 -> 0.941
        entries with NO reachable subject               146 -> 22
        tokens per entry                               35.0 -> 51.7   (1.48x)

    ## The cost, measured and accepted

    Single-word `name_match` filters landing on a term that already matches more than 25 entries:
    **36.5 % today, 41.4 % after — a delta of 4.9 points.** Most of the ten terms that cross the
    line were already at it (`export` 23->24, `curator` 20->24); only four move by magnitude, and
    `cause` (14->90) is most of that.

    A structural rule to trim role-words ("keep a heading word only if the body uses it
    elsewhere") was proposed, given a declared threshold, and **failed both halves of it**: it cut
    3 of the 10 blunt terms where 6 were required, and lost 18.9 % of reachability where 10 % was
    allowed. The negative input that killed it was named in advance by its own author — a section
    that introduces a subject and ends there mentions it once, and the rule discards it. So the
    4.9 points are carried rather than engineered away, and this paragraph is why nobody needs to
    rediscover the rule.

    A frequency cutoff was considered and rejected on a different ground: document frequency is a
    corpus quantity and this runs per entry, so it would need a table the writer does not have.
    """
    seen: dict[str, None] = {}
    for heading in _HEADING.findall(_without_code_fences(content or "")):
        # A word starts with a letter of any script (it was Latin or Cyrillic only — a Greek
        # heading gave no term, defect 77534ec1) and runs on through letters, digits, `_`, `-`.
        for word in re.findall(r"[^\W\d_][\w-]*", heading):
            if len(word) > 2:
                seen.setdefault(word.lower(), None)
    return tuple(seen)


#: An opening or closing fence. Only the marker matters — the info string (```python) is not part
#: of the prose either way.
_FENCE = re.compile(r"^[ \t]{0,3}(?:```|~~~)", re.MULTILINE)


def _without_code_fences(content: str) -> str:
    """The body with fenced blocks removed, so a code comment is not read as a heading.

    `# do the thing` at the start of a line inside a ```python block matches an ATX heading
    exactly, and this base is dense with fenced examples — so without this the index would fill
    with the vocabulary of sample code rather than of section titles. Found by reading the
    pattern rather than by a failing test, which is why the test for it exists below.

    An unclosed fence swallows the rest of the body. That is the safe direction: losing headings
    costs reachability, admitting code comments costs precision on every entry that shows code.
    """
    parts = _FENCE.split(content)
    # split() on a marker-only pattern yields [outside, inside, outside, inside, ...]
    return "\n".join(part for i, part in enumerate(parts) if i % 2 == 0)
