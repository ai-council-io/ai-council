"""Every similarity floor this product applies, in one place, each with its measurement.

## Why they are here rather than beside their callers

They were beside their callers, as bare floats in `score_threshold=` arguments, and the result
is what AF-201 named: four numbers on one retrieval path — 0.3, 0.3, 0.4, 0.5 — differing by
nearly a factor of two, sitting next to a fifth (0.62) that had a measurement behind it, with
no way to tell which was which except by going to look for a measurement and not finding one.
A float in an argument reads as considered. That is the problem: it reads the same whether it
was measured or typed.

Three of them are in different SERVICES (`rag-service` searches, `mcp-server` calls the
gateway), so a module private to one of them could not be the single source. The floors are a
cross-service contract about the same vector space, and they live where such contracts live.

## What "measured" means for a floor, and why recall alone cannot say it

A floor's job is to REMOVE rows. Recall@k cannot see that: a floor that cuts only non-gold
rows leaves recall identical while changing everything the reader is handed. So each floor
below carries the two numbers that matter together — what it removes, and what it costs.

Swept 2026-08-20 on the live stand over the twelve questions of
`tests/reference/corpora/knowledge_retrieval_live.json`, 200 rows scored per question
(`tests/integration/test_knowledge_retrieval_sweep.py`):

| floor | rows kept (median of 200) | recall@10 | recall@50 |
|---|---:|---:|---:|
| 0.00 / 0.30 / 0.40 / 0.50 | 200 | 0.375 | 0.458 |
| 0.62 | 161 | 0.375 | 0.458 |
| 0.65 | 45 | 0.375 | 0.458 |
| 0.70 | 5 | **0.083** | **0.083** |

The row that matters is the first one: **0.30, 0.40 and 0.50 remove nothing at all.** They were
not cautious floors, they were not floors. The measured-safe band is (0.62, 0.65]; the cliff is
between 0.65 and 0.70.

## What this corpus does NOT license

It has knowledge gold and no code gold, so it cannot speak for a floor applied to a search over
`code_elements`. Borrowing its answer across that boundary would be the same move that put a
code-throughput cap on the knowledge collection and left it there for a year (AF-197). The code
side is therefore swept separately, on its own corpus, below.

## The code side, swept on its own corpus (AF-261, 2026-08-27)

`tests/reference/corpora/python_clean_arch_retrieval.json` through
`tests/integration/test_retrieval_vector_adapter.py`: the reference project indexed by the real
`node_to_text` / `LABEL_TO_COLLECTION` / `Embedder` into a real Qdrant. 48 points in
`code_elements`, 9 of the corpus's 10 questions scored — the tenth's gold lives entirely in
other collections, and all three floors below guard `code_elements` alone.

| floor | rows kept (median of 48) | tightest question | R@1 | R@5 | R@10 |
|---|---:|---:|---:|---:|---:|
| 0.00 / 0.30 / 0.40 | 48 | 48 | 0.407 | 0.843 | 0.963 |
| 0.50 | 48 | 37 | 0.407 | 0.843 | 0.963 |
| 0.60 | 24 | 3 | 0.407 | 0.843 | 0.963 |
| **0.62** | 21 | 3 | 0.407 | 0.843 | **0.880** |
| 0.65 | 15 | 1 | 0.407 | 0.750 | 0.769 |
| 0.70 | 1 | 0 | 0.296 | 0.519 | 0.519 |

Recall is over the gold that is IN `code_elements` (29 of the corpus's 36 entries), so 1.000 is
its ceiling here. The two ends are controls: 0.00 must keep all 48 and 0.99 must keep none, and
a sweep whose ends agree is measuring nothing whatever its middle rows say.

**0.3 and 0.4 remove nothing here either** — the verdict AF-201 returned on the knowledge side,
now measured on code rather than carried across.

**0.5 is the first of the three that acts, and it costs nothing.** At the tightest question it
cuts the page from 48 rows to 37, and no recall at any k. The note under
`BRIEFING_SIMILARITY_FLOOR` used to guess the opposite — "if any of the three is costing
answers, it is this one" — and that guess is refuted here rather than quietly deleted.

**The two collections have different cliffs, so the knowledge number must NOT be unified with
these.** 0.62 is the measured floor for knowledge and costs nothing there; on code it takes R@10
from 0.963 to 0.880.

**What the sweep does not license: moving these values.** 48 points of one small
clean-architecture project is a far weaker instrument than the live sweep behind the knowledge
rows, and its error has a direction worth naming — a 48-point collection puts gold inside the
top 10 much more easily than a real one, so it UNDERSTATES what a high floor costs. That makes
"0.62 already hurts" a lower bound (which strengthens the finding above) and makes any RAISE
chosen from these numbers alone unsafe. What would license one: the same sweep against an
indexed real codebase.

## The path query, which turns out to be a different scale entirely (AF-261)

`POSITIVE_EXAMPLE_FLOOR`'s query is a FILE PATH, and the open question about it was never the
number but whether a scale existed at all. It does, and it is not the one above.

| probe | top row | worst row |
|---|---:|---:|
| `src/bookshop/domain/ports.py` — real | 0.923 | 0.755 |
| `src/bookshop/domain/warehouse_gateway.py` — real directory, invented file | 0.799 | 0.696 |
| `src/bookshop/telemetry/otlp_exporter.py` — invented directory | 0.700 | 0.649 |
| `src/payments/billing/invoice_service.py` — another project | 0.687 | 0.645 |
| `how does the bookshop store orders` — not a path at all | 0.720 | 0.609 |

Across the project's 11 real files the file's OWN code ranks first every time, at 0.842 to
0.923. So the axis does carry information about the file; the prediction that it would be flat
was wrong. What it does not carry is any relation to 0.4 — a path query keeps all 48 rows up to
0.70 and first cuts at 0.75, and the lowest score any probe produced was 0.609. **0.4 is not a
cautious floor on this axis; it is off the axis.**

A NUMBER still cannot be chosen from this, and that is the recorded answer rather than a gap:
there is no gold for "which code is a positive example for this path", the top of the ranking is
the file's own code (which is not what the surface is for), and one probe refuses the tidy
reading — a natural-language question outscores both invented paths, so realness of the path is
not the only thing on the axis.
"""

from __future__ import annotations

from typing import Final

from ai_council_shared.embedding_model import BGE_SMALL_EN, MULTILINGUAL_E5_LARGE

__all__ = [
    "BRIEFING_SIMILARITY_FLOOR",
    "CODE_FLOORS_MEASURED_ON",
    "CODE_SIMILARITY_FLOOR",
    "code_floor_on",
    "duplicate_warning_floor_for_model",
    "INTENT_CONFLICT_FLOOR",
    "UNMEASURED_LIKELY_DUPLICATE_FLOOR",
    "likely_duplicate_floor_for_model",
    "pair_candidate_floor_for_model",
    "POSITIVE_EXAMPLE_FLOOR",
    "relevance_floor_for_model",
]

#: The relevance floor PER MODEL, because a cosine has no meaning across models.
#:
#: 0.62 sits 0.047 below the weakest real question of the 2026-08-19 measurement (0.667) — see
#: `rag_service.relevance`, which owns the long form of that argument and the reason no
#: threshold can refuse a well-formed nonsense question. The 2026-08-20 sweep confirms it
#: independently: 0.62 is the first value that removes anything, and it removes a fifth of the
#: tail without costing a single gold answer.
#:
#: **It is a fact about `bge-small-en-v1.5` and about nothing else.** Live pairwise means on one
#: corpus: bge 0.630, `multilingual-e5-large` 0.820, `paraphrase-multilingual` 0.333. The same
#: 0.62 therefore removes a fifth of the tail on the first, essentially nothing on the second,
#: and most of a page on the third — three behaviours, one number, none of them announced. A
#: model appears here only with a measurement beside it, exactly like `_BARS_BY_MODEL` and
#: `_MODEL_BY_COLLECTION`.
#:
#: `multilingual-e5-large`, 0.73 — KC-2.26 step 2, 2026-10-08, over 2 241 live entries and 72
#: questions (`knowledge/decision/755a74fc426048d9a9911818d432e9d3`): 0.03 below the weakest gold
#: cosine (0.768), with no answer lost anywhere on the grid up to 0.76. It cuts almost nothing — 2 221
#: of 2 241 rows stay on a median question — because e5's cosines are packed into a narrow band and
#: the weakest answer is a question asked across the language boundary. A floor that removes little is
#: the measured answer here, not a cautious guess: the next value that cuts a quarter (0.76) sits
#: 0.008 above that answer. Probe: `test_knowledge_retrieval_sweep.py -k candidate_bars`.
_RELEVANCE_FLOOR_BY_MODEL: Final[dict[str, float]] = {
    BGE_SMALL_EN.name: 0.62,
    MULTILINGUAL_E5_LARGE.name: 0.73,
}


def relevance_floor_for_model(model_name: str) -> float | None:
    """The floor for vectors built by ``model_name``, or ``None`` when nobody measured it.

    Never guesses. Returning the incumbent's number for an unmeasured model is the failure this
    exists to prevent, and it is silent in BOTH directions: too high wipes the page, too low
    passes everything, and neither says anything.
    """
    return _RELEVANCE_FLOOR_BY_MODEL.get(model_name)


# There is no collection-shaped entry point here — no `relevance_floor_for(collection)`, no
# `RELEVANCE_FLOOR` of "the knowledge collection" — and that is ADR-199, not an omission. Which
# model a collection's cosines are on is the ANSWER's to say (`SearchResponse.model`): during a
# move between models the registry and the generation serving the collection disagree, and a bar
# looked up by collection is the registry's guess about a score it never saw. Every reader takes
# the model off the answer (`embedding_model.model_that_answered`) and calls `*_for_model`. The
# same holds for every bar below. `find_similar_implementations` and the unbound-rule net of
# `check_conventions_before_editing` ask the same question with the same kind of query as
# `ask_question`, so they read this relevance floor too (they carried 0.3 and 0.55, measured as
# nothing).

#: The bar for warning that a just-stored entry looks like an existing one ("similar entries").
#:
#: NOT a retrieval floor and not the same question, which is why it keeps its own number: this
#: asks "is this the same entry", where `LIKELY_DUPLICATE_FLOOR` is the relevant neighbour, not
#: the relevance bar. On bge-small 0.7 is above the retrieval cliff on purpose — a duplicate warning
#: that fires on merely related entries is noise the writer learns to ignore — and it is unmeasured
#: against a duplicate-labelled corpus; recorded as such rather than moved.
#:
#: Keyed by model like every bar here. `multilingual-e5-large` reads the same pairs ~0.18 higher, so
#: 0.7 there would call nearly every pair of entries similar. Its 0.84 carries bge-small's 0.7 across
#: by REVIEW LOAD, the way the likely-duplicate bar was: as many live pairs at or above it as bge-small
#: has at or above 0.7 — 517 948 of ~2.5 million on 2 241 entries, rounded down to 0.01 (598 161),
#: KC-2.26 step 2, 2026-10-08. A model nobody measured gets its likely-duplicate bar — fewer
#: warnings, never another model's number.
_DUPLICATE_WARNING_FLOOR_BY_MODEL: Final[dict[str, float]] = {
    BGE_SMALL_EN.name: 0.7,
    MULTILINGUAL_E5_LARGE.name: 0.84,
}


def duplicate_warning_floor_for_model(model_name: str) -> float:
    """The "similar entries" bar for a collection stored with ``model_name`` — measured per model
    above; a model nobody measured gets its likely-duplicate bar, which is stricter."""
    return _DUPLICATE_WARNING_FLOOR_BY_MODEL.get(model_name, likely_duplicate_floor_for_model(model_name))


#: The floor for retrieval over CODE by a natural-language description
#: (`find_similar_implementations`).
#:
#: Measured on the code corpus (AF-261, see the module docstring): it removes NOTHING — every
#: one of the 48 indexed points clears it on every question, so like the 0.3 that AF-201 found
#: on the knowledge side it is not a cautious floor, it is not a floor. Kept at 0.3 anyway: the
#: first value that acts is 0.60 and the first that costs recall is 0.62, both read off 48
#: points of one small reference project — an instrument that understates a floor's cost, so it
#: can refute a number but must not be used to pick one.
CODE_SIMILARITY_FLOOR: Final = 0.3

#: The floor for the "similar code" rows of `brief_me_on`.
#:
#: Measured (AF-261): the only one of the three code-side floors that removes anything at all —
#: it cuts the tightest question's page from 48 rows to 37 — and it costs no recall at any k.
#: This entry previously guessed the opposite, that being the strictest of the three on the
#: surface an agent hits first made it the likeliest to be costing answers. The sweep says it is
#: not. The guess is left visible rather than deleted: it is the kind of reasoning the
#: measurement exists to settle.
BRIEFING_SIMILARITY_FLOOR: Final = 0.5

#: The floor for the "positive examples" rows of `check_conventions_before_editing`.
#:
#: The scale is now measured and the number still cannot be chosen from it (AF-261) — its query
#: text is a FILE PATH, not a question, and those are different axes. Measured: a path query
#: keeps ALL 48 points up to 0.70 and first cuts at 0.75, its lowest score anywhere was 0.609,
#: and the file's own code ranks first on 11 of 11 files. So 0.4 does not sit low on this axis,
#: it sits below all of it. A cut point would still need gold for "which code exemplifies this
#: path", which no corpus here has; the module docstring carries the probes and the caveat.
POSITIVE_EXAMPLE_FLOOR: Final = 0.4

#: The model the three code-side floors above were measured on (AF-261), and the one the code
#: collections are stored with. Named because a floor is a number on ONE model's scale: since
#: ADR-199 a search answer names the model that scored it, and a code floor is applied only to an
#: answer from this one.
CODE_FLOORS_MEASURED_ON: Final = BGE_SMALL_EN.name


def code_floor_on(floor: float, model_name: str) -> float | None:
    """``floor`` for an answer scored by the model the code floors were measured on, else ``None``.

    ``None`` carries the rows unfiltered, as an unmeasured relevance floor does: another model's
    number cut on a distribution it was never measured on is silent in both directions. Today it
    changes nothing on any shipped configuration — every code collection is on the measured model
    — and on e5-style models, whose cosines sit far above all three floors, it would change nothing
    either; it exists so that is a decision rather than an accident.
    """
    return floor if model_name == CODE_FLOORS_MEASURED_ON else None

# --------------------------------------------------------------------------------------
# Numbers that were outside this registry, and why they belong in it (AF-271)
# --------------------------------------------------------------------------------------
#
# ADR-080 collected the floors that a SEARCH applies and stopped there, so more cosines governing
# the same vector space stayed where they were — settings fields, and one bare default repeated
# in four files across three services. They are the same kind of number as the ones above: a
# cosine over vectors this system produced, which a model change moves.

#: The cosine at which `store_knowledge` names an existing entry a LIKELY DUPLICATE of the one just
#: written (below it, down to `DUPLICATE_WARNING_FLOOR`, entries are only "similar").
#:
#: Keyed by the MODEL the collection is stored with, because the same corpus puts wildly different
#: numbers of pairs above one cosine on different models — 958 live stand entries, 458 403 pairs,
#: 2026-08-20 (AF-262 / AF-270):
#:
#: | model | mean cosine | pairs >= 0.85 |
#: |---|---:|---:|
#: | `BAAI/bge-small-en-v1.5` (shipped) | 0.629 | 54 |
#: | `intfloat/multilingual-e5-small` | 0.830 | 76 611 (17 %) |
#: | `intfloat/multilingual-e5-large` | 0.820 | 34 957 |
#: | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 0.333 | 0 |
#:
#: The numbers were the knowledge curator's cluster bar — the cosine at which two entries reached a
#: person as one candidate — chosen by REVIEW LOAD: 0.90 on e5-large yields 420 pairs of 1364 live
#: entries where bge-small's 0.85 yields 478 (2026-08-27). The curator went with KC-2.21; the bar
#: kept its one surviving reader, the write path. A model with no measured bar gets
#: `UNMEASURED_LIKELY_DUPLICATE_FLOOR`, which is not a measurement and does not pretend to be.
_LIKELY_DUPLICATE_FLOOR_BY_MODEL: Final[dict[str, float]] = {
    "BAAI/bge-small-en-v1.5": 0.85,
    "intfloat/multilingual-e5-large": 0.90,
}
UNMEASURED_LIKELY_DUPLICATE_FLOOR: Final = 0.85


def likely_duplicate_floor_for_model(model_name: str) -> float:
    """The likely-duplicate bar for a collection stored with ``model_name``.

    Never raises and never borrows another model's measured number: a model nobody measured gets
    `UNMEASURED_LIKELY_DUPLICATE_FLOOR`, which says it is not a measurement.
    """
    return _LIKELY_DUPLICATE_FLOOR_BY_MODEL.get(model_name, UNMEASURED_LIKELY_DUPLICATE_FLOOR)


#: The cosine below which a neighbour of a new knowledge entry is not asked about as a pair (KC-2.20,
#: R-KR-01): the vector index's nearest neighbours above it go to graph-service, which keeps the
#: closest `PAIR_NEIGHBOURS` a reader of the line can see.
#:
#: Keyed by model, measured 2026-10-07 on the 2 207 live non-ticket entries of the largest base
#: against its 41 declared supersessions — does the replaced entry stand among the replacing one's
#: three nearest? (`knowledge/note/8075a89a09e54fa6bd73ca871958e761` §6). Each bar is
#: the 99th percentile of all pairs of that base: it removes a third of the tasks and none of the
#: replaced entries the three nearest find.
#:
#: | model | all pairs p99 | replaced entry in top 3 | pair tasks per entry |
#: |---|---:|---:|---:|
#: | `BAAI/bge-small-en-v1.5` (shipped) | 0.815 | 7 of 41 | 1.44 |
#: | `intfloat/multilingual-e5-large` | 0.886 | 12 of 41 | 2.07 |
#:
#: A model nobody measured falls back to its likely-duplicate bar, which asks about fewer pairs and
#: is not a measurement of this question.
_PAIR_CANDIDATE_FLOOR_BY_MODEL: Final[dict[str, float]] = {
    "BAAI/bge-small-en-v1.5": 0.815,
    "intfloat/multilingual-e5-large": 0.886,
}


def pair_candidate_floor_for_model(model_name: str) -> float:
    """The pair-candidate bar for a collection stored with ``model_name`` — measured per model in
    the table above; never raises, and a model nobody measured gets its likely-duplicate bar, which
    is stricter and is not a measurement of this question."""
    return _PAIR_CANDIDATE_FLOOR_BY_MODEL.get(model_name, likely_duplicate_floor_for_model(model_name))


#: The cosine between a stated intent and a MUST-convention fragment above which the intent is
#: reported as conflicting with the rule (`rag_service.enforcement`, M9).
#:
#: Unmeasured. It is here rather than in `rag_service.config` because it is a cosine over
#: vectors from the same embedder as everything else in this file, so a model change moves it
#: exactly as it moves the others — and a number that moves with the model must be somewhere a
#: person changing the model will read.
INTENT_CONFLICT_FLOOR: Final = 0.72
