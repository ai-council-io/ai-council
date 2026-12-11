"""Read a moved tracker out of the knowledge base, from a live stand's Neo4j, read-only.

A tracker that used to be a file under `docs/` is now one knowledge entry per section and per item,
plus an INDEX entry whose TABLE names those entries in the file's order. A gate that read the file
reads this instead: the table is the population, the entries' bodies joined by a blank line are the
text, and the parsers the file gate used run over that text unchanged.

The knowledge base is a running service, not a file in the checkout, so a gate built on this runs
where a stand is and SKIPS with the reason where there is none:

    AI_COUNCIL_STAND_NEO4J        default http://localhost:7474
    AI_COUNCIL_STAND_NEO4J_AUTH   default neo4j:password

What this does NOT do: it does not judge the tracker, and it cannot tell a stand that holds an OLD copy
of the entries from one that holds the current ones — it reads what the stand has. An address the
table names that the base does not hold is a failure (the index would send its reader nowhere); an
entry the base holds under the tracker's title prefix that the table does not name is a failure too,
because a piece outside the table is a piece no gate reads.
"""

from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.request
from typing import Any, NamedTuple

import pytest

NEO4J = os.getenv("AI_COUNCIL_STAND_NEO4J", "http://localhost:7474")
NEO4J_AUTH = os.getenv("AI_COUNCIL_STAND_NEO4J_AUTH", "neo4j:password")

_ADDRESS = re.compile(r"knowledge/(?:note|decision|changelog|diagram)/[0-9a-f]{32}")


class Tracker(NamedTuple):
    project_id: str
    addresses: list[str]
    text: str


def cypher(statement: str, parameters: dict[str, Any]) -> list[list[Any]]:
    request = urllib.request.Request(
        f"{NEO4J}/db/neo4j/tx/commit",
        data=json.dumps({"statements": [{"statement": statement, "parameters": parameters}]}).encode(),
        headers={"Content-Type": "application/json"},
    )
    token = base64.b64encode(NEO4J_AUTH.encode()).decode()
    request.add_header("Authorization", f"Basic {token}")
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310 — the stand's own Neo4j
        body = json.loads(response.read())
    if body.get("errors"):
        raise RuntimeError(f"neo4j refused the read: {body['errors']}")
    return [row["row"] for row in body["results"][0]["data"]]


def population(index_content: str, index: str) -> list[str]:
    """The addresses the index's TABLE names, in order, without the index itself."""
    seen: list[str] = []
    for line in index_content.splitlines():
        if not line.lstrip().startswith("|"):
            continue
        for address in _ADDRESS.findall(line):
            if address != index and address not in seen:
                seen.append(address)
    return seen


def read_tracker(index: str, what: str) -> Tracker:
    """The tracker the index at `index` names, or a skip with the reason where the stand lacks it."""
    try:
        found = cypher(
            "MATCH (k:KnowledgeEntry) WHERE k.fqn ENDS WITH $suffix AND k.deleted_at IS NULL "
            "RETURN k.project_id, coalesce(k.content, '')",
            {"suffix": index},
        )
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        pytest.skip(f"no stand Neo4j at {NEO4J} ({exc}); this gate reads the knowledge base")
    if not found:
        pytest.skip(
            f"this stand does not carry {index}, the index of the moved {what} — the gate runs on the "
            "stand that holds the ai_council project's knowledge"
        )
    project_id, index_content = str(found[0][0]), str(found[0][1])
    addresses = population(index_content, index)
    rows = cypher(
        "MATCH (k:KnowledgeEntry) WHERE k.project_id = $pid AND k.fqn IN $fqns AND k.deleted_at IS NULL "
        "RETURN k.fqn, coalesce(k.content, '')",
        {"pid": project_id, "fqns": [f"{project_id}::{a}" for a in addresses]},
    )
    by_address = {str(r[0]).split("::", 1)[1]: str(r[1]) for r in rows}
    missing = [a for a in addresses if a not in by_address]
    assert not missing, (
        f"the index's table names entries the knowledge base does not hold (live): {missing[:10]} — "
        "a reader following the index lands nowhere"
    )
    return Tracker(project_id, addresses, "\n\n".join(by_address[a].rstrip() for a in addresses))


def unlisted_by_title(tracker: Tracker, title_pattern: str) -> list[str]:
    """Entries whose title matches `title_pattern` (a Neo4j regex) that the index's table does not name."""
    rows = cypher(
        "MATCH (k:KnowledgeEntry) WHERE k.project_id = $pid AND k.deleted_at IS NULL "
        "AND k.title =~ $pattern RETURN k.fqn, k.title",
        {"pid": tracker.project_id, "pattern": title_pattern},
    )
    named = set(tracker.addresses)
    return [
        f"{str(fqn).split('::', 1)[1]} {str(title)[:80]}"
        for fqn, title in rows
        if str(fqn).split("::", 1)[1] not in named
    ]
