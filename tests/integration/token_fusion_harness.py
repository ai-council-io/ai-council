"""Shared machinery for the token-path columns (AM-13.2.b).

Two files measure the same three columns — lexical, token, RRF-fused — on two corpora:
`test_retrieval_token_fusion.py` (prose questions, snake_case Python) and
`test_retrieval_token_identifiers.py` (identifier-shaped questions, camelCase TypeScript).

The machinery lives here rather than being copied, because two seeding defects were already
found and fixed once each, and both were invisible while they were wrong:

* `node.name` is EMPTY on every node the plugins emit — the name lives in
  `properties["name"]`. Reading the attribute silently sent `search_tokens` down its FQN-tail
  fallback, so the column measured path scaffolding instead of identifiers.
* layers RE-EMIT the same FQN, and the later copy carries no name. Neo4j never sees that
  (`upsert_node` merges by FQN) but Qdrant would, so the same entity came back repeatedly and
  the repeats occupied slots inside the scoring window — unfair to exactly one column.

A duplicated fix is a fix someone has to remember twice. Whatever the next defect is, fixing it
here fixes both corpora.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ai_council_eval.scoring import QuestionScore, Summary, aggregate, score_question
from ai_council_plugins.runner import run_analysis
from ai_council_shared.identifier_tokens import stamp_search_tokens
from analysis_worker.serialization import stringify_properties
from graph_service.domain.search import search_entities
from qdrant_client.models import Distance, PointStruct, VectorParams

if TYPE_CHECKING:
    from collections.abc import Sequence

    from graph_service.repository import Neo4jRepository
    from qdrant_client import AsyncQdrantClient
    from vector_service.repository import QdrantRepository

#: The window the retrievers are asked for. Wider than the largest reported k, so a corpus's
#: own recall@10 is never capped by the request size.
FETCH_LIMIT = 30

#: One dimension. `text_search` is a payload filter and never reads a vector, so the value
#: cannot influence any number these files produce. Contrast the vector column, which SKIPS
#: rather than stub its embedder — there the model is the thing being measured.
DUMMY_DIM = 1


def analysed_nodes(project_dir: Path, project_id: str, language: str) -> list[Any]:
    """Every node the real analysis produces, ONE per FQN, named copy winning.

    See the module docstring for why the deduplication is load-bearing rather than tidy.
    """
    results = run_analysis(project_dir, project_id, [language])
    by_fqn: dict[str, Any] = {}
    for layer_result in results.values():
        for node in (layer_result.nodes if layer_result and layer_result.nodes else []):
            existing = by_fqn.get(node.fqn)
            if existing is None or (
                not (existing.properties or {}).get("name")
                and (node.properties or {}).get("name")
            ):
                by_fqn[node.fqn] = node
    return list(by_fqn.values())


def seed_graph(
    repo: Neo4jRepository,
    nodes: Sequence[Any],
    project_id: str,
    loop: asyncio.AbstractEventLoop,
) -> None:
    """Upsert the analysed nodes into Neo4j, as the pipeline does."""
    for node in nodes:
        # As the product stores it: the one serializer the analysis writes through, which encodes
        # lists and maps (L9 `offenders`) that Neo4j would refuse raw.
        props: dict[str, object] = dict(stringify_properties(node.properties))
        props["project_id"] = project_id
        loop.run_until_complete(
            repo.upsert_node(label=node.label, fqn=node.fqn, properties=props),
        )


def seed_tokens(
    client: AsyncQdrantClient,
    repo: QdrantRepository,
    nodes: Sequence[Any],
    project_id: str,
    collection: str,
    loop: asyncio.AbstractEventLoop,
) -> None:
    """Create the collection, the real text index, and one point per node.

    The payload is stamped by `ai_council_shared.identifier_tokens.stamp_search_tokens` —
    the production function, not a reimplementation — reading `properties["name"]`. It stamps
    BOTH token fields; assigning only `search_tokens` here left every long query, which routes
    to the prefix field, matching nothing.
    """
    loop.run_until_complete(client.create_collection(
        collection_name=collection,
        vectors_config=VectorParams(size=DUMMY_DIM, distance=Distance.COSINE),
    ))
    loop.run_until_complete(repo.ensure_text_index(collection))

    points = []
    for index, node in enumerate(nodes):
        payload: dict[str, Any] = {
            "fqn": node.fqn,
            "project_id": project_id,
            "name": (node.properties or {}).get("name") or "",
        }
        stamp_search_tokens(payload)
        points.append(PointStruct(id=index, vector=[0.0], payload=payload))

    loop.run_until_complete(
        client.upsert(collection_name=collection, points=points, wait=True),
    )


def lexical_rank(
    repo: Neo4jRepository,
    project_id: str,
    question: str,
    loop: asyncio.AbstractEventLoop,
) -> list[str]:
    found = loop.run_until_complete(
        search_entities(repo, project_id=project_id, query=question, limit=FETCH_LIMIT),
    )
    return [str(row["fqn"]) for row in found["results"]]


def token_rank(
    repo: QdrantRepository,
    project_id: str,
    collection: str,
    question: str,
    loop: asyncio.AbstractEventLoop,
) -> list[str]:
    rows = loop.run_until_complete(
        repo.text_search(collection, question, project_id=project_id, limit=FETCH_LIMIT),
    )
    return [str(row.get("fqn") or "") for row in rows]


def score_all(
    ranked_by_question: dict[str, list[str]],
    corpus: Any,
) -> tuple[Summary, dict[str, QuestionScore]]:
    scores = [
        score_question(
            question_id=q.id,
            ranked=ranked_by_question[q.id],
            gold=q.gold,
            ks=corpus.ks,
            kind=q.kind,
        )
        for q in corpus.questions
    ]
    return aggregate(scores), {s.question_id: s for s in scores}


def print_columns(
    title: str,
    corpus: Any,
    summaries: dict[str, Summary],
    per_question: dict[str, dict[str, QuestionScore]],
) -> None:
    """Print the comparison so a run needs no manual interpretation.

    Per-question MRR as well as the aggregate: an average hides one question collapsing while
    another improves, which is what a ranking bug looks like from the outside.
    """
    names = list(summaries)
    print(f"\n--- {title} ---")
    header = "".join(f"{name:>10}" for name in names)
    print(f"{'metric':<12}{header}")
    for k in sorted(next(iter(summaries.values())).recall_at):
        row = "".join(f"{summaries[n].recall_at[k]:>10.3f}" for n in names)
        print(f"recall@{k:<6}{row}")
    print(f"{'MRR':<12}" + "".join(f"{summaries[n].mrr or 0:>10.3f}" for n in names))
    print("\nper question (MRR):")
    for question in corpus.questions:
        row = "".join(f"{per_question[n][question.id].mrr:>10.3f}" for n in names)
        print(f"  {question.id:<38}{row}")
