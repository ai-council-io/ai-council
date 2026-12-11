"""Which writer put a graph node there — the mark a project clear reads (ADR-180).

What this does NOT do:

* **It does not mark what was written before ADR-180.** Such nodes carry no mark, and a clear
  keeps them until the next full analysis rewrites (and so marks) them. That is deliberate: the
  mark decides what a clear may DELETE, and the only safe reading of "unmarked" is "keep".
* **It does not mark authored content.** Knowledge, conventions, review verdicts, dismissals,
  tickets and decisions are written by their own paths, never with this mark, so a clear
  cannot reach them.
* **It does not tell authored content from old analysis output.** Both are unmarked.
  :func:`authored_predicate` names the part of the unmarked side that is someone's work for
  certain — a governed label or a review's overlay node — and says nothing about the rest.

Why a mark on what the ANALYSIS wrote, rather than on what people authored: "Clear analysis
data" promised to keep the knowledge base and deleted every node with the project's id — on
ai_council, 2 601 knowledge entries, 92 conventions, 221 verdicts, 3 options (counted
2026-09-28; nothing was deleted). Marking the authored side instead would make every writer
that forgets its mark a writer whose data a clear destroys. Marking the derived side makes the
same slip leave stale data behind — recoverable, and the direction this project chose.

Shared because two services hold the two ends: analysis-worker stamps it on every node it
sends (``analysis_worker.storage.node_row``, the one place its nodes are built) and
graph-service's purge reads it.
"""

from __future__ import annotations

from ai_council_shared.graph_labels import GOVERNED_LABELS
from ai_council_shared.overlays import authored_overlay_predicate

#: Node property naming the writer that put the node in the graph.
ORIGIN_PROPERTY = "written_by"

#: Value the analysis pipeline (L1–L10, re-analysis, task and branch analysis, external
#: findings) writes — everything a re-analysis rebuilds, and nothing else.
ANALYSIS_ORIGIN = "analysis"


def analysis_origin_predicate(var: str) -> str:
    """Cypher fragment: true only for a node the analysis marked as its own.

    ``coalesce`` makes an unmarked node read as "not the analysis's", which is what keeps a
    clear from ever reaching content nobody marked.
    """
    return f"coalesce({var}.{ORIGIN_PROPERTY}, '') = '{ANALYSIS_ORIGIN}'"


def authored_predicate(var: str) -> str:
    """Cypher fragment: true for a node whose loss would lose someone's work.

    What it does NOT cover: content outside these two definitions that a person may still value
    — tickets, decision options, contradiction verdicts. It answers "is this certainly someone's
    work", so a purge report can say "holds authored content" without a list of labels typed
    here, and a report that says "none" means none of THESE, not nothing worth a look.

    Built from the two definitions the project already keeps, so neither is restated: the
    governed labels (``GOVERNED_LABELS``, derived from graph-service's guard predicates) and a
    review's overlay node (``OVERLAY_AUTHORED``).
    """
    governed = " OR ".join(f"{var}:{label}" for label in sorted(GOVERNED_LABELS))
    return f"({governed} OR {authored_overlay_predicate(var)})"
