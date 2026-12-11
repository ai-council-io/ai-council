"""Which model turns a text into a vector — declared per collection, and part of the identity.

## The rule

**A stored vector belongs to a MODEL as much as it belongs to a text, so the model is named
here, per collection, and it participates in the content hash that decides staleness.**

This is ADR-080(b) applied one level up. That decision put the character cap inside a vector's
identity after finding that a cap change made nothing look stale — the hash was taken over the
uncapped text, so the self-healing re-embed could not fire and the base would have stayed on
the old cap forever while the code confidently reported the new number.

The model had exactly the same hole, and a worse one: `embedding_text_hash` hashed the text
alone, so swapping the embedding model changed no hash at all. Every re-index path in this
system is hash-gated —

* `analysis_worker.storage`'s `full_sync` compares stored hashes and logs
  "N/N point(s) unchanged → skipped (no re-embed)";
* `rag_service.knowledge_index.stale_fqns` re-derives the hash and returns the difference —

so a model swap would have re-embedded NOTHING while every search kept comparing new-model
queries against old-model documents. That failure is silent in both directions: the vectors are
the right shape, the collection is the right size, and the cosines are simply meaningless.

## Why per COLLECTION rather than one global model

Because the collections are not the same problem, and the cap already proved the point: a
throughput number measured on 190 000 code points governed a collection of ~1500 knowledge
entries invisibly for a year (AF-197). The same shape of mistake is available here — the model
that is best for identifier-shaped code search is not automatically the model that is best for
bilingual prose, and the two collections differ by two orders of magnitude in what a re-index
costs.

So a collection appears in `_MODEL_BY_COLLECTION` only with a measurement beside it in
`knowledge/note/8075a89a09e54fa6bd73ca871958e761`, exactly like
`_MAX_CHARS_BY_COLLECTION`. An unnamed collection takes `DEFAULT_MODEL`, which is the honest
state for one nobody has measured separately.

## Why there is no env override, and why that is a consequence rather than a preference

`AI_COUNCIL_EMBEDDING_MODEL` used to exist implicitly, because the model name was a
`pydantic-settings` field on `vector_service.config`. It is gone for the reason the cap's
override is gone: a value that participates in a content hash, overridden on one installation,
gives two stands different identities for the same entry, and neither can tell. Changing the
model is a code change with a measurement attached — not a deployment knob.

## Asymmetry is a property of the model, not of this codebase

`bge-small-en-v1.5` wants an instruction in front of a QUERY and nothing in front of a
document. `multilingual-e5` wants `query: ` and `passage: ` — on both sides. `bge-m3` wants
neither. Those are facts about trained weights, so each model carries its own two prefixes here
and `embedding_text.as_query` / `as_document` read them, instead of one global constant that is
true for one model family.

The objection this has to answer is real and is written down in `embedding_text.QUERY_INSTRUCTION`:
a prefix shared by every stored document is a shared head on every stored vector, which is the
AF-143 defect (two unrelated entries at cosine 0.751) rebuilt deliberately. The answer is not
that the objection was wrong — it is that a document prefix is only allowed here with a
measurement showing what it did to the pairwise distribution, which is what the sweep's model
arm and pair arm exist to produce.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION

__all__ = [
    "DEFAULT_MODEL",
    "LEGACY_MODEL",
    "EmbeddingModel",
    "every_model_in_use",
    "model_for",
    "model_named",
    "model_that_answered",
]


@dataclass(frozen=True)
class EmbeddingModel:
    """One embedding model, by the two things a caller can need: what it IS and how to address it.

    `identity` rather than `name` is what goes into a content hash, so that a change which
    alters what a vector MEANS — a different checkpoint, a different quantisation, a different
    prefix — can be made to invalidate stored vectors without renaming the model.
    """

    #: The fastembed model id. `vector_service` loads exactly this string.
    name: str
    #: Vector length. Qdrant collections are created with it, and `ensure_collection` refuses to
    #: write into a live collection whose size disagrees — see `vector_service.repository`.
    dim: int
    #: Verbatim from the model card. The wording is part of the trained weights.
    query_prefix: str = ""
    #: Likewise for the document side. Empty for the bge family; `passage: ` for e5.
    document_prefix: str = ""
    #: Writing systems this model represents, from its card.
    #:
    #: Scripts rather than languages, because a script is what can be CHECKED against a piece of
    #: text (`ai_council_shared.text_script.script_of`) — claiming a model "supports Russian"
    #: is a statement nothing in this system can verify, while "this text is Cyrillic and this
    #: model represents Latin" is two facts and a comparison.
    #:
    #: It exists so retrieval can say its own limit out loud. AF-260's damage is not that a
    #: Russian entry ranks badly for an English question; it is that the agent reads the empty
    #: page as a FACT — the default convention tells it to — and goes off to build a second copy
    #: of what the project already has. An empty page with a named cause does not do that.
    #:
    #: Names are `text_script`'s (Unicode Script, lower case), derived from the language list the
    #: model's card or its training corpus prints; each value below names where that list was read.
    scripts: frozenset[str] = frozenset({"latin"})

    def represents(self, script: str) -> bool:
        """Whether text in ``script`` (a `text_script` name) is in this model's training languages."""
        return script in self.scripts

    @property
    def represents_one_script(self) -> bool:
        """A monolingual index: an entry in any other script crosses a boundary to be found.

        The question "does it cover every script this base holds" has no answer here — the
        registry does not know the base — so a caller warns generally only about an index that
        crosses no boundary at all, and about a SPECIFIC script through `represents`.
        """
        return len(self.scripts) == 1

    @property
    def identity(self) -> str:
        """What this model contributes to a vector's content hash.

        The prefixes are in it because they change the text the model actually sees, and a
        stored vector built without a document prefix is not the vector the same model produces
        with one. Leaving them out would make a prefix change exactly as silent as a model
        change used to be.
        """
        return "\x1f".join((self.name, self.query_prefix, self.document_prefix))


#: The model every collection uses unless it names its own.
#:
#: `BAAI/bge-small-en-v1.5` — 384 dims, 33M params, English. The instruction below is verbatim
#: from its model card; it goes on the QUERY side only, and `embedding_text` carries the
#: measurement (R@5 0.500 → 0.625 at cap 512) and the `fastembed.query_embed` trap.
BGE_SMALL_EN: Final = EmbeddingModel(
    name="BAAI/bge-small-en-v1.5",
    dim=384,
    query_prefix="Represent this sentence for searching relevant passages: ",
    document_prefix="",
    # English only, and the last three letters of the name say so. Measured on this project's
    # own base: an English question does not reach a Russian-titled entry within the first 200
    # of 1492 (knowledge/note/8075a89a09e54fa6bd73ca871958e761 §5.2.b).
    scripts=frozenset({"latin"}),
)

#: `intfloat/multilingual-e5-small` — 384 dims, 118M params, 100+ languages.
#:
#: Named by ADR-009 itself as the fallback for `bge-m3` under a RAM constraint, and it is the
#: only multilingual candidate that keeps the incumbent vector length: at 384 dims the existing
#: Qdrant collections stay valid as containers, so the change is a re-embed rather than a
#: re-dimension.
#:
#: Both prefixes are mandatory for this family and asymmetric in NAME only — the card
#: prescribes `query: ` and `passage: `, and using one without the other is the documented way
#: to get worse results than either.
#: The scripts of XLM-R's CC-100 languages — the list both e5 multilingual models inherit. Read
#: from the e5-small card's `language:` list (93 codes) and from Table 6 of the XLM-R paper
#: (arXiv 1911.02116, 100 languages incl. romanised variants); the e5-large card prints no list
#: and says "100 languages from xlm-roberta". Language → script mapping is ours (ja → han,
#: hiragana, katakana; am → ethiopic; yi → hebrew; mn → cyrillic).
_CC100_SCRIPTS: Final = frozenset({
    "latin", "cyrillic", "greek", "arabic", "hebrew", "han", "hiragana", "katakana", "hangul",
    "devanagari", "bengali", "gujarati", "oriya", "gurmukhi", "tamil", "telugu", "kannada",
    "malayalam", "sinhala", "thai", "lao", "khmer", "myanmar", "georgian", "armenian", "ethiopic",
})

MULTILINGUAL_E5_SMALL: Final = EmbeddingModel(
    name="intfloat/multilingual-e5-small",
    dim=384,
    query_prefix="query: ",
    document_prefix="passage: ",
    scripts=_CC100_SCRIPTS,
)

#: `intfloat/multilingual-e5-large` — 1024 dims, 560M params. The knowledge collection's model
#: since KC-2.26: it carries a Russian question to an English entry (median rank ru→en 12 against
#: 341 on bge-small, AF-273) where the 384-dim candidates did not. Its cost, measured 2026-10-08 on
#: the stand host: +1.3 GB resident, 37 ms per search question, ~0.26 s per stored 512-character
#: text, 2.1 GB of model files in the vector-service image.
MULTILINGUAL_E5_LARGE: Final = EmbeddingModel(
    name="intfloat/multilingual-e5-large",
    dim=1024,
    query_prefix="query: ",
    document_prefix="passage: ",
    scripts=_CC100_SCRIPTS,
)

#: `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` — 384 dims, symmetric.
#:
#: The control that is expected to LOSE, and is in the sweep for that reason: it is distilled
#: for cross-lingual sentence SIMILARITY rather than for query-to-passage retrieval, so if it
#: beats an e5 on the crossing cells that says the crossing cells are measuring translation
#: alignment rather than retrieval, and the corpus needs work before the model is chosen.
PARAPHRASE_MULTILINGUAL_MINILM: Final = EmbeddingModel(
    name="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
    dim=384,
    query_prefix="",
    document_prefix="",
    # The card's `language:` list (49 codes + zh-cn, zh-tw, fr-ca, pt-br); mapping to scripts is ours.
    scripts=frozenset({
        "latin", "cyrillic", "greek", "arabic", "hebrew", "han", "hiragana", "katakana", "hangul",
        "devanagari", "gujarati", "armenian", "georgian", "thai", "myanmar",
    }),
)

DEFAULT_MODEL: Final = BGE_SMALL_EN

#: The model that built every collection which existed before collections had generations
#: (ADR-199). Not the default by coincidence of today's value but by history: until generations,
#: `bge-small-en-v1.5` was the only model the product ever shipped on any collection, so a
#: collection found in the store with no generation pointer was built by it — whatever the registry
#: below has since been moved to name. A store is read by what wrote it, not by what the code hopes.
LEGACY_MODEL: Final = BGE_SMALL_EN

#: Collections whose model is NOT the default, each with the measurement that moved it.
#:
#: A name lands here only together with a table in
#: `knowledge/note/8075a89a09e54fa6bd73ca871958e761`, for the same reason
#: `_MAX_CHARS_BY_COLLECTION` requires one, and only together with every floor
#: `retrieval_floors` and `rag_service.relevance` read by model. The store follows by itself: a
#: collection served by another model is moved beside the serving generation and switched by one
#: write of its pointer (ADR-199), so changing a line here is a migration, not a redefinition.
#:
#: * `KNOWLEDGE_COLLECTION` → `multilingual-e5-large` (KC-2.26): §5 picks the model, §6 its pair bar,
#:   §7 the page order across the two models; the relevance floor 0.73, bands 0.87/0.83, duplicate
#:   warning 0.84, likely duplicate 0.90 and pair candidate 0.886 are measured on it.
_MODEL_BY_COLLECTION: Final[dict[str, EmbeddingModel]] = {
    KNOWLEDGE_COLLECTION: MULTILINGUAL_E5_LARGE,
}


def model_for(collection: str) -> EmbeddingModel:
    """The model that owns the vectors stored in ``collection``.

    Callers pass a collection rather than reading a constant, so moving one collection to a
    different model cannot silently move the pipeline that pays for the other one. Same shape
    as `embedding_text.max_chars_for`, deliberately: they are two halves of one identity.
    """
    return _MODEL_BY_COLLECTION.get(collection, DEFAULT_MODEL)


def model_that_answered(answered: str, collection: str) -> str:
    """The model whose scale a search answer's cosines are on (ADR-199): the one the answer named.

    `SearchResponse.model` names the generation that answered, and every floor, band or page order
    a caller applies to a cosine is resolved by it — during a move between models the registry
    above and the serving generation disagree, and the score is on the generation's scale. An
    answer that names nothing comes from a server older than generations, where the registry was
    the only model there was; that is the one case the registry is read for. One function, so the
    fallback is decided in one place rather than in every reader of a cosine.
    """
    return answered or model_for(collection).name


def every_model_in_use() -> tuple[EmbeddingModel, ...]:
    """Every distinct model some collection is stored with, default first.

    The build needs this: the vector-service base image bakes model files so that neither the
    build nor the runtime ever reaches HuggingFace, and a hand-maintained list of what to bake
    is the registry-with-no-owner that this project keeps finding at the bottom of its defects.
    """
    seen: dict[str, EmbeddingModel] = {DEFAULT_MODEL.name: DEFAULT_MODEL}
    for model in _MODEL_BY_COLLECTION.values():
        seen.setdefault(model.name, model)
    return tuple(seen.values())


def model_named(name: str) -> EmbeddingModel | None:
    """The declared model whose fastembed id is ``name``, or ``None`` when this build declares none.

    Derived from the module's own declarations rather than a list kept beside them: a model added
    as a constant is found the day it is written. `None` is the honest answer for a name a store
    recorded and this build cannot embed with — vector-service refuses to serve such a generation
    rather than embed its questions with another model.
    """
    for value in globals().values():
        if isinstance(value, EmbeddingModel) and value.name == name:
            return value
    return None
