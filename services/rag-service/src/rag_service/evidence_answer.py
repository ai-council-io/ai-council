"""The answer to a free-text question: the evidence the base holds, never a synthesis.

This replaced `generator.LLMGenerator`, and the replacement is a deletion rather than a
rewrite. Council does not synthesise answers and does not hold an LLM key — the substrate that
runs this product's model work is the host-side agent runner (ADR-055, ADR-071). The API-key
path (`ai_council_shared.llm_client`) existed, defaulted to `provider: none`, and was therefore
inert on every installation: the generator's LLM branch never once ran in production, while its
"configure an LLM provider for synthesized answers" fallback advertised a capability the
product had decided against.

So `ask_question` says what it actually does: route the question, fetch from the graph and the
vector store, fuse the rankings, and hand back the rows with their FQNs and fused scores.

## Why the lead line names the ranking and the counts

The reader is usually an agent deciding what to open next. "Here are five excerpts" invites it
to treat five as everything; "5 of 23, ranked by reciprocal-rank fusion, every row in
`sources`" tells it there is more and how the order was earned. The FQNs are the actionable
part — they are what `explore_entity` and `brief_me_on` take.

## Why an empty result gets a sentence of its own

This project ships a convention telling agents that an empty result is a FACT and must never
be filled in from memory. That only holds if the empty answer says so, and says what was
searched — otherwise "nothing matched" and "the retrieval never ran" look identical.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from ai_council_shared.embedding_model import model_for, model_named, model_that_answered
from ai_council_shared.text_script import script_of
from ai_council_shared.vector_collections import (
    KNOWLEDGE_COLLECTION,
    SEARCHABLE_COLLECTIONS,
    collection_kind,
)

from rag_service.assembler import AssembledContext
from rag_service.relevance import bands_sentence, describe_similarity

logger = logging.getLogger(__name__)

#: Rows whose bodies are quoted in the answer text. The rest travel in `sources` with their
#: FQN and score — quoting all of them would spend the caller's context on the tail of a
#: ranking whose head is the part that answers.
TOP_EXCERPTS = 5

#: Characters of each quoted body. Enough to tell what a row is about; the whole body is one
#: `explore_entity` call away, and the FQN to make it with is right there.
EXCERPT_CHARS = 600

#: Rows carried in `sources`. Bounded because the list rides an agent's context.
MAX_SOURCES = 15


@dataclass
class EvidenceAnswer:
    """The evidence for one question: text a human or agent reads, plus the rows behind it."""

    answer: str
    sources: list[dict[str, Any]] = field(default_factory=list)
    #: Sections that could not be read. Travels beside the answer rather than inside it, so
    #: the MCP renderer can put it above the content in the wording every other degraded
    #: surface uses, instead of each surface inventing a sentence.
    degraded: list[dict[str, str]] = field(default_factory=list)


def _model_of(chunk: Any) -> str:  # noqa: ANN401 — ContextChunk, imported for typing only
    """The model that produced a vector row's cosine: the one its answer named (ADR-199), else its
    collection's registered model — a row from a server that did not say."""
    named = str(chunk.metadata.get("model") or "")
    return named or model_for(str(chunk.metadata.get("collection") or "")).name


def _row_header(chunk: Any) -> str:  # noqa: ANN401 — ContextChunk, imported for typing only
    """The bracketed line above an excerpt: who found it, what it is, how well it matched."""
    parts = ["+".join(chunk.sources)]
    kind = chunk.metadata.get("kind") or (
        collection_kind(str(chunk.metadata["collection"]))
        if chunk.metadata.get("collection") else ""
    )
    if kind:
        parts.append(str(kind))
    similarity = chunk.metadata.get("similarity")
    if isinstance(similarity, (int, float)):
        # The word is the row's own model's: the same cosine reads differently on two (KC-2.26).
        band = describe_similarity(float(similarity), _model_of(chunk))
        parts.append(f"sim {float(similarity):.2f} {band}".rstrip())
    # A written entry's TITLE, not its hash. Without it the reader meets
    # `knowledge/decision/8bb9ad40…` and has to open it to find out whether it is worth
    # opening — which is the whole cost the ranking was supposed to save (AF-101).
    title = str(chunk.metadata.get("title") or "")
    fqn = chunk.metadata.get("fqn", "")
    if title:
        parts.append(title)
    if fqn:
        parts.append(str(fqn))
    return "[" + " | ".join(parts) + "]"


def build_evidence_answer(query: str, context: AssembledContext) -> EvidenceAnswer:
    """Turn an assembled context into the answer `ask_question` returns."""
    sources = _extract_sources(context)
    ranked = sorted(context.chunks, key=lambda c: c.relevance, reverse=True)

    logger.info(
        "Evidence answer: rows=%d, quoted=%d, ~%d tokens of context",
        len(context.chunks), min(len(ranked), TOP_EXCERPTS), context.total_tokens_estimate,
    )

    if not ranked:
        return EvidenceAnswer(
            answer=_nothing_matched(query, context),
            sources=sources,
            degraded=list(context.degraded),
        )

    # The bands of every model whose cosine is on this page; a page of structural rows only still
    # says what the words would mean, on the models the searchable collections are built with.
    shown = [_model_of(c) for c in ranked if isinstance(c.metadata.get("similarity"), (int, float))]
    bands = bands_sentence(shown or [model_for(c).name for c in SEARCHABLE_COLLECTIONS])
    lines = [
        f"Evidence from the knowledge base for: {query}",
        f"No answer is synthesised — these are retrieved rows, ranked by reciprocal-rank "
        f"fusion across the retrievers that returned them ("
        f"{context.routing.path.value} path). Showing {min(len(ranked), TOP_EXCERPTS)} of "
        f"{len(ranked)}; `sources` carries up to {MAX_SOURCES} with their FQN. "
        f"Follow an FQN with `explore_entity` or `brief_me_on` to read the whole thing.",
        # Two numbers, and they answer different questions. `score` orders the page; `sim` says
        # how well a row matched. Printing only the first is what left a reader with thirty-one
        # undifferentiated rows and a sentence telling them the one number on the page could not
        # be used to judge any of them (AF-143).
        "`score` is a fusion rank weight (1/(60+rank)) — it orders THIS page and nothing more. "
        f"`sim` is the retriever's cosine, and on this corpus {bands}; rows below "
        "the relevance floor are not shown at all. Structural rows carry no `sim`: they matched "
        "a name, not a vector.",
    ]
    if context.degraded:
        # Also carried structurally in `degraded`, for the renderer that has a banner. Said in
        # the text as well because this string is what a person reads in the UI panel, and an
        # answer that is short BECAUSE a retriever died must not read as a short answer.
        unread = ", ".join(sorted({str(d.get("kind", "?")) for d in context.degraded}))
        lines.append(
            f"INCOMPLETE: the {unread} retriever could not be read, so rows it would have "
            f"contributed are missing. Do not read what is absent here as absent from the project."
        )
    near_miss = context.relevance.sentence()
    if near_miss:
        lines.append(near_miss)
        # Only beside a near miss on a page that HAS rows. A page where nothing was refused is
        # a page where the floor is not what the reader is missing, and a language note on every
        # answer is a line people learn to skip — which would cost it the one place it matters,
        # the empty page below.
        limit = language_limit_note(query, _knowledge_model(context))
        if limit:
            lines.append(limit)
    coverage = context.coverage.sentence()
    if coverage:
        # On a page that HAS rows, and that is where it matters most. The probe behind AF-198
        # (`zzqxplfhbwv nonexistent entity name`) returns forty rows about `*Entity` classes at
        # cosine 0.71 — a confident-looking page assembled around two ordinary words while the
        # third names nothing. Similarity cannot say that; an exact index can, and a reader who
        # is told which of their words matched no name knows the page is not about their
        # question.
        lines.append(f"CAUTION: {coverage}")

    anchors = context.anchors.sentence()
    if anchors:
        # A SENTENCE and not a filter (AF-104). The reader can act on this — ask again naming
        # the identifier that was dropped — and a filter deciding for them would be wrong
        # silently, where this is wrong visibly. Separate from the CAUTION above because it is
        # a different claim: that one says a word of theirs names nothing here, this one says a
        # word of theirs was never asked about.
        lines.append(f"NOT ASKED: {anchors}")

    for chunk in ranked[:TOP_EXCERPTS]:
        excerpt = chunk.content.strip()
        if len(excerpt) > EXCERPT_CHARS:
            excerpt = excerpt[:EXCERPT_CHARS] + "\u2026"
        lines.append(f"{_row_header(chunk)}\n{excerpt}")

    return EvidenceAnswer(
        answer="\n\n".join(lines),
        sources=sources,
        degraded=list(context.degraded),
    )


def _knowledge_model(context: AssembledContext) -> str:
    """The model the knowledge collection's answer named (ADR-199) — the index the language note
    describes; the registry's only when no knowledge search answered."""
    return model_that_answered(context.relevance.models.get(KNOWLEDGE_COLLECTION, ""), KNOWLEDGE_COLLECTION)


def language_limit_note(query: str, model_name: str = "") -> str:
    """What this index cannot reach, said out loud, or ``""`` when it can reach everything.

    ## Why an empty page needs a sentence more than a full one does

    The measured defect (AF-260) is not that a Russian-titled entry ranks badly for an English
    question. It is that the page comes back empty and the agent reads the emptiness AS A FACT —
    the project's own default convention instructs it to — and then builds a second copy of
    something the base already holds. That is the exact inversion this whole programme exists to
    remove, and it is caused by silence rather than by the ranking.

    So when the collection's model represents one writing system and the base is bilingual, the
    page says so. It does not claim the answer exists; it says this index cannot cross that
    boundary, which is a fact about the instrument and turns "the project does not know this"
    back into "I could not reach it this way".

    Measured, so the sentence is not a hedge: on this project's own base an English question does
    not reach a Russian-titled entry within the first 200 rows of 1492, and the reverse costs a
    median of 158 ranks — `knowledge/note/8075a89a09e54fa6bd73ca871958e761` §5.

    ## What this sentence used to claim, and why it was weaker than it sounded

    It said the index "cannot match across that boundary in either direction". The project's own
    measurement refuses that (AF-260, `knowledge/decision/803d0ce3…`): one entry ranked out of
    1018 came back at **14** for a question in its own script and **976** for the same question in
    the other — the model represents both, and it is the CROSSING that collapses.

    "Cannot match" and "ranks at 976" carry the same consequence at today's limits and different
    ones the day somebody raises `limit` or lowers the floor: the first says looking deeper is
    pointless, and the entry is down there. Two sessions flagged the overclaim independently on
    the same evening; the claim had strengthened in the SENTENCE, not in the registry comment it
    was built from, which says plainly that it records the model's card.

    The rank figures stay here rather than in the printed text: they belong to
    `bge-small-en-v1.5`, and a model swap would leave them describing a model nobody measured.
    """
    # The model that answered (ADR-199): during a move it is not the registry's, and a note naming
    # the wrong model would describe scripts the serving index does not have. A name this build
    # does not declare cannot be described, so the registry's model is.
    model = model_named(model_name) or model_for(KNOWLEDGE_COLLECTION)
    asked = script_of(query)
    unrepresented = bool(asked) and asked != "mixed" and not model.represents(asked)
    if not unrepresented and not model.represents_one_script:
        return ""
    covered = ", ".join(sorted(model.scripts))
    if unrepresented:
        return (
            f"LANGUAGE: this question is written in {asked} script and the knowledge index is "
            f"built by {model.name}, registered for {covered}. Matching ACROSS that boundary is "
            f"not impossible — it ranks far below any practical result limit — so an empty or "
            f"thin result here is a limit of the crossing, NOT evidence that the project has "
            f"nothing on the subject. Try the same question in {covered} script, or "
            f"`list_knowledge(name_match=...)`, which matches titles literally and does not go "
            f"through the model."
        )
    return (
        f"LANGUAGE: the knowledge index is built by {model.name}, registered for {covered} "
        f"script, while entries in this base may be written in another. An entry whose script "
        f"differs from this question's ranks far below any practical result limit rather than "
        f"being absent, so what is missing here is not necessarily missing from the project. "
        f"`list_knowledge(name_match=...)` matches titles literally and does not go through the "
        f"model."
    )


def _nothing_matched(query: str, context: AssembledContext) -> str:
    """The empty answer, stated as a fact about the search rather than as no answer.

    Names the query, the path it was routed down, and — the part that took a relevance floor to
    become sayable — whether anything was found and REFUSED. "Nothing matched" and "eleven rows
    were found and the nearest scored 0.58" send a reader to different next steps, and only one
    of them is a fact they can act on.

    When a retriever could not be read, that is said FIRST and the emptiness is not claimed at
    all. This is the inversion the whole degradation mechanism exists to prevent: the project
    ships a convention telling every agent to treat an empty result as a fact about the index,
    so an outage rendered as emptiness is not a missing answer, it is a false one.
    """
    if context.degraded:
        unread = ", ".join(sorted({str(d.get("kind", "?")) for d in context.degraded}))
        detail = "; ".join(str(d.get("detail", "")) for d in context.degraded if d.get("detail"))
        return (
            f"NOT ANSWERED — the retrieval could not be run: {query}\n\n"
            f"The {unread} retriever failed ({detail or 'no detail'}), so this is NOT the "
            f"statement that the project knows nothing about it. Nothing here may be read as a "
            f"fact about the index. Retry, or ask again once the service is back."
        )

    near_miss = context.relevance.sentence()
    coverage = context.coverage.sentence()
    limit = language_limit_note(query, _knowledge_model(context))
    # The closing sentence USED to be unconditional: "that is a fact about this project's
    # index". Beside a mono-script model over a bilingual base it is the false statement this
    # whole mechanism exists to prevent — the same shape as rendering an outage as emptiness,
    # and worse, because nothing looks wrong. So the page keeps the instruction to widen and
    # drops the claim of fact exactly when the index cannot support it (AF-260).
    closing = (
        "\n\nThat is a fact about this project's index, not a gap to fill from general "
        "knowledge — widen deliberately: different vocabulary, `grep_code` for the literal "
        "string, or `search_code(semantic=true)`."
        if not limit
        else "\n\nThis is NOT the statement that the project knows nothing about it, and it "
        "must not be filled from general knowledge either — widen deliberately: ask in the "
        "other script, `list_knowledge(name_match=...)` for a literal title match, or "
        "`grep_code` for the literal string."
    )
    return (
        f"Nothing in the knowledge base matched: {query}\n\n"
        f"The question was routed down the {context.routing.path.value} path "
        f"({context.routing.reasoning}), and both retrievers came back empty."
        + (f" {near_miss}" if near_miss else "")
        + (f"\n\n{coverage}" if coverage else "")
        + (f"\n\n{limit}" if limit else "")
        + closing
    )


def _extract_sources(context: AssembledContext) -> list[dict[str, Any]]:
    """Deduplicated source references, best fused score first."""
    sources: list[dict[str, Any]] = []
    seen_fqns: set[str] = set()

    ranked = sorted(context.chunks, key=lambda c: c.relevance, reverse=True)
    for chunk in ranked:
        fqn = chunk.metadata.get("fqn", "")
        if fqn and fqn not in seen_fqns:
            seen_fqns.add(fqn)
            sources.append(
                {
                    "fqn": fqn,
                    # Every contributor, matching the excerpt header. The servicer maps
                    # an unrecognised value to `SOURCE_TYPE_HYBRID`, which is precisely
                    # what a row attested by two retrievers is — the fallback was built
                    # for this case years before anything could produce it.
                    "source": "+".join(chunk.sources),
                    "file_path": chunk.metadata.get("file_path"),
                    # "score" is the wire name the servicer/gateway expect;
                    # emitting "relevance" here made every source 0.0 (M7).
                    "score": chunk.relevance,
                }
            )

    return sources[:MAX_SOURCES]
