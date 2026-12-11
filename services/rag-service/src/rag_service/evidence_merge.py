"""What one piece of retrieved evidence is, and how two pieces of it combine (AF-21).

`ai_council_shared.ranking` answers "in what ORDER should these identities appear". This module answers
the question that sits immediately behind it and had no answer at all: **when two
retrievers found the same identity, what does the page say about it?**

## The defect this replaces

`ContextAssembler._fuse` keyed chunks by FQN and kept the first one it found:

```python
for key, score in fuse_ranked_sources(ranked):
    for source in ranked:
        chunk = indexed[source].get(key)
        if chunk is not None:
            chunk.relevance = score
            fused.append(chunk)
            break          # <-- the other source's chunk is dropped here
```

The two sources do not carry interchangeable text. `_graph_result_to_chunk` builds
structure — `"Class: pkg.mod.Thing"`, its properties, its edges — while
`_vector_result_to_chunk` carries the retrieved source text. So an FQN match traded the
text the vector search was performed for against a one-line type declaration, and
`generator._format_context` reads exactly one `content` per chunk, so the discarded body
never reached the model at all.

Two details made it worse than a coin toss:

* the survivor was always the graph chunk, decided by nothing more than `per_source` being
  populated graph-first and `dict` preserving insertion order;
* `fuse_ranked_sources` SUMS the contributions of agreeing sources, so the fused score
  rises with agreement — the stronger the agreement, the higher up the page went a chunk
  whose body had just been deleted *because* of that agreement.

## Why merging rather than emitting both chunks

Both restore the missing text. Merging is chosen because one fused score describes one
position: two chunks sharing a score break the correspondence between `relevance` and
place on the page, make `len(chunks)` stop counting retrieved items, and make
`evidence_answer._extract_sources` — which dedups citations by FQN a second time — quietly drop
one of the pair anyway. One identity, one row, all of its evidence.

The proto agreed with this before the code did: `SOURCE_TYPE_HYBRID` has existed in
`rag.proto` since the contract was written and no code path had ever produced it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = ["ContextChunk", "merge_evidence"]


@dataclass
class ContextChunk:
    """A single context fragment.

    ``sources`` names every retriever that found this identity, in the order their ranks
    earned it its position. ``source`` is the first of them, kept because it is what the
    proto mapping and the prompt header read; it is derived, never independent, and
    `test_assembler_fusion.py` pins `source == sources[0]` so the two cannot drift.
    """

    source: str        # "graph" or "vector" — the highest-ranking contributor
    content: str       # text content
    metadata: dict[str, Any] = field(default_factory=dict)
    relevance: float = 0.0
    sources: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.sources:
            self.sources = (self.source,)


def merge_evidence(chunks: Sequence[ContextChunk]) -> ContextChunk:
    """Combine the chunks that describe one identity into one chunk.

    ``chunks`` must arrive in the order their own rank earned — best first. That order
    decides which body the reader meets first and which metadata value wins a conflict,
    and it is the only defensible order available: it is the same evidence that decided
    the row's place on the page.

    A body that is already contained in an earlier body is not repeated. Exact duplicates
    happen (two sources can hold the same short declaration) and paying twice for them in
    a token budget the two halves share would be the same mistake, one layer down, as the
    module-structure block that used to be copied into every smell chunk.
    """
    if not chunks:  # pragma: no cover - callers only ever have contributors
        raise ValueError("merge_evidence needs at least one chunk")

    ordered_sources: list[str] = []
    bodies: list[str] = []
    metadata: dict[str, Any] = {}

    for chunk in chunks:
        for source in chunk.sources or (chunk.source,):
            if source and source not in ordered_sources:
                ordered_sources.append(source)

        body = chunk.content.strip()
        if body and not any(body in kept for kept in bodies):
            bodies.append(body)

        for key, value in chunk.metadata.items():
            # An earlier contributor wins, but only if it actually said something: a
            # present-but-empty key is not knowledge, and letting it shadow a later value
            # would lose `file_path` whenever the structural side omitted it.
            if value in (None, "") or key in metadata and metadata[key] not in (None, ""):
                metadata.setdefault(key, value)
            else:
                metadata[key] = value

    return ContextChunk(
        source=ordered_sources[0] if ordered_sources else chunks[0].source,
        content="\n\n".join(bodies),
        metadata=metadata,
        relevance=chunks[0].relevance,
        sources=tuple(ordered_sources),
    )
