"""A convention's bindings are replaced in ONE statement: a reader sees the old set or the new, never none.

Measured 2026-09-30 on the stand (a sampler every 3 s on keycloak/keycloak): the rule "Cache and
derived copy: publication is atomic, invalidation is complete" had no `APPLIES_TO` at all for ~3 s at
the end of an analysis (21:54:54Z → 21:54:57Z). `bind_convention` deleted every binding of the rule
in one statement and created the new ones in the next, so every read in between answered "no rule
applies to this class" — the same class of gap the layer store had (`analysis_worker.storage.
_sweep_layer_edges`), one writer over.

One statement is one transaction in Neo4j, and a reader outside it sees either what was committed
before or what was committed after. The unit half pins the shape against a double that records what
the repository is asked; `tests/integration/test_context_and_rebind_cypher.py` runs the rebind on a
real Neo4j.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain import conventions

PID = "11111111-1111-1111-1111-111111111111"
RULE = f"{PID}::convention/cache-and-derived-copy"


class _Repo:
    def __init__(self) -> None:
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.asked.append((cypher, params))
        return [{"bound": 2}]


@pytest.mark.asyncio
async def test_the_old_bindings_go_in_the_statement_that_writes_the_new() -> None:
    repo = _Repo()
    match_cypher, params = conventions._build_match_cypher(
        {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "java_class/org.acme.Gzip"}]}, PID,
    )

    bound = await conventions._create_binding_edges(repo, RULE, match_cypher, params)  # type: ignore[arg-type]

    assert bound == 2
    assert len(repo.asked) == 1, (
        f"the bindings were replaced in {len(repo.asked)} statements — between the delete and the "
        "create every reader sees the rule bound to nothing"
    )
    [(statement, sent)] = repo.asked
    deleted_at = statement.find("DELETE")
    created_at = statement.find("CREATE (c)-[:APPLIES_TO")
    assert 0 <= deleted_at < created_at, f"the old bindings are removed before the new are written: {statement}"
    assert "APPLIES_TO" in statement[:created_at], "…and what is removed is the rule's own bindings"
    assert sent["conv_fqn"] == RULE
