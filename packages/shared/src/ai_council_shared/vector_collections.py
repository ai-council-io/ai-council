"""Which Qdrant collections this product has, and what lives in each (AF-144).

## Why this is a module and not four literals

The collection set was written by hand at every reader, and the readers disagreed with the
writers. Measured on the live stand 2026-08-19: `architecture_insights` held **1477** knowledge
points, and NOT ONE of the four hand-written lists mentioned it —

* `rag_service.grpc_server.VECTOR_COLLECTIONS` — so `ask_question`, the tool whose docstring
  promises "the EVIDENCE the knowledge base holds", was structurally incapable of returning a
  knowledge entry;
* `api_gateway.routes.search.VECTOR_COLLECTIONS` + its `CollectionFilter` enum — so
  `search_code(semantic=true)` and the UI's semantic search could not reach one either;
* `mcp_server.telemetry.fingerprints._SEARCH_COLLECTIONS` — so a search of the knowledge
  collection would have been fingerprinted as an unknown value;
* `enforcement.SimilarityHandler.find` — whose variable is literally named `knowledge_task`
  and which searched `architecture`. `find_similar_implementations` advertised "linked
  knowledge" in its docstring and had never once returned any.

Four independent copies of a set is the shape that guarantees a fifth reader gets it wrong
too. So the set is declared once, here, and every reader derives from it. The direction
matters and is the same one this repository applies to hook definitions and RPC delegation:
the registry is EXECUTED by its gate, not restated in it.

## Why shared owns it rather than analysis-worker

`analysis_worker.storage.LABEL_TO_COLLECTION` maps graph labels to collections and looks like
the source of truth, but it cannot be: knowledge entries never pass through it — they are
written by `rag_service.knowledge_index` — so a registry derived from it is missing exactly
the collection that was missing everywhere else. Shared owns the names; both writers consume
them.
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "ANALYSIS_COLLECTIONS",
    "ARCHITECTURE",
    "ARCHITECTURE_INSIGHTS",
    "CODE_ELEMENTS",
    "KNOWLEDGE_COLLECTION",
    "QUALITY",
    "SEARCHABLE_COLLECTIONS",
    "collection_kind",
]

#: Classes, functions, packages, modules — the code itself.
CODE_ELEMENTS: Final = "code_elements"

#: Structure ABOUT the code: arch groups, endpoints, detected patterns, bounded contexts.
ARCHITECTURE: Final = "architecture"

#: Findings about the code: smells, external findings, quality assessments.
QUALITY: Final = "quality"

#: What the project's own agents and people WROTE about the project: decisions, notes,
#: diagrams, changelogs, procedures. Written by `rag_service.knowledge_index`, and by nothing
#: in the analysis pipeline — which is why every registry derived from the pipeline missed it.
ARCHITECTURE_INSIGHTS: Final = "architecture_insights"

#: Alias for readers that care about the ROLE rather than the storage name.
KNOWLEDGE_COLLECTION: Final = ARCHITECTURE_INSIGHTS

#: Every collection a free-text search may read. Ordered for stable output, not by priority —
#: ordering between collections is decided by rank fusion, never by this tuple.
#:
#: A collection that is written must appear here or be excluded with a stated reason. There is
#: currently no exclusion: everything this product embeds is something a reader may want.
SEARCHABLE_COLLECTIONS: Final[tuple[str, ...]] = (
    CODE_ELEMENTS,
    ARCHITECTURE,
    QUALITY,
    ARCHITECTURE_INSIGHTS,
)

#: The collections the ANALYSIS fills (``analysis_worker.storage.LABEL_TO_COLLECTION``) — what a
#: re-analysis rebuilds, and so what "Clear analysis data" empties (ADR-180). The knowledge
#: collection is not here: rag-service writes it from the knowledge base, which a clear keeps.
#: `test_vector_collection_registry.py` derives this set from the analysis writer's map.
#:
#: What it does NOT cover: an overlay's points. Overlays are not vectorised — a scan of every
#: collection on the stand found 0 points under an `…::overlay/…` id (2026-09-28) — so a
#: project's points all carry its base id.
ANALYSIS_COLLECTIONS: Final[tuple[str, ...]] = (CODE_ELEMENTS, ARCHITECTURE, QUALITY)

#: What a row from each collection IS, in one word, for a reader deciding what to open. Used
#: by the evidence answer so an agent meeting `knowledge/decision/<hex>` is told it is reading
#: a written decision rather than a piece of parsed code.
_KIND_BY_COLLECTION: Final[dict[str, str]] = {
    CODE_ELEMENTS: "code",
    ARCHITECTURE: "structure",
    QUALITY: "finding",
    ARCHITECTURE_INSIGHTS: "knowledge",
}


def collection_kind(collection: str) -> str:
    """One-word description of what a collection holds, or the name itself if unknown.

    Falling back to the name rather than to `"unknown"` keeps a newly added collection
    readable in the answer while its entry here is still missing — an unlabelled row is worse
    than a roughly labelled one, and the gate catches the omission anyway.
    """
    return _KIND_BY_COLLECTION.get(collection, collection)
