"""What the LIVE knowledge index actually contains — the axis nothing else measures.

## Why this file exists and `test_knowledge_retrieval_sweep.py` does not cover it

That sweep answers "what does this format achieve". It builds its knowledge documents from Neo4j
(`_knowledge_entries`: "title / type / content for every knowledge entry, straight from the
graph"), so **by construction it cannot see the state of the stored index**. Its numbers describe
the intent. Production can diverge from the intent arbitrarily far and every arm of that sweep
keeps reporting the same figures.

It diverged. Measured 2026-08-23 on the live local stand, before the fix in
`rag_service/knowledge_index.py`:

    points                                     2120
    indexed text length: median                 123      (a title, and nothing else)
    points that are `title | type` alone       1319      62.2 %
    entries with a body >= 2000 chars          1743
       ...of those, indexed at title only      1184

The nightly curation sweep re-indexed "stale" entries from `ListKnowledge` rows, which carry no
bodies, so it rewrote every stale entry without its body — and a body-less point then hashed equal
to its own freshness key and was judged fresh forever. A one-way ratchet, running nightly, and no
test in this repository looked at the result.

## What this asserts

The producer's promise, read off the producer rather than restated: `knowledge_point_text` joins
`title | type: X | content` and caps at `max_chars_for(architecture_insights)`. So an entry whose
BODY is long must have an indexed text at that cap. Anything shorter means the body did not reach
the index.

Sampled rather than exhaustive, and the sample is seeded, because the point is a rate, not a
witness: one healthy entry proves nothing about a base of two thousand.

## The population is what retrieval promises to find

Trusted entries only: live, and not a provisional machine draft. A draft (`provisional_until`) is
outside the trusted layer by design (`knowledge/decision/eaa3a75c…`) — the history seeder writes
them through the graph, and the nightly index sweep reads `list_knowledge`, which leaves them out,
so a draft carries no point unless something indexed it by another road. Counting them here made
this file red over 384 seeded changelog drafts on 2026-09-22 while every trusted long entry was at
the cap. Whether a draft may be SERVED is a read-path question, and it is held where it is decided,
not here.

## Deliberately NOT asserted

That the whole body is present. The cap is 512 characters and that is a measured decision of
ADR-080 (at 160 a body costs MRR; at 512 it earns R@50 0.708). An assertion expecting the body
length would fail on a correct system — see
`knowledge/decision/8bc7672c38a042d5ac5c270644c54998`, which records that trap because this
file's own "how to refute" section would otherwise have set it.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

import pytest
from ai_council_shared.embedding_text import max_chars_for
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION

QDRANT = os.environ.get("AI_COUNCIL_SWEEP_QDRANT", "http://localhost:6333")
NEO4J = os.environ.get("AI_COUNCIL_SWEEP_NEO4J", "http://localhost:7474")
NEO4J_AUTH = os.environ.get("AI_COUNCIL_SWEEP_NEO4J_AUTH", "neo4j:password")

#: A body this long cannot fit in the cap, so its point MUST be at the cap.
LONG_BODY = 2000

#: Below this share of long entries carrying a capped text, the index is not serving bodies.
#: Not a tuned number: a correct index has every long entry at the cap, so anything under 90 %
#: is a population of stripped points rather than a handful of unindexed writes.
HEALTHY_SHARE = 0.90


def _post(url: str, body: dict, headers: dict[str, str] | None = None) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
        return json.load(resp)


def _skip_unless_stand() -> None:
    try:
        urllib.request.urlopen(f"{QDRANT}/collections", timeout=5)  # noqa: S310
        urllib.request.urlopen(f"{NEO4J}/", timeout=5)  # noqa: S310
    except (urllib.error.URLError, OSError) as exc:
        pytest.skip(
            f"no live stand ({exc}) — this file measures a running index and has no fixture "
            f"form: a twenty-entry stub cannot show a population that has lost its bodies. "
            f"Bring the stack up, or set AI_COUNCIL_SWEEP_QDRANT / AI_COUNCIL_SWEEP_NEO4J.",
        )


def _indexed_lengths() -> dict[str, int]:
    out: dict[str, int] = {}
    offset = None
    while True:
        body: dict[str, object] = {"limit": 1000, "with_payload": ["fqn", "text"]}
        if offset is not None:
            body["offset"] = offset
        res = _post(f"{QDRANT}/collections/{KNOWLEDGE_COLLECTION}/points/scroll", body)["result"]
        for point in res["points"]:
            payload = point["payload"]
            out[str(payload.get("fqn") or "")] = len(payload.get("text") or "")
        offset = res.get("next_page_offset")
        if offset is None:
            return out


def _long_bodies() -> dict[str, int]:
    import base64

    token = base64.b64encode(NEO4J_AUTH.encode()).decode()
    res = _post(
        f"{NEO4J}/db/neo4j/tx/commit",
        {"statements": [{
            "statement":
                "MATCH (k:KnowledgeEntry) WHERE k.deleted_at IS NULL "
                "AND k.provisional_until IS NULL "
                "AND size(coalesce(k.content, '')) >= $n "
                "RETURN k.fqn AS fqn, size(k.content) AS n",
            "parameters": {"n": LONG_BODY},
        }]},
        {"Authorization": f"Basic {token}"},
    )
    rows = res["results"][0]["data"]
    return {str(r["row"][0]): int(r["row"][1]) for r in rows}


def test_entries_with_long_bodies_are_indexed_at_the_cap() -> None:
    """The live counterpart of the promise ADR-080 measured in the abstract."""
    _skip_unless_stand()

    cap = max_chars_for(KNOWLEDGE_COLLECTION)
    indexed = _indexed_lengths()
    long_bodies = _long_bodies()
    if not long_bodies:
        pytest.skip("no knowledge entry on this stand has a body long enough to test with")

    # FQNs are stored project-prefixed in the payload and bare in the graph.
    by_tail = {fqn.split("::")[-1]: n for fqn, n in indexed.items()}

    at_cap = missing = short = 0
    worst: list[tuple[str, int, int]] = []
    for fqn, body_len in long_bodies.items():
        tail = fqn.split("::")[-1]
        if tail not in by_tail:
            missing += 1
            continue
        if by_tail[tail] >= cap:
            at_cap += 1
        else:
            short += 1
            worst.append((tail, body_len, by_tail[tail]))

    share = at_cap / len(long_bodies)
    sample = "\n".join(
        f"    {t[:48]:<50} body={b:>6}  indexed={i:>4}" for t, b, i in sorted(worst)[:5]
    )
    assert share >= HEALTHY_SHARE, (
        f"{short} of {len(long_bodies)} entries with a body of {LONG_BODY}+ characters are "
        f"indexed with LESS than the {cap}-character cap, and {missing} have no point at all. "
        f"Their bodies are not in the index, so nothing can find them by anything the body "
        f"says — only by their title.\n{sample}\n"
        f"If this appeared after a nightly curation sweep, read "
        f"knowledge/decision/8bc7672c38a042d5ac5c270644c54998 before changing this test."
    )
