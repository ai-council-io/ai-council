"""A path anchor that names no file says where a file of that NAME lies (defect eb3d62c3).

Measured 2026-11-16 on keycloak, re-measured 2026-11-18: the anchor
`services/src/main/java/org/keycloak/protocol/oidc/grants/OAuth2GrantType.java` answered "no match",
and the author concluded that a path cannot anchor a Java file — the only spelling that worked was
an anchored regex over the class FQN. The verdict was TRUE: the file lives in
`server-spi-private/…`, and that path binds (2 nodes, `file/` and `java_file/`). What the answer
lacked was the one fact that turns "no match" into a one-line repair: where a file of that name is.

The fact is computed on the answer, never stored beside the verdict: a file moves, and a stored
"it is over there" would read exactly like a fresh one.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.anchor_whereabouts import (
    WHEREABOUTS_KEY,
    file_name_of,
    files_named_cypher,
    with_whereabouts,
)
from graph_service.domain.pattern_bindings import BOUND, NO_MATCH, TOPIC_WORD, PatternBinding

PID = "12e860e7-5b33-4bdf-969b-978719d3c8af"
WRONG = "services/src/main/java/org/keycloak/protocol/oidc/grants/OAuth2GrantType.java"
RIGHT = "keycloak/server-spi-private/src/main/java/org/keycloak/protocol/oidc/grants/OAuth2GrantType.java"


class _Graph:
    """Holds `:File` paths and answers the one query the module asks, by name, as Neo4j would."""

    def __init__(self, paths: list[str], *, fails: bool = False) -> None:
        self.paths = paths
        self.fails = fails
        self.asked: list[dict[str, Any]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        assert cypher == files_named_cypher(), cypher
        self.asked.append(params)
        if self.fails:
            raise RuntimeError("neo4j is restarting")
        name = params["name"]
        hits = sorted(p for p in self.paths if p.rsplit("/", 1)[-1] == name)
        return [{"path": p} for p in hits[: params["limit"]]]


def _dead(pattern: str) -> PatternBinding:
    return PatternBinding(pattern=pattern, matched=0, verdict=NO_MATCH)


@pytest.mark.asyncio
async def test_the_keycloak_anchor_is_told_where_its_file_lies() -> None:
    graph = _Graph([RIGHT, "keycloak/services/src/main/java/org/keycloak/x/Other.java"])

    [row] = await with_whereabouts(graph, PID, [_dead(WRONG)])  # type: ignore[arg-type]

    assert row["verdict"] == NO_MATCH
    assert row[WHEREABOUTS_KEY] == [RIGHT]
    assert graph.asked[0]["pid"] == PID


@pytest.mark.asyncio
async def test_a_live_anchor_and_a_topic_word_ask_nothing() -> None:
    graph = _Graph([RIGHT])
    rows = await with_whereabouts(graph, PID, [  # type: ignore[arg-type]
        PatternBinding(pattern=RIGHT, matched=2, verdict=BOUND),
        PatternBinding(pattern="keycloak/services/", matched=900, verdict=TOPIC_WORD),
    ])

    assert all(WHEREABOUTS_KEY not in row for row in rows)
    assert graph.asked == []


@pytest.mark.asyncio
async def test_an_anchor_on_a_branch_is_not_sent_elsewhere() -> None:
    """ADR-134: its file exists on a live branch — there is nothing to repair."""
    graph = _Graph([RIGHT])
    on_branch = PatternBinding(pattern=WRONG, matched=0, verdict=NO_MATCH, on_branches=("PROJ-1",))

    [row] = await with_whereabouts(graph, PID, [on_branch])  # type: ignore[arg-type]

    assert WHEREABOUTS_KEY not in row
    assert graph.asked == []


@pytest.mark.asyncio
async def test_a_name_no_file_carries_gets_no_line() -> None:
    graph = _Graph([RIGHT])

    [row] = await with_whereabouts(graph, PID, [_dead("services/src/Nowhere.java")])  # type: ignore[arg-type]

    assert WHEREABOUTS_KEY not in row, "an empty list would read as 'looked, and here it is: nothing'"


@pytest.mark.asyncio
async def test_a_stale_verdict_does_not_point_at_the_anchor_s_own_file() -> None:
    """A stored `no_match` older than the file: the file found IS the anchor's — not 'elsewhere'."""
    graph = _Graph([RIGHT])

    [row] = await with_whereabouts(graph, PID, [_dead(RIGHT)])  # type: ignore[arg-type]

    assert WHEREABOUTS_KEY not in row


@pytest.mark.asyncio
async def test_a_failed_lookup_leaves_the_verdict_and_says_nothing_more() -> None:
    graph = _Graph([RIGHT], fails=True)

    [row] = await with_whereabouts(graph, PID, [_dead(WRONG)])  # type: ignore[arg-type]

    assert row["verdict"] == NO_MATCH
    assert WHEREABOUTS_KEY not in row


@pytest.mark.parametrize(
    ("pattern", "name"),
    [
        (WRONG, "OAuth2GrantType.java"),
        ("**/repository.py", "repository.py"),
        ("/services/foo/bar.py", "bar.py"),
        # not a path to a file: no separator, a directory, a regex, a dotted module
        ("OAuth2GrantType", ""),
        ("services/graph-service/", ""),
        (".*Repository\\.java", ""),
        ("^java_class/org\\.keycloak\\.X$", ""),
        ("graph_service.domain.knowledge", ""),
        ("services/*.py", ""),
    ],
)
def test_only_a_path_to_a_named_file_is_looked_up(pattern: str, name: str) -> None:
    assert file_name_of(pattern) == name
