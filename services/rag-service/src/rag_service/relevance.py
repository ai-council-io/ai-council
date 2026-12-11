"""How relevant a retrieved row is, and what this system can honestly say about it (AF-143).

## What was asked for, and why it does not exist

The audit asked for a cosine threshold separating a find from noise, on the grounds that
`ask_question` could never answer "nothing matched": the nonsense question
`zzqxplfhbwv nonexistent entity name` came back with 31 rows presented as evidence.

That threshold was looked for and **is not there**. Measured 2026-08-19 on the live corpus
(987 knowledge entries + 6585 code / structure / quality rows, `BAAI/bge-small-en-v1.5`, the
same model and cache the services use), over twelve real questions, six questions about
subjects this project has nothing to do with, and three strings of invented words:

| group | best row's cosine |
|---|---|
| real questions | 0.667 – 0.789 |
| off-corpus questions (sourdough, chess, feline hyperthyroidism) | 0.578 – 0.666 |
| `zzqxplfhbwv nonexistent entity name` | **0.738** |

The ill-formed question outscores a third of the real ones. It is not gibberish to an
embedder: `entity` and `name` are ordinary corpus vocabulary, and only `zzqxplfhbwv` is
meaningless. No value of a threshold passes "how are the two retrievers combined into one
order" (0.667) and refuses that (0.738).

Two other statistics were measured for the same purpose and overlap just as badly:

* peak z-score against the query's own score distribution — real 3.87–7.00, junk up to 4.73;
* top1 minus top50 — real 0.040–0.126, junk up to 0.061.

So the premise is false, and a number picked anyway would be a decoration on an unsolved
problem — the thing this repository's audit exists to catch.

## What is shipped instead

1. **A floor low enough to be provably safe** (`retrieval_floors.relevance_floor_for_model`, read on
   the model that answered). It removes the tail; it
   does not pretend to answer the question a threshold could not.
2. **The similarity itself, handed to the reader.** The fused score an answer prints is
   `1/(60 + rank)` — a position weight, and the answer already tells the reader not to judge
   relevance by it. That left the reader with NO relevance signal at all, which is the actual
   complaint behind AF-143: thirty-one rows and no way to tell them apart. The cosine survives
   fusion in the row's metadata now, and the answer prints it against the band below, so
   "0.74" and "0.58" mean something to whoever is reading.
3. **The empty answer, when it is true.** Both halves can now genuinely come back empty — the
   graph half because an anchor must actually match a name, the vector half because of the
   floor — and the answer then says so, with the best score it did see.

## What is left, and it is not this module's job

The one signal that WOULD refuse `zzqxplfhbwv…` is lexical, not semantic: that token occurs
nowhere in the project, and an exact-match index can say so where a similarity cannot. That is
filed as a follow-up with this measurement attached rather than guessed at here — the token
index covers identifiers, and reporting "your term occurs nowhere" from an index that never
held prose would be a confident wrong answer, which is the failure this whole file is about.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Final

from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE

__all__ = [
    "BRIEFING_SIMILARITY_FLOOR",
    "CODE_SIMILARITY_FLOOR",
    "POSITIVE_EXAMPLE_FLOOR",
    "AnchorCoverage",
    "LexicalCoverage",
    "RelevanceReport",
    "bands_sentence",
    "describe_similarity",
    "relevance_bands_for_model",
]

from ai_council_shared.retrieval_floors import (  # noqa: E402 — re-export, kept below __all__
    BRIEFING_SIMILARITY_FLOOR,
    CODE_SIMILARITY_FLOOR,
    POSITIVE_EXAMPLE_FLOOR,
)

#: Re-exported from `ai_council_shared.retrieval_floors`, which holds every floor this product
#: applies together with the sweep that measured it. They are NOT declared here because three
#: of the callers live in other services (AF-201), and a contract about one vector space that
#: only one service can see is how four different numbers ended up on one retrieval path.
#:
#: The long argument for why no threshold can refuse a well-formed nonsense question stays in
#: this module's docstring: that is a fact about this corpus and this embedder, and it belongs
#: next to the code that answers questions.
#: What a cosine MEANS on this corpus, measured rather than felt — PER MODEL. Printed with the
#: answer, because a number with no reference is what the fusion score already was.
#:
#: Ordered high to low; the first band whose floor a score clears is the one that describes it.
#:
#: **A band belongs to the model that produced the cosine and does not transfer.** Measured
#: 2026-08-20 over 1 127 251 pairs of the live knowledge collection, the mean cosine is 0.630 for
#: `BAAI/bge-small-en-v1.5`, 0.831 for `intfloat/multilingual-e5-small` and 0.332 for
#: `paraphrase-multilingual-MiniLM-L12-v2` — so one set of numbers would print nearly every row of
#: one model as "strong" and nearly every row of another as "weak", while the ranking was unchanged.
#:
#: bge-small's 0.75 / 0.65 were set against the twelve real questions of the 2026-08-19 sweep
#: (top rows 0.667–0.789). `multilingual-e5-large`'s 0.87 / 0.83 carry them across by POSITION, not
#: by value (KC-2.26 step 2, 2026-10-08, `knowledge/decision/755a74fc426048d9a9911818d432e9d3`): on
#: the same 72 questions, 0.75 sits at the 0.931 quantile of bge-small's gold cosines and 0.65 at the
#: 0.514 one, and e5-large's gold cosines at those quantiles are 0.87 and 0.83. A model with no row
#: here gets no word at all (`describe_similarity` returns ""), never another model's.
#:
#: They are not in `ai_council_shared.retrieval_floors` because they REMOVE nothing: this is a
#: rendering of a score, and the registry is for bars that cut rows. They are held to the same
#: population of models as those bars by `test_a_model_carries_every_knowledge_bar_or_none.py`.
_RELEVANCE_BANDS_BY_MODEL: Final[dict[str, tuple[tuple[float, str], ...]]] = {
    BGE_SMALL_EN.name: ((0.75, "strong"), (0.65, "typical"), (0.0, "weak")),
    MULTILINGUAL_E5_LARGE.name: ((0.87, "strong"), (0.83, "typical"), (0.0, "weak")),
}


def relevance_bands_for_model(model_name: str) -> tuple[tuple[float, str], ...] | None:
    """The bands of ``model_name``, or ``None`` when nobody measured that model's cosines."""
    return _RELEVANCE_BANDS_BY_MODEL.get(model_name)


def describe_similarity(score: float | None, model_name: str) -> str:
    """One word for a cosine on ``model_name``'s scale, or ``""`` when there is none to give.

    The structural half has no cosine — it matched a NAME, not a vector — and giving it a band
    anyway would invent a comparison between two things measured on different instruments. A model
    with no measured bands gets no word for the same reason. An absent word is the honest rendering
    of an absent measurement.
    """
    bands = relevance_bands_for_model(model_name)
    if score is None or bands is None:
        return ""
    for floor, name in bands:
        if score >= floor:
            return name
    return "weak"


def bands_sentence(model_names: Sequence[str]) -> str:
    """What the words mean, for the models whose cosines a page shows — one clause per model when
    there are several, since the same cosine reads differently on each."""
    clauses = []
    for name in sorted(set(model_names)):
        bands = relevance_bands_for_model(name)
        if bands is None:
            continue
        words = ", ".join(f"{word} \u2265 {floor:.2f}" for floor, word in bands if floor)
        clauses.append(words if len(set(model_names)) == 1 else f"{name}: {words}")
    return "; ".join(clauses)


@dataclass(frozen=True)
class RelevanceReport:
    """What the bar did to one question's retrieval.

    Carried to the answer so an empty page can say WHY it is empty, with a number. "Nothing
    matched" and "eleven rows were found and none of them cleared 0.62, the nearest was 0.58"
    send a reader to different next steps, and only the second is a fact they can act on.
    """

    #: The bar that refused the nearest miss — the floor of the model that scored THAT row
    #: (ADR-199). ``None`` when nothing was refused: the page then names no bar at all.
    floor: float | None = None
    #: Best cosine among rows the bar REFUSED, if any were refused.
    best_refused: float | None = None
    #: FQN of that row, so the reader can look at the near miss rather than take it on trust.
    best_refused_fqn: str = ""
    #: How many rows the bar refused, across every probe and collection.
    refused_count: int = 0
    #: Collections whose rows were carried through UNFILTERED, because the model that answered for
    #: them has no measured floor (`retrieval_floors.relevance_floor_for_model`).
    #:
    #: An unmeasured model gets no number rather than the incumbent's: a cosine has no meaning
    #: across models, and carrying 0.62 onto a distribution whose mean is 0.820 would pass
    #: everything while carrying it onto one whose mean is 0.333 would cut most of a page —
    #: both silently. So the rows are kept and the fact is said, which is the same choice
    #: AF-260 made for the language boundary: a page that cannot filter says so rather than
    #: looking like a page that did.
    unfiltered_collections: tuple[str, ...] = ()
    #: The model each collection's answer named (ADR-199), for a sentence about the index itself
    #: — which model built it, which scripts it reads — rather than about a row. Empty when no
    #: search answered; a reader then falls back to the registry, as for a row from an older server.
    models: dict[str, str] = field(default_factory=dict)

    def sentence(self) -> str:
        """The near-miss and any unfiltered collection, in words, or ``""`` when neither."""
        unfiltered = ""
        if self.unfiltered_collections:
            named = ", ".join(f"`{c}`" for c in self.unfiltered_collections)
            unfiltered = (
                f"Rows from {named} were NOT filtered by a relevance floor: no floor has been "
                f"measured for the embedding model that collection is stored with, and the "
                f"floor of another model would be a number about a different distribution. "
                f"Judge these rows from the excerpt."
            )
        if self.best_refused is None:
            return unfiltered
        near = f" — the nearest was {self.best_refused:.2f}"
        if self.best_refused_fqn:
            near += f" (`{self.best_refused_fqn}`)"
        bar = f" of {self.floor:.2f}" if self.floor is not None else ""
        refused = f"{self.refused_count} row(s) were found below the relevance floor{bar}{near}."
        return f"{unfiltered} {refused}".strip() if unfiltered else refused



@dataclass(frozen=True)
class AnchorCoverage:
    """How many identifiers the question named that the graph half never looked up (AF-104).

    ## What it does NOT say

    Nothing about whether an anchored identifier was FOUND. `search_entities` refusing a weak
    match is a different fact with its own bar, and the anchors that survive it are reported by
    the rows themselves. This says only that a CAP stopped some of the caller's own identifiers
    from being asked about at all — a fact no row can carry, because the row was never fetched.

    ## Why it exists

    `MAX_ANCHORS` slices the question's identifiers before any lookup. Measured 2026-08-27: a
    question naming four identifiers had its fourth dropped with nothing said, while a control
    naming two lost nothing — so the instrument discriminates. Four of the five caps on that
    path already announce what they dropped (`(+N more modules not shown)`, `neighbours_omitted`),
    and the principle is written seven lines below the silent one: *a truncated list that does
    not admit it reads as a complete one*. This is that principle applied to the cap that did
    not follow it.

    The cure is deliberately NOT a larger cap. A larger cap moves the silence rather than ending
    it, and picking the number would be picking how often to be wrong — the conclusion
    `LexicalCoverage` reached for `_MAX_COVERAGE_TERMS`, for the same reason. With the drop
    reported, the cap's exact value stops being load-bearing for correctness.
    """

    #: Identifiers the question carried. Zero when it named none — the graph half then anchors
    #: from a probe instead, and a probe the caller did not write is not theirs to be told about.
    named: int = 0
    #: Of those, how many the cap left unasked. Zero is the ordinary case and says nothing.
    not_looked_up: int = 0
    #: The cap that did the dropping. Carried rather than imported so the sentence can name it
    #: without this module depending on the server that owns the number.
    cap: int = 0

    def sentence(self) -> str:
        """The fact, in words, or ``""`` when the cap dropped nothing."""
        if not self.not_looked_up:
            return ""
        # Agreement follows the SUBJECT (how many were dropped), and the noun is already in
        # the sentence: copying LexicalCoverage's "word was" verbatim produced "identifiers
        # you named identifier was", caught by RUNNING the sentence rather than reading it.
        was = "was" if self.not_looked_up == 1 else "were"
        return (
            f"{self.not_looked_up} of the {self.named} identifiers you named {was} NOT looked "
            f"up in the graph — it anchors at most {self.cap} per question, so silence about "
            f"them is not evidence that this project has nothing on them."
        )

@dataclass(frozen=True)
class LexicalCoverage:
    """Which of a question's words occur in no NAME or TITLE this project has indexed.

    ## The one signal that can refuse a well-formed nonsense question (AF-198)

    This module's docstring proves at length that no cosine threshold separates a real question
    from `zzqxplfhbwv nonexistent entity name`: two of its three words are ordinary corpus
    vocabulary, so the embedder rates it 0.738 — above a third of the real questions. Similarity
    cannot see that one token is invented, because similarity is not an exact question.

    An exact index can. `identifier_tokens` stamps whole tokens onto every point of every
    collection, so "does this token occur anywhere" is answerable by lookup rather than by
    distance, and it is answerable with a YES or a NO rather than with a number that overlaps.

    ## What it is allowed to claim, and why the wording is this narrow

    `search_tokens` is built from a point's `name`, or its `title` when it has no name, or the
    tail of its FQN when it has neither (`ai_council_shared.identifier_tokens`). **It never held
    a body.** So the true statement is "this word occurs in no name or title here", and the
    tempting statement — "this word occurs nowhere in this project" — is FALSE for every word
    that appears only in prose.

    That distinction is the whole reason this was filed as a follow-up rather than shipped with
    the relevance floor: an over-broad claim from an under-broad index is a confident wrong
    answer, which is the exact failure this file exists to prevent. The narrow version is worth
    saying anyway, because a reader who learns that `zzqxplfhbwv` names nothing here knows
    something actionable, and a reader told "nothing matched" does not.

    Computed only when the answer is empty: it costs one token lookup per word, and on a page
    that has results nobody needs it.
    """

    #: Words looked up, after the writer's own tokenizer has split them.
    terms_checked: int = 0
    #: Those that matched no name or title in any collection, in the order they were asked.
    absent: tuple[str, ...] = ()
    #: False when the lookup could not be run — an absent check must not read as full coverage.
    checked: bool = False
    #: Words the per-question cap left out. A silent drop turns "nothing to report" into
    #: "nothing was looked at", and the reader cannot tell those apart — see `sentence`.
    terms_dropped: int = 0

    def sentence(self) -> str:
        """The coverage fact, in words, or ``""`` when there is nothing to report.

        Reports on TWO conditions, not one. A word that was never looked up cannot be absent,
        so a cap that drops words silently makes "no caution" mean either "every word of yours
        names something here" or "the ones that did not were never asked" — and the reader
        gets the first reading.

        Found live 2026-08-24 on the probe this mechanism was built around. The question

            "Did the vendor CLI risk materialise for zzqxplfhbwv musl images?"

        answered with 66 rows and no caution at all. `zzqxplfhbwv` names nothing anywhere; it
        was the SEVENTH content word, and the cap was six. Worse than an arbitrary truncation:
        `tokenize_identifier` returns its tokens SORTED, so the cap did not drop the words
        asked last, it dropped the words latest in the ALPHABET — systematically, the same
        words every time, and `zzqxplfhbwv` sorts last in any question containing it.

        The fix is not a larger cap. A larger cap moves the silence rather than ending it; the
        number now only trades vector-service load against how often this extra clause appears.
        """
        if not self.checked or not self.terms_checked:
            return ""
        if not self.absent and not self.terms_dropped:
            return ""
        parts: list[str] = []
        if self.absent:
            words = ", ".join(f"`{term}`" for term in self.absent)
            # Agreement follows the SUBJECT (how many are absent), not the total: "1 of your 4
            # terms occurs" and "2 of your 4 terms occur".
            verb = "occurs" if len(self.absent) == 1 else "occur"
            parts.append(
                f"{len(self.absent)} of your {self.terms_checked} terms {verb} in no name or "
                f"title indexed for this project: {words}. That is an exact lookup, not a "
                f"similarity — but it covers names and titles only, never prose inside an "
                f"entry, so a word used only in a body will show up here as absent."
            )
        if self.terms_dropped:
            was = "word was" if self.terms_dropped == 1 else "words were"
            parts.append(
                f"{self.terms_dropped} further {was} NOT looked up — this check is capped at "
                f"{self.terms_checked} words per question, so silence about them is not "
                f"evidence that they name anything here."
            )
        return " ".join(parts)
