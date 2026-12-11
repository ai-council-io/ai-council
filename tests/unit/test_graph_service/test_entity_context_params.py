"""Every cypher `get_entity_context` runs must receive every parameter it names.

## The live defect this was written for

`entity-context` had been returning 500 since the branch-scoping commit (ADR-061). That commit
gave `ENTITY_CONVENTIONS_CYPHER` a `$pids` parameter — the reader's project scopes — and updated
the conventions-delivery call site, but not `entity.get_entity_context`, which still passed
`{fqn, pid, uid}`.

Neo4j answered `ParameterMissing: Expected parameter(s): pids`, `asyncio.gather` propagated it,
and the RPC failed. The damage did not stop there: the repeated INTERNAL errors opened the
api-gateway's pybreaker on the GRAPH channel, so every graph-bound request — including
`store_knowledge` writes that had nothing to do with entity context — began failing fast with
503. One unpassed parameter took out the knowledge base.

## Why a parameter gate rather than one more assertion

The failure mode is structural: a shared cypher gains a parameter, and one of its call sites is
not in the change. Nothing about that is visible in a review of either file alone, and it is the
same shape as the provenance columns AM-10.1 returned and `_entry_from_row` dropped.

So this test derives the requirement instead of restating it: it reads the `$placeholders` out of
whatever cypher the function actually executes and fails if the call site did not supply one.
A cypher added tomorrow is covered without anyone remembering this file exists.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

#: `$name` in a cypher string. Excludes `$$` and property-map syntax, neither of which this
#: codebase's cyphers use.
_PLACEHOLDER = re.compile(r"\$([a-zA-Z_][a-zA-Z0-9_]*)")


class _ParamCheckingRepo:
    """A repository that refuses a query whose placeholders are not all supplied.

    Mirrors what Neo4j does — `ParameterMissing` — but at unit-test speed and with the offending
    parameter named, so a failure here reads as the fix rather than as a stack trace.
    """

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        needed = set(_PLACEHOLDER.findall(cypher))
        missing = needed - set(params)
        if missing:
            raise AssertionError(
                f"cypher needs {sorted(missing)} but the call site passed "
                f"{sorted(params)}; first 90 chars: {cypher[:90]!r}",
            )
        self.seen.append(cypher)
        return []


class TestEveryParameterIsSupplied:
    @pytest.mark.asyncio
    async def test_get_entity_context_supplies_every_placeholder(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from graph_service.domain import entity

        repo = _ParamCheckingRepo()
        # `resolve_fqn` and the knowledge sub-call do their own queries through other paths;
        # this test is about the parameter contract of the gathered cyphers.
        monkeypatch.setattr(entity, "resolve_fqn", _fake_resolve)
        monkeypatch.setattr(entity, "get_knowledge_for_entity", _fake_knowledge)

        await entity.get_entity_context(
            repo,  # type: ignore[arg-type]
            "p-1",
            "p-1::python_class/x.Thing",
            caller_user_id="u-1",
        )

        # Sanity: the gate is only meaningful if the queries actually ran.
        assert len(repo.seen) >= 9, (
            f"expected the gathered cyphers to run, saw {len(repo.seen)}"
        )

    @pytest.mark.asyncio
    async def test_the_gate_itself_catches_a_missing_parameter(self) -> None:
        """A gate that cannot fail proves nothing — this is the mutation, run inline."""
        repo = _ParamCheckingRepo()
        with pytest.raises(AssertionError, match="pids"):
            await repo.query("MATCH (n) WHERE n.project_id IN $pids RETURN n", pid="p-1")


async def _fake_resolve(fqn: str, project_id: str, repo: Any) -> str:
    del project_id, repo
    return fqn


async def _fake_knowledge(
    repo: Any, project_id: str, fqn: str, caller_user_id: str = "",
) -> list[dict[str, Any]]:
    del repo, project_id, fqn, caller_user_id
    return []
