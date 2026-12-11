"""An in-memory Neo4j for the branch-inference cache, driven by the statements graph-service runs.

The cache's rules — when conditions are written, when records are dropped, what ``landed`` means —
live in ``graph_service.domain.branch_inference``. A test on the other side of the wire (the
sweep) needs a cache that REMEMBERS across passes, and a fake that re-implemented those rules would
be written by the same hand that holds the belief under test. So this double keeps no rule of its
own: it executes each statement the real domain function sends, recognised by the sentinel line
the statement carries, and the domain decides which statements to send.

What it does not model: Cypher itself. Each sentinel maps to the one effect its statement has on
these two labels, and a statement it does not recognise raises rather than answering nothing — a
new statement must be taught here before a test can pass through it.
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from typing import Any

_PREFIX = "// branch-inference:"


def _sentinel(cypher: str) -> str:
    for line in cypher.splitlines():
        if line.strip().startswith(_PREFIX):
            return line.strip()[len(_PREFIX):]
    msg = f"not a branch-inference statement: {cypher[:80]!r}"
    raise AssertionError(msg)


class InferenceGraph:
    """``:BranchInference`` by fqn and ``:BranchSweepState`` by fqn, and nothing else."""

    def __init__(self) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        self.states: dict[str, dict[str, Any]] = {}
        self.statements: list[str] = []

    @contextlib.asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[InferenceGraph]:
        yield self

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        name = _sentinel(cypher)
        self.statements.append(name)
        scope = (params.get("project_id"), params.get("repo_id"))
        mine = [
            fqn for fqn, rec in self.records.items()
            if (rec["project_id"], rec["repo_id"]) == scope
        ]
        if name == "read":
            rows = [self.records[fqn] for fqn in mine]
            return sorted(
                (
                    {k: r.get(k) for k in (
                        "name", "branch_tip", "parent", "hops", "answered_at", "tip_since",
                    )}
                    for r in rows
                ),
                key=lambda r: r["name"],
            )
        if name == "state":
            state = self.states.get(params["fqn"])
            return [dict(state)] if state is not None else []
        if name == "write":
            for row in params["rows"]:
                self.records[row["fqn"]] = dict(row["props"])
            return [{"written": len({row["fqn"] for row in params["rows"]})}]
        if name == "drop-stale":
            gone = [fqn for fqn in mine if self.records[fqn]["name"] not in params["names"]]
            for fqn in gone:
                del self.records[fqn]
            return [{"dropped": len(gone)}]
        if name == "drop-foreign":
            for fqn in mine:
                del self.records[fqn]
            return [{"dropped": len(mine)}]
        if name == "write-state":
            keys = ("project_id", "repo_id", "default_branch", "shallow", "recipe", "landed")
            self.states[params["fqn"]] = {k: params[k] for k in keys}
            return [{"fqn": params["fqn"]}]
        msg = f"the double does not know the statement {name!r} — teach it before relying on it"
        raise AssertionError(msg)

    def names(self, project_id: str, repo_id: str) -> set[str]:
        """The branch names this repository holds an answer for."""
        return {
            rec["name"] for rec in self.records.values()
            if (rec["project_id"], rec["repo_id"]) == (project_id, repo_id)
        }
