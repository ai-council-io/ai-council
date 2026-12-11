"""graph-service's narrow read of a project's entries (`ListKnowledgeTitles`, KR-54, KR-55) as its readers' doubles
answer it — the payload built by the producer itself.

The rows are the caller's; the projection is the producer's: `produced_titles` runs graph-service's own
`knowledge.listing.list_knowledge_titles` over a store that answers ONLY the statement the producer writes, so a double
cannot outlive a change of the producer's shape — a property the producer stops collecting goes missing here too
(convention "A fixture standing in for another component's output is checked against that output").

Readers today: "Most-read knowledge" and the MCP Live feed (`rag_service.knowledge_access.knowledge_candidates`,
three of the four properties) and the hourly vector reconcile (`rag_service.knowledge_index._list_entries`, all
four — it keys each vector's freshness on the content hash). The reconcile also reads the revisions holding a text
(`ListKnowledgeRevisionTitles`) and the bodies of those it rebuilds (`GetKnowledgeRevisionBodies`, BR-4.5) — doubled
here the same way, by the producer's own functions over a store that answers only their statements.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.domain.knowledge.revision_select import chosen

#: A revision as the narrow read names it: address, the entry's fqn, title, type, content hash.
RevisionRow = tuple[str, str, str, str, str]

#: What the producer's statement collects for each entry, in its order: the title and the hash are the text the
#: reader's line sees (BR-4.4c), spelled by the one selection every reader of an entry's text splices.
TITLES_COLLECTED = f"collect([k.fqn, {chosen('title', 'text')}, k.type, {chosen('content_hash', 'text')}]) AS entries"


class TitlesProducerStore:
    """Answers the narrow read's statement as Neo4j would — and refuses any other, or another shape of it."""

    def __init__(self, entries: Sequence[tuple[str, str, str, str]]) -> None:
        self._entries = list(entries)

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        assert "// knowledge:titles" in cypher, f"the producer ran another statement: {cypher[:120]}"
        assert TITLES_COLLECTED in cypher, (
            "the narrow read no longer collects fqn, title, type and content_hash — this double answers what it used to"
        )
        return [{"entries": [list(entry) for entry in self._entries]}]


async def produced_titles(project_id: str, entries: Sequence[tuple[str, str, str, str]]) -> str:
    """The `json_payload` graph-service's own narrow read answers for these (fqn, title, type, content_hash)."""
    answer = await knowledge_listing.list_knowledge_titles(
        TitlesProducerStore(entries), knowledge_listing.ListingAsk(project_id=project_id),  # type: ignore[arg-type]
    )
    return json.dumps(answer)


class RevisionsProducerStore:
    """Answers the two revision reads' statements as Neo4j would — and refuses any other."""

    def __init__(self, revisions: Sequence[RevisionRow], bodies: dict[str, str] | None = None) -> None:
        self._revisions = list(revisions)
        self._bodies = dict(bodies or {})

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        if "// knowledge:revision-titles" in cypher:
            assert knowledge_listing.KNOWLEDGE_REVISION_TITLES_CYPHER.splitlines()[-1] in cypher, (
                "the revision read no longer collects address, fqn, title, type and content_hash"
            )
            return [{"revisions": [list(row) for row in self._revisions]}]
        assert cypher == knowledge_listing.KNOWLEDGE_REVISION_BODIES_CYPHER, f"the producer ran: {cypher[:120]}"
        return [{"revisions": [[address, self._bodies[address]] for address in params["revisions"]
                               if address in self._bodies]}]


async def produced_revision_titles(project_id: str, revisions: Sequence[RevisionRow]) -> str:
    """The `json_payload` graph-service's own revision read answers for these rows."""
    answer = await knowledge_listing.list_revision_titles(
        RevisionsProducerStore(revisions), knowledge_listing.ListingAsk(project_id=project_id),  # type: ignore[arg-type]
    )
    return json.dumps(answer)


async def produced_revision_bodies(project_id: str, bodies: dict[str, str], asked: Sequence[str]) -> str:
    """The `json_payload` graph-service's own body read answers for ``asked`` when the graph holds ``bodies``."""
    answer = await knowledge_listing.revision_bodies(
        RevisionsProducerStore((), bodies), project_id, list(asked),  # type: ignore[arg-type]
    )
    return json.dumps(answer)
