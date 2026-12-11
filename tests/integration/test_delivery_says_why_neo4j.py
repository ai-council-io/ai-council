"""A delivered entry says what it has to do with the file in front of the reader.

Measured 2026-08-23, across three sessions working the same question for a night: **delivery
never failed**. The answer to what we were all getting wrong reached one session's context at
22 % of its path and another's at 57 %, twice each, verbatim and with the exact figure. Neither
recognised it. What both arrivals lacked was not accuracy and not timing — it was a phrase
saying what the content had to do with the work in hand. Correct text sitting next to your file,
not addressed to it, is read as background.

The address was already computed. Every linker records the author anchor that matched on the
``:DOCUMENTS`` edge as ``r.patterns`` — 20 673 of 28 515 live edges carry one — and both
delivery queries dropped it, one hop before the surface that renders them.

Against a real database rather than a fake, for the reason the collapse tests next door are:
the behaviour IS the Cypher. A fake would return whatever this author expected, and the two
things most likely to be wrong here — that a pattern comprehension survives ``DISTINCT`` and
``LIMIT``, and that it does not disturb the branch-scope splice — are properties of Neo4j.
"""
from __future__ import annotations

from collections.abc import AsyncGenerator
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.knowledge.queries import DELIVERY_BODY_BUDGET, DELIVERY_CANDIDATES
from graph_service.domain.knowledge.reads import get_knowledge_for_entities, get_knowledge_for_entity
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "22222222-2222-2222-2222-222222222222"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _deliverable(
    repo: Neo4jRepository, title: str, target: str, patterns: list[str] | None,
) -> str:
    """One entry documenting one entity, linked exactly as a linker leaves it."""
    entry = f"{PID}::knowledge/note/{title}"
    await repo.query(
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = $title, k.type = 'note', "
        "k.content = 'body', k.format = 'markdown', k.updated_at = '2026-08-23T00:00:00' "
        "MERGE (n:Entity:PythonModule {fqn: $n}) SET n.project_id = $pid "
        "MERGE (k)-[r:DOCUMENTS]->(n) "
        "SET r.patterns = $patterns",
        k=entry, n=target, pid=PID, title=title, patterns=patterns,
    )
    return entry


@pytest.mark.asyncio
async def test_the_entry_names_the_anchor_that_brought_it(
    graph_repo: Neo4jRepository,
) -> None:
    """The whole point, on the path the Read hook actually takes."""
    target = f"{PID}::python_module/svc.domain.knowledge"
    await _deliverable(graph_repo, "Drafts never reach delivery", target,
                       [r".*provisional_until.*"])

    [entry] = await get_knowledge_for_entities(graph_repo, PID, [target])

    assert entry["matched_by"] == ["provisional_until"], (
        "the reader is told the entry arrived, and not what it has to do with their file"
    )


@pytest.mark.asyncio
async def test_the_single_entity_path_says_it_too(graph_repo: Neo4jRepository) -> None:
    """Two delivery queries, and a signal on one of them is a signal nobody can rely on.

    This is the third field to be wired through this pair — ``branches`` and
    ``contradictions`` were each found missing on one path after passing every test on the
    other — so the pair is asserted together rather than trusted to stay in step.
    """
    target = f"{PID}::python_module/svc.domain.knowledge"
    await _deliverable(graph_repo, "Anchors decide reach", target, [r".*knowledge\.py.*"])

    [entry] = await get_knowledge_for_entity(graph_repo, PID, target)

    assert entry["matched_by"] == ["knowledge.py"]


@pytest.mark.asyncio
async def test_an_edge_written_before_anchors_were_recorded_says_nothing(
    graph_repo: Neo4jRepository,
) -> None:
    """7 842 of 28 515 live edges predate the property, and silence is the honest answer.

    The failure mode being excluded is an invented reason: a delivery that cannot say why it
    arrived must render as it always has, not guess.
    """
    target = f"{PID}::python_module/svc.legacy"
    await _deliverable(graph_repo, "Old entry", target, None)

    [entry] = await get_knowledge_for_entities(graph_repo, PID, [target])

    assert entry["matched_by"] == []


@pytest.mark.asyncio
async def test_an_anchor_that_addresses_everything_is_not_an_address(
    graph_repo: Neo4jRepository,
) -> None:
    """``.*`` matched the file, truthfully, and tells the reader nothing.

    Rendering it would spend the one line of attention this mechanism buys and hand back
    "because: everything" — worse than silence, because silence costs nothing.
    """
    target = f"{PID}::python_module/svc.anything"
    await _deliverable(graph_repo, "Broad entry", target, [".*", r".*\..*"])

    [entry] = await get_knowledge_for_entities(graph_repo, PID, [target])

    assert entry["matched_by"] == []


@pytest.mark.asyncio
async def test_several_entities_of_one_file_do_not_repeat_the_same_reason(
    graph_repo: Neo4jRepository,
) -> None:
    """A file resolves to many entities, and an anchor commonly matches several.

    Without the dedup the reader gets the same word three times, which reads as noise and
    trains them to skip the line this change exists to make them read.
    """
    entry_fqn = f"{PID}::knowledge/note/spread"
    targets = [f"{PID}::python_module/svc.a", f"{PID}::python_module/svc.b"]
    await graph_repo.query(
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = 'Spread', k.type = 'note', "
        "k.content = 'body', k.format = 'markdown', k.updated_at = '2026-08-23T00:00:00' "
        "WITH k UNWIND $ns AS nf "
        "MERGE (n:Entity:PythonModule {fqn: nf}) SET n.project_id = $pid "
        "MERGE (k)-[r:DOCUMENTS]->(n) SET r.patterns = ['.*svc.*']",
        k=entry_fqn, ns=targets, pid=PID,
    )

    [entry] = await get_knowledge_for_entities(graph_repo, PID, targets)

    assert entry["matched_by"] == ["svc"], "one reason per anchor, not one per edge"


@pytest.mark.asyncio
async def test_the_reason_does_not_change_which_entries_are_delivered(
    graph_repo: Neo4jRepository,
) -> None:
    """The guard on the whole change: an address may not cost the reader an entry.

    ``DISTINCT`` over the returned columns and the ``DELIVERY_CANDIDATES`` limit decide what a
    reader sees. A per-edge projection would have made two rows out of one entry matching two
    of the caller's entities, and pushed a real entry off the end of the limit — delivering
    less while looking like an improvement. A pattern comprehension keeps the row shape per
    entry; this test is what says so.

    "Newest first" is the ranker's tiebreak since 2026-09-08 (`ai_council_shared.
    knowledge_ranking`): every entry here scores the same, so recency decides. The seed writes
    ``updated_at`` the way the store does — a temporal, one hour apart. It used to be the
    string ``2026-08-{10 + i}``, which past the 31st names no day at all; the ranker reads such
    a value as "no timestamp", and 40 of the 62 entries fell to the bottom of the order.
    """
    targets = [f"{PID}::python_module/svc.m{i}" for i in range(3)]
    for i in range(DELIVERY_CANDIDATES + 2):
        entry = f"{PID}::knowledge/note/e{i}"
        await graph_repo.query(
            "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
            "SET k.project_id = $pid, k.title = $t, k.type = 'note', k.content = 'b', "
            "k.format = 'markdown', "
            "k.updated_at = datetime('2026-08-01T00:00:00Z') + duration({hours: $i}) "
            "WITH k UNWIND $ns AS nf "
            "MERGE (n:Entity:PythonModule {fqn: nf}) SET n.project_id = $pid "
            "MERGE (k)-[r:DOCUMENTS]->(n) SET r.patterns = ['.*svc.*']",
            k=entry, ns=targets, pid=PID, t=f"e{i}", i=i,
        )

    entries = await get_knowledge_for_entities(graph_repo, PID, targets)

    assert len(entries) == DELIVERY_CANDIDATES, "entries, not edges"
    newest = [f"e{i}" for i in range(DELIVERY_CANDIDATES + 1, 1, -1)]
    assert [e["title"] for e in entries] == newest, "and still newest first"
    assert all(e["matched_by"] == ["svc"] for e in entries)


# ---------------------------------------------------------------------------
# What the limit threw away is part of the record, or the choice is not on the record.
#
# Measured on this base 2026-08-23: 7 933 entities carry knowledge; on 769 of them the
# ``LIMIT 5`` actually selects, discarding 3 874 eligible entries, worst case 61 candidates
# for 5 slots. Nothing recorded that it happened. A weighting rule cannot learn a ranking
# from its winners alone — it needs to know there were losers.
# ---------------------------------------------------------------------------


async def _many_documenting(repo: Neo4jRepository, target: str, n: int) -> None:
    """``n`` entries on one entity, ``c0`` oldest, each written the way the store writes one.

    ``updated_at`` is a temporal and ``created_at`` an ISO string, as `_build_knowledge_props`
    leaves them. One hour apart, so any ``n`` names real instants; the day-of-month form this
    replaced ran out of days at 31 and could not seed more than the limit it was testing.
    """
    await repo.query(
        "MERGE (x:Entity:PythonModule {fqn: $n}) SET x.project_id = $pid "
        "WITH x UNWIND range(0, $n_entries - 1) AS i "
        "MERGE (k:Entity:KnowledgeEntry {fqn: $pid + '::knowledge/note/c' + toString(i)}) "
        "SET k.project_id = $pid, k.title = 'c' + toString(i), k.type = 'note', "
        "k.content = 'b', k.format = 'markdown', "
        "k.updated_at = datetime('2026-08-01T00:00:00Z') + duration({hours: i}), "
        "k.created_at = toString(k.updated_at) "
        "MERGE (k)-[r:DOCUMENTS]->(x) SET r.patterns = ['.*svc.*']",
        n=target, pid=PID, n_entries=n,
    )


@pytest.mark.asyncio
async def test_a_delivery_says_how_many_it_chose_from(graph_repo: Neo4jRepository) -> None:
    """More eligible entries than the limit takes, and the delivery says how many there were.

    Seeded past `DELIVERY_CANDIDATES` rather than at a fixed count: the limit was 5, then 10,
    now 60, and a fixed 12 stopped exceeding it — the assertion that the limit bounds anything
    then asked for more entries than existed.
    """
    target = f"{PID}::python_module/svc.crowded"
    eligible = DELIVERY_CANDIDATES + 2
    await _many_documenting(graph_repo, target, eligible)

    entries = await get_knowledge_for_entities(graph_repo, PID, [target])

    assert len(entries) == DELIVERY_CANDIDATES, "the limit still bounds the candidates"
    assert all(e["candidates"] == eligible for e in entries), (
        "eligible entries were discarded and nothing says so"
    )


@pytest.mark.asyncio
async def test_it_counts_what_a_reader_could_have_seen_not_every_row(
    graph_repo: Neo4jRepository,
) -> None:
    """The count carries the delivery's own visibility rules, not a looser version.

    A draft is excluded from delivery by design (AM-11.3). Counting it here would report a
    choice that was never available, and the first thing built on these numbers would
    conclude the limit is under pressure it does not actually face.
    """
    target = f"{PID}::python_module/svc.mixed"
    await _many_documenting(graph_repo, target, 3)
    await graph_repo.query(
        "MATCH (x:Entity {fqn: $n}) "
        "MERGE (k:Entity:KnowledgeEntry {fqn: $pid + '::knowledge/note/draft'}) "
        "SET k.project_id = $pid, k.title = 'D', k.type = 'note', k.content = 'b', "
        "k.format = 'markdown', k.updated_at = '2026-08-23T00:00:00', "
        "k.provisional_until = '2099-01-01T00:00:00' "
        "MERGE (k)-[:DOCUMENTS]->(x)",
        n=target, pid=PID,
    )

    entries = await get_knowledge_for_entities(graph_repo, PID, [target])

    assert len(entries) == 3, "the draft is not delivered"
    assert all(e["candidates"] == 3 for e in entries), "and it is not counted as a candidate"


@pytest.mark.asyncio
async def test_counting_the_choice_does_not_change_it(graph_repo: Neo4jRepository) -> None:
    """The guard: a ``COUNT`` subquery must not multiply rows or disturb ``DISTINCT``."""
    target = f"{PID}::python_module/svc.stable"
    await _many_documenting(graph_repo, target, 9)

    entries = await get_knowledge_for_entities(graph_repo, PID, [target])

    assert [e["title"] for e in entries] == ["c8", "c7", "c6", "c5", "c4",
                                             "c3", "c2", "c1", "c0"], (
        "still newest first"
    )


@pytest.mark.asyncio
async def test_a_body_too_large_to_deliver_whole_is_not_ranked_down_for_its_size(
    graph_repo: Neo4jRepository,
) -> None:
    """A heavy body ranks by the same rules as a light one, and it is still delivered.

    From 2026-08-23 to 2026-09-08 such an entry sorted LAST (``ORDER BY size(content) > 8000``).
    Then a delivered entry was either a whole body or a bare name, so a heavy one at the top
    spent the slot on a name while a lighter entry below it was never a candidate. The renderer
    has since gained a middle tier — a verbatim quote of the opening plus the call that fetches
    the rest (`file_context.QUOTE_CHARS`) — and the demotion was removed on purpose: it hid a
    relevant entry to avoid a cost nobody was charged any more. Since KC-1.1 (2026-10-01) that tier
    prints the title and the call at the quote's price. The reasoning, and the trade KC-1.1
    reopened, are at `DELIVERY_ORDER`; this test is what says the removal holds.

    Here the heavy entry is the newest and scores like the others, so it leads.
    """
    target = f"{PID}::python_module/svc.heavy"
    entry = f"{PID}::knowledge/note/monster"
    await graph_repo.query(
        "MERGE (x:Entity:PythonModule {fqn: $n}) SET x.project_id = $pid "
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = 'monster', k.type = 'note', "
        "k.content = $body, k.format = 'markdown', k.updated_at = '2099-01-01T00:00:00' "
        "MERGE (k)-[r:DOCUMENTS]->(x) SET r.patterns = ['.*svc.*']",
        n=target, k=entry, pid=PID, body="z" * (DELIVERY_BODY_BUDGET + 1),
    )
    for i in range(3):
        await _deliverable(graph_repo, f"small{i}", target, [".*svc.*"])

    titles = [e["title"] for e in await get_knowledge_for_entities(graph_repo, PID, [target])]

    assert titles[0] == "monster", (
        "the newest entry was ranked down for its size — the demotion removed on 2026-09-08 "
        "is back, and a relevant entry the renderer has a middle-tier place for is hidden below "
        "lighter ones"
    )
    assert len(titles) == 4, "a heavy body is delivered, not dropped"


@pytest.mark.asyncio
async def test_a_heavy_body_still_arrives_when_it_is_all_there_is(
    graph_repo: Neo4jRepository,
) -> None:
    """Size is never exclusion. A file documented by one large decision must still hear about
    it — the renderer quotes it, and quoting needs the row."""
    target = f"{PID}::python_module/svc.only"
    await graph_repo.query(
        "MERGE (x:Entity:PythonModule {fqn: $n}) SET x.project_id = $pid "
        "MERGE (k:Entity:KnowledgeEntry {fqn: $k}) "
        "SET k.project_id = $pid, k.title = 'only', k.type = 'decision', "
        "k.content = $body, k.format = 'markdown', k.updated_at = '2026-08-23T00:00:00' "
        "MERGE (k)-[r:DOCUMENTS]->(x) SET r.patterns = ['.*svc.*']",
        n=target, k=f"{PID}::knowledge/decision/only", pid=PID,
        body="z" * (DELIVERY_BODY_BUDGET * 3),
    )

    entries = await get_knowledge_for_entities(graph_repo, PID, [target])

    assert [e["title"] for e in entries] == ["only"]


@pytest.mark.asyncio
async def test_the_fqn_a_reader_is_shown_is_the_fqn_that_resolves(
    graph_repo: Neo4jRepository,
) -> None:
    """The pointer at the end of an omitted-entry line has to work.

    Every surface prints the SHORT form — ``_short_fqn`` strips the project uuid in the Read
    hook, in the MCP renderers and in the UI, because a uuid on every line is noise. The
    lookup accepted only the long one. Measured 2026-08-23 by copying the hook's own
    suggestion verbatim into the tool: ``knowledge/changelog/8a19…`` returned
    ``Knowledge entry not found``, and the same call with the uuid returned the entry.

    That answer is worse than an error, because "not found" is a fact an agent will act on:
    it reads as "the entry is gone", not as "you spelled it in the way the product showed
    you". The budget that names what it omitted depends entirely on this resolving.
    """
    from graph_service.domain.knowledge.reads import get_knowledge

    target = f"{PID}::python_module/svc.pointer"
    entry = await _deliverable(graph_repo, "pointed at", target, [".*svc.*"])
    short = entry.split("::", 1)[1]

    assert (await get_knowledge(graph_repo, PID, entry)).get("title") == "pointed at"
    assert (await get_knowledge(graph_repo, PID, short)).get("title") == "pointed at", (
        "the form the product prints does not resolve"
    )


@pytest.mark.asyncio
async def test_an_fqn_from_another_project_is_not_adopted(
    graph_repo: Neo4jRepository,
) -> None:
    """Qualifying must widen what resolves, never re-point it.

    An fqn that already names a project keeps naming it — otherwise a caller pasting an entry
    id from a different project would silently be answered from this one.
    """
    from graph_service.domain.knowledge.reads import get_knowledge

    target = f"{PID}::python_module/svc.other"
    await _deliverable(graph_repo, "ours", target, [".*svc.*"])
    foreign = "99999999-9999-9999-9999-999999999999::knowledge/note/ours"

    assert (await get_knowledge(graph_repo, PID, foreign)).get("error")


# The derived half of this class — every entry point of the knowledge AND convention domains
# accepts the short form — was moved to
# `tests/unit/test_graph_service/test_an_address_the_product_prints_reaches_its_rule.py` on
# 2026-10-13: it reads source and needs no database, and the integration suite is in no
# release gate. What stays here is the half that needs a real one: the behaviour.
@pytest.mark.asyncio
async def test_updating_by_the_printed_fqn_reaches_the_entry(
    graph_repo: Neo4jRepository,
) -> None:
    """The behaviour, not only the call shape — run against a real database."""
    from graph_service.domain.knowledge.entries import update_knowledge
    from graph_service.domain.knowledge.reads import get_knowledge

    target = f"{PID}::python_module/svc.updatable"
    entry = await _deliverable(graph_repo, "before", target, [".*svc.*"])

    await update_knowledge(graph_repo, PID, entry.split("::", 1)[1], title="after")

    assert (await get_knowledge(graph_repo, PID, entry)).get("title") == "after"
