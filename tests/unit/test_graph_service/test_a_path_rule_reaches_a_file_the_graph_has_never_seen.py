"""A `scope="path"` rule is delivered by the path alone (ADR-111).

## The gap, measured

`bind_convention` materialises `APPLIES_TO` edges against base `:Entity` nodes, so a rule
bound by conditions cannot reach a file that does not exist yet. Over 200 commits of this
repository (`knowledge/decision/e29b77d4651b4d01a4e4c59d37c8ddb7`): 29.4% of changed files
are new, 32.7% of those would match a live entity rule, so **9.6% of changed files silently
get no applicable rule** — and 14 of the 21 rules involved are MUST.

The silence is the defect. "This file has no rules" and "this file's rules could not be
found" are the same empty answer.

## What is asserted here, and why the fake cannot fake it

The delivery road is driven with a repository double that answers the path query and
NOTHING else — no entity resolution, no parent chain, no layers. If a path rule needed any
of those, the rule would not arrive and these tests would be red. That is the whole claim:
this road consults no entity, which is what lets it reach a file about to be created and
what stops it re-opening `Convention delivery: widen the entity end, never the convention
end` — there is no entity end here to widen.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.conventions import (
    PATH_CONVENTIONS_CYPHER,
    get_conventions_for_path,
)

PID = "11111111-1111-1111-1111-111111111111"


def _rule(name: str, globs: list[str], severity: str = "must") -> dict[str, Any]:
    """A row shaped as `PATH_CONVENTIONS_CYPHER` projects it.

    `path_globs` arrives as the JSON string the node stores — the same encoding
    `_build_convention_props` writes, so a mapper that forgot to parse it fails here
    rather than in production.
    """
    import json

    return {
        "fqn": f"convention/{name}",
        "name": name,
        "description": f"body of {name}",
        "severity": severity,
        "category": "architecture",
        "author_ids": "[]",
        "path_globs": json.dumps(globs),
        "content_hash": "h" * 64,
    }


class _Repo:
    """Answers ONLY the path query; every other delivery query comes back empty.

    Deliberate: it makes "the rule arrived" mean "it arrived without an entity",
    which is the property under test and the one a richer fake would hide.
    """

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.path_queries = 0

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if cypher == PATH_CONVENTIONS_CYPHER:
            self.path_queries += 1
            return self.rows
        return []


@pytest.mark.asyncio
class TestWhatReachesTheFile:
    async def test_a_rule_whose_glob_names_the_path_arrives(self) -> None:
        repo = _Repo([_rule("hooks-are-injected-or-fire-and-forget", ["scripts/hooks/**"])])

        out = await get_conventions_for_path(
            repo,  # type: ignore[arg-type]
            PID,
            "scripts/hooks/ai-council-conventions/context.sh",
        )

        assert [c["name"] for c in out] == ["hooks-are-injected-or-fire-and-forget"]

    async def test_a_file_the_graph_has_never_seen_still_gets_it(self) -> None:
        """The founding case. The repository double resolves no entity at all, which is
        exactly the state of a file the author is about to create."""
        repo = _Repo([_rule("hooks", ["scripts/hooks/**"])])

        out = await get_conventions_for_path(
            repo,  # type: ignore[arg-type]
            PID,
            "scripts/hooks/a-file-that-does-not-exist-yet.sh",
        )

        assert len(out) == 1

    async def test_a_rule_whose_glob_does_not_name_the_path_stays_away(self) -> None:
        """The control, and it is the one that matters: without it every test above
        would pass on an implementation that delivers every path rule to every file —
        which looks exactly like the feature working."""
        repo = _Repo([_rule("hooks", ["scripts/hooks/**"])])

        out = await get_conventions_for_path(
            repo, PID, "ui/src/App.tsx",  # type: ignore[arg-type]
        )

        assert out == []
        assert repo.path_queries == 1, "the path road must still have been asked"

    async def test_a_rule_with_no_globs_reaches_nobody(self) -> None:
        """Inert, not universal. Reading an empty list as "every path" would turn a
        half-written rule into a project-wide MUST on every file."""
        repo = _Repo([_rule("half-written", [])])

        out = await get_conventions_for_path(
            repo, PID, "anything/at/all.py",  # type: ignore[arg-type]
        )

        assert out == []


@pytest.mark.asyncio
class TestWhatTheRoadCosts:
    async def test_a_caller_with_no_path_does_not_ask_at_all(self) -> None:
        """`brief_me_on` on a module name, a diff entry with no path: there is nothing to
        match, and asking would fetch every path rule only to drop them."""
        repo = _Repo([_rule("hooks", ["**"])])

        out = await get_conventions_for_path(repo, PID, "")  # type: ignore[arg-type]

        assert out == []
        assert repo.path_queries == 0

    async def test_the_population_is_fetched_once_per_delivery(self) -> None:
        """Whole-then-filter is the design (Neo4j has no glob operator, and a regex
        predicate there can use no index — the shape that made rebind take 26 minutes).
        It is affordable only if it happens ONCE."""
        repo = _Repo([_rule("a", ["ui/**"]), _rule("b", ["ui/src/**"])])

        out = await get_conventions_for_path(
            repo, PID, "ui/src/App.tsx",  # type: ignore[arg-type]
        )

        assert {c["name"] for c in out} == {"a", "b"}
        assert repo.path_queries == 1
