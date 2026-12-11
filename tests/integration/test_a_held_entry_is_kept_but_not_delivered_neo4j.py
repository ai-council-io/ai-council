"""A held entry, against a real graph: saved, readable by address, not delivered, listed only on request (HK-D25).

The unit gate proves every delivery statement CARRIES `held_reason IS NULL`; only a real store proves the term
does what it says on a node that has the property and on one that does not (`IS NULL` over an absent property),
and that the write leaves the stamp the reads look for. A trusted twin bound to the same code is the control:
delivery that returns neither entry is a broken probe, not a held entry kept out.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.held import HELD_REASON, EntryLayer
from graph_service.domain.knowledge.entries import create_knowledge
from graph_service.domain.knowledge.listing import ListingLayers, list_knowledge
from graph_service.domain.knowledge.reads import get_knowledge, get_knowledge_for_entity
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "48484848-4848-4848-4848-484848484848"
CLASS_FQN = f"{PID}::billing.ledger.LedgerWriter"
REASON = "the author's branch was not measured; the entry names code and the author codes elsewhere"


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _write(repo: Neo4jRepository, title: str, layer: EntryLayer) -> str:
    await repo.upsert_node("Class", CLASS_FQN, {"name": "LedgerWriter", "project_id": PID})
    written = await create_knowledge(
        repo, PID, "note", title, f"{title}: LedgerWriter flushes before commit.",
        affected_patterns=["LedgerWriter"], layer=layer,
    )
    return str(written["fqn"])


@pytest.mark.asyncio
async def test_a_held_entry_is_saved_with_its_reason(graph_repo: Neo4jRepository) -> None:
    fqn = await _write(graph_repo, "Held claim", EntryLayer(held_reason=REASON))
    entry = await get_knowledge(graph_repo, PID, fqn)
    assert entry.get(HELD_REASON) == REASON, "a held entry read by its address must say why it is held"
    assert entry.get("held_at")


@pytest.mark.asyncio
async def test_delivery_serves_the_trusted_twin_and_never_the_held_one(graph_repo: Neo4jRepository) -> None:
    held = await _write(graph_repo, "Held claim", EntryLayer(held_reason=REASON))
    trusted = await _write(graph_repo, "Trusted claim", EntryLayer())
    delivered = {e["fqn"] for e in await get_knowledge_for_entity(graph_repo, PID, CLASS_FQN)}
    assert trusted in delivered, "the control: delivery reaches the code both entries are bound to"
    assert held not in delivered


@pytest.mark.asyncio
async def test_a_listing_names_a_held_entry_only_when_asked(graph_repo: Neo4jRepository) -> None:
    held = await _write(graph_repo, "Held claim", EntryLayer(held_reason=REASON))
    trusted = await _write(graph_repo, "Trusted claim", EntryLayer())
    default = {e["fqn"] for e in (await list_knowledge(graph_repo, PID))["entries"]}
    assert trusted in default
    assert held not in default
    asked = {
        e["fqn"]: e for e in (await list_knowledge(graph_repo, PID, layers=ListingLayers(include_held=True)))["entries"]
    }
    assert {held, trusted} <= set(asked)
    assert asked[held][HELD_REASON] == REASON
    assert HELD_REASON not in asked[trusted]


#: The branches the writer's working trees reported on — kept with a hold by the table for the review (HK-D25).
AUTHOR_LINES = ("feat/x", "feat/y")


async def _write_conditional(repo: Neo4jRepository, title: str, patterns: list[str]) -> dict[str, object]:
    await repo.upsert_node("Class", CLASS_FQN, {"name": "LedgerWriter", "project_id": PID})
    return await create_knowledge(
        repo, PID, "note", title, f"{title}: a plan for the team.", affected_patterns=patterns,
        layer=EntryLayer(held_reason=REASON, hold_only_if_bound=True, line_unmeasured="no session was named",
                         held_author_lines=AUTHOR_LINES),
    )


@pytest.mark.asyncio
async def test_a_conditional_hold_on_an_entry_tied_to_code_stays(graph_repo: Neo4jRepository) -> None:
    """HK-D25's table: unmeasured line, a writer who codes elsewhere, an entry tied to code — held."""
    answer = await _write_conditional(graph_repo, "Tied claim", ["LedgerWriter"])
    entry = await get_knowledge(graph_repo, PID, str(answer["fqn"]))
    assert answer.get(HELD_REASON) == REASON
    assert entry.get(HELD_REASON) == REASON, "the node keeps the hold the answer reported"
    assert answer.get("held_author_lines") == list(AUTHOR_LINES)
    assert entry.get("held_author_lines") == list(AUTHOR_LINES), "a read by address names the lines kept for review"
    listed = (await list_knowledge(graph_repo, PID, layers=ListingLayers(include_held=True)))["entries"]
    assert [e.get("held_author_lines") for e in listed if e["fqn"] == answer["fqn"]] == [list(AUTHOR_LINES)]
    assert str(answer["fqn"]) not in {e["fqn"] for e in await get_knowledge_for_entity(graph_repo, PID, CLASS_FQN)}


@pytest.mark.asyncio
async def test_a_conditional_hold_on_an_entry_tied_to_nothing_is_released(graph_repo: Neo4jRepository) -> None:
    """The same writer, an entry naming no code: knowledge of the project — not held, listed, and marked."""
    answer = await _write_conditional(graph_repo, "Untied plan", [])
    rows = await graph_repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.held_reason AS held, k.held_at AS at, "
        "k.line_unmeasured AS mark, k.held_author_lines AS lines", fqn=str(answer["fqn"]),
    )
    assert rows == [{"held": None, "at": None, "mark": "no session was named", "lines": None}]
    assert HELD_REASON not in answer
    assert answer.get("line_unmeasured") == "no session was named"
    assert str(answer["fqn"]) in {e["fqn"] for e in (await list_knowledge(graph_repo, PID))["entries"]}


REPO = "49494949-4949-4949-4949-494949494949"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
BETWEEN = "this session read knowledge of branches that are not one line (feat/x, feat/y)"


async def _held_between_lines(repo: Neo4jRepository) -> str:
    """An entry held between two unrelated lines, on a project whose graph has those lines (HK-D25)."""
    from graph_service.domain.branches import upsert_branch

    await upsert_branch(repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True)
    for name in ("feat/x", "feat/y", "feat/z"):
        await upsert_branch(repo, project_id=PID, repo_id=REPO, name=name)
    await repo.upsert_node("Class", CLASS_FQN, {"name": "LedgerWriter", "project_id": PID})
    written = await create_knowledge(
        repo, PID, "note", "Between lines", "Between lines: LedgerWriter flushes before commit.",
        affected_patterns=["LedgerWriter"], author_ids=[AUTHOR],
        layer=EntryLayer(held_reason=BETWEEN, held_lines=("feat/x", "feat/y"), line_unmeasured="no tree"),
    )
    assert written.get("held_lines") == ["feat/x", "feat/y"], "the write must answer with the lines it stored"
    return str(written["fqn"])


async def _choose(repo: Neo4jRepository, fqn: str, line: str) -> dict[str, object]:
    from graph_service.domain.anchors import BranchAnchor
    from graph_service.domain.knowledge.lifecycle import MoveAsk, move_knowledge

    return await move_knowledge(repo, PID, fqn, MoveAsk(
        anchors=[BranchAnchor(repo_id=REPO, branch=line, commit_sha="")], caller_user_id=AUTHOR,
        caller_may_move_any=False, chosen_line=line,
    ))


async def _stored_hold(repo: Neo4jRepository, fqn: str) -> tuple[object, object, object]:
    [row] = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.held_reason AS r, k.held_at AS a, k.held_lines AS l", fqn=fqn,
    )
    return row["r"], row["a"], row["l"]


@pytest.mark.asyncio
async def test_an_entry_held_between_lines_takes_the_chosen_line_and_lifts_the_hold(
    graph_repo: Neo4jRepository,
) -> None:
    fqn = await _held_between_lines(graph_repo)
    entry = await get_knowledge(graph_repo, PID, fqn)
    assert entry.get("held_lines") == ["feat/x", "feat/y"], "a read by address names the lines it offers"

    result = await _choose(graph_repo, fqn, "feat/y")

    assert result["hold_released"] is True
    assert result["anchored_branches"] == ["feat/y"]
    assert await _stored_hold(graph_repo, fqn) == (None, None, None)
    assert HELD_REASON not in await get_knowledge(graph_repo, PID, fqn)
    [mark] = await graph_repo.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.line_unmeasured AS m", fqn=fqn)
    assert mark["m"] == "no tree", "the writer's line was still not measured: the mark stays on the node"


@pytest.mark.asyncio
async def test_a_line_the_entry_does_not_offer_changes_nothing(graph_repo: Neo4jRepository) -> None:
    """The control: a real branch of the project that the entry did not offer is refused, the hold stays whole."""
    from graph_service.domain.knowledge.lifecycle import KnowledgeMoveRefused

    fqn = await _held_between_lines(graph_repo)
    before = await _stored_hold(graph_repo, fqn)

    with pytest.raises(KnowledgeMoveRefused):
        await _choose(graph_repo, fqn, "feat/z")

    assert await _stored_hold(graph_repo, fqn) == before
    assert before[0] == BETWEEN
