"""The code entries are written on, and new entries compared with their neighbours, at ten times the
largest measured base, against a real Neo4j (KC-2.20, R-KR-42).

What grows, from `tests/scale_profile.py`:

- the entries of a base: ten times the largest measured base, each with a body of the mean measured
  length (5 577 characters) that detection 0 reads for the names in it;
- the entries about files no parser reads (R-KR-56): ten times the measured share, each documenting
  the median two scripts, one documenting ten times the most measured on one entry; the scripts ten
  times the most measured on one base; every entry also documenting functions at the measured mean;
- the entries bound to a whole part of the code that name none of it (R-KR-57): ten times the most
  measured in a project, ten times the files measured under all of them, one bound to a directory of
  ten times the most measured under one entry — past `WIDE_FILES_PER_ENTRY`, so the cut is taken;
- the lines a base line reads: every branch merged into it (huge-crm: 2 599; here 25 990) — the entries
  of a base line's own are walked from the line by its anchors and by its merges;
- the pairs one pass compares: a listing of `PAIR_ENTRIES_PER_LISTING`, each with the index's
  `PAIR_SEARCH_LIMIT` nearest neighbours;
- the pair tasks waiting in one project's queue, which every sweep reads to turn those asked about
  the older of their two entries (R-KR-50): ten times the most measured;
- the old base reaching a line after the first comparing pass, its anchors landed by one commit
  (KR-23): ten times the most measured in one pass — marked compared silently by the listings, a
  listing's worth at a time.

WHAT TURNS IT RED: detection 0 taking the whole old base in one pass (the pass bound, and the
budget the sweep has), the scope of a line filtered from every entry rather than walked from the line
(each page reads the base again), the old base listed as new, a listing or a raise past its bound; a
script measured after its entries were positioned taken outside the pass bound, taken again on every
pass, or its change not raised; the files under a directory walked per entry rather than per page,
the widest binding measured past its cut, or a change of one file under it not raising exactly the
entries measured by it; the waiting pair tasks read one at a time, or a task turned that was asked
about its newer entry already; the old base reaching a line late listed as new, or marked past a
listing's bound.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import BranchSpec, MergeSpec, sync_branches
from graph_service.domain.claim_pairs import (
    PairAsk,
    entries_to_pair,
    raise_pair_candidates,
)
from graph_service.domain.claim_reviews import (
    BASELINE_ENTRIES_PER_PASS,
    PAIR_ENTRIES_PER_LISTING,
    PENDING_PAIRS_CYPHER,
    REASON_CODE_CHANGED,
    sweep_claim_reviews,
)
from graph_service.domain.claims import WIDE_FILES_PER_ENTRY
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.scale_profile import (
    HEADROOM,
    HUGE_CRM,
    KNOWLEDGE_ENTRIES_LARGEST_BASE,
    KNOWLEDGE_ENTRY_MEAN_CHARS,
    OLD_ENTRIES_REACHING_A_LINE_IN_ONE_PASS_LARGEST,
    PENDING_PAIR_REQUESTS_LARGEST,
    UNPARSED_FILE_ENTRIES_LARGEST,
    UNPARSED_FILES_DOCUMENTED_LARGEST,
    UNPARSED_FILES_PER_ENTRY_MAX,
    WHOLE_PART_ENTRIES_LARGEST,
    WHOLE_PART_FILES_LARGEST,
    WHOLE_PART_FILES_PER_ENTRY_MAX,
    WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY,
)

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "cccccccc-1111-2222-3333-444444444444"
REPO = "dddddddd-1111-2222-3333-444444444444"
MAIN = f"{PID}::branch/{REPO}/main"
ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_LARGEST_BASE
LINES = HEADROOM * HUGE_CRM.branches
FUNCTIONS = HEADROOM * WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY
FUNCTIONS_PER_FILE = 10
NEW = PAIR_ENTRIES_PER_LISTING
NEIGHBOURS_ASKED = 20
SCRIPT_ENTRIES = HEADROOM * UNPARSED_FILE_ENTRIES_LARGEST
SCRIPTS = HEADROOM * UNPARSED_FILES_DOCUMENTED_LARGEST
WIDEST = HEADROOM * UNPARSED_FILES_PER_ENTRY_MAX
#: Functions each entry documents: the measured mean, 12.7 (`tests/scale_profile.py`, 2026-10-08).
FUNCTIONS_DOCUMENTED = 13
WHOLE_PART_ENTRIES = HEADROOM * WHOLE_PART_ENTRIES_LARGEST
WIDE_DIRECTORY_FILES = HEADROOM * WHOLE_PART_FILES_PER_ENTRY_MAX
#: Files per small directory, so that the whole-part entries other than the widest hold together at
#: least ten times the files measured under a project's such entries.
SMALL_DIRECTORY_FILES = 4

#: Seconds for one sweep pass, and for one listing or one raise of a full listing. Taken well inside
#: on a development machine (2026-10-07); a scope read from every entry per page does not end in it.
PASS_BOUND_S = 180
PAIRS_BOUND_S = 60

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _world(repo: Neo4jRepository) -> None:
    """A base line with every branch merged, its code, and a base of entries — half anchored on the
    base line, half on the branches merged into it — each naming two of the base's functions."""
    # The labels written by plain Cypher below get their index the way the product's own writers
    # give it (`_ensure_label_index`): without it each MERGE scans the label and the world, not the
    # code under test, takes the time.
    for label in ("KnowledgeEntry", "Function", "KnowledgeClaim", "ClaimReviewRequest"):
        await repo._ensure_label_index(label)  # noqa: SLF001 — the product's own index path
    await repo.query("CALL db.awaitIndexes(300)")
    features = [f"feat/{i}" for i in range(LINES)]
    stats = await sync_branches(
        repo, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
            *(BranchSpec(name=name, status="merged", parent="main") for name in features),
        ],
        merges=[MergeSpec(source=name, target="main") for name in features],
    )
    assert not stats.refused, stats.refused
    await repo.query("MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c1'", b=MAIN)
    await repo.query(
        "UNWIND range(0, $n - 1) AS i "
        "MERGE (n:Function {fqn: $pid + '::python_function/m' + toString(i / $per) + '.f' + toString(i)}) "
        "SET n:Entity, n:BaseEntity, n.project_id = $pid, n.name = 'f' + toString(i), "
        "    n.file_path = 'repo/m' + toString(i / $per) + '.py', n.ast_fingerprint = 'fp-' + toString(i)",
        n=FUNCTIONS, per=FUNCTIONS_PER_FILE, pid=PID,
    )
    # Prose of the measured mean length: the names in it are looked for word by word, and one
    # 5 500-character "word" is a shape no entry has.
    sentence = "the review keeps what the entry says beside the code it was written on. "
    filler = (sentence * (KNOWLEDGE_ENTRY_MEAN_CHARS // len(sentence) + 1))[: KNOWLEDGE_ENTRY_MEAN_CHARS - 40]
    for start in range(0, ENTRIES, 1_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "SET k:Entity, k.project_id = $pid, k.title = 'entry ' + toString(i), k.type = 'note', "
            "    k.content_hash = 'h1', k.updated_at = datetime() - duration('P2D'), "
            "    k.content = '`f' + toString(i % $functions) + '` and `f' + toString((i + 1) % $functions) "
            "                + '` ' + $filler "
            "WITH k, i "
            "MATCH (home:Branch {fqn: CASE WHEN i % 2 = 0 THEN $main "
            "                          ELSE $pid + '::branch/' + $repo + '/feat/' + toString(i % $lines) END}) "
            "MERGE (k)-[a:ANCHORED_IN]->(home) SET a.anchor_state = 'anchored', a.commit_sha = 'c1'",
            start=start, end=min(start + 1_000, ENTRIES), pid=PID, functions=FUNCTIONS, filler=filler,
            main=MAIN, repo=REPO, lines=LINES,
        )


async def test_the_old_base_gets_its_code_over_bounded_passes_and_is_never_listed_as_new(
    graph: Neo4jRepository,
) -> None:
    await _world(graph)
    passes, baselined, timings = 0, 0, []
    while baselined < ENTRIES:
        started = time.monotonic()
        report = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
        timings.append(time.monotonic() - started)
        passes += 1
        assert timings[-1] < PASS_BOUND_S, f"pass {passes} took {timings[-1]:.1f} s"
        assert report.baselined <= BASELINE_ENTRIES_PER_PASS, "one pass takes at most its bound"
        assert report.raised == 0, "a save is no reason, and nothing moved"
        baselined += report.baselined
        if passes == 1:
            assert report.pairs_initialised == ENTRIES, "the old base is marked compared once"
        assert passes <= -(-ENTRIES // BASELINE_ENTRIES_PER_PASS), f"{baselined} of {ENTRIES} after {passes}"
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nentries {ENTRIES}, lines {LINES + 1}: {passes} passes, slowest {max(timings):.1f} s",
    )
    items, more = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))
    assert (items, more) == ([], False), "the old base is not new"


async def test_a_full_listing_is_listed_and_raised_inside_the_bound(graph: Neo4jRepository) -> None:
    await _world(graph)
    await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
    # Written after the first comparing pass, as new entries are: one edited before it is the old base,
    # marked compared silently by the listing (KR-23) — backdated, this world listed nothing.
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/new-' + toString(i)}) "
        "SET k:Entity, k.project_id = $pid, k.title = 'new ' + toString(i), k.type = 'note', "
        "    k.content_hash = 'h1', k.updated_at = datetime(), k.content = 'new' "
        "WITH k MATCH (b:Branch {fqn: $main}) "
        "MERGE (k)-[a:ANCHORED_IN]->(b) SET a.anchor_state = 'anchored', a.commit_sha = 'c2'",
        n=NEW + 1, pid=PID, main=MAIN,
    )

    started = time.monotonic()
    items, more = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))
    listed_s = time.monotonic() - started
    assert (len(items), more) == (NEW, True)

    asks = [
        PairAsk(
            entry_fqn=item.entry_fqn, line_fqn=item.line_fqn, entry_hash=item.entry_hash,
            candidates=tuple(
                (f"{PID}::knowledge/note/{(n * 7 + j) % ENTRIES}", 0.95 - j / 100)
                for j in range(NEIGHBOURS_ASKED)
            ),
        )
        for n, item in enumerate(items)
    ]
    started = time.monotonic()
    outcome = await raise_pair_candidates(graph, project_id=PID, asks=asks, quiet_window=timedelta(0))
    raised_s = time.monotonic() - started

    print(f"\nlisting {listed_s:.1f} s, raise {raised_s:.1f} s, {outcome}")  # noqa: T201
    assert (outcome.compared, outcome.moved) == (NEW, 0)
    assert outcome.raised == 3 * NEW, "three neighbours each, every one visible on the base line"
    assert listed_s < PAIRS_BOUND_S and raised_s < PAIRS_BOUND_S


async def test_the_old_base_reaching_a_line_late_is_marked_silently_a_listing_at_a_time(
    graph: Neo4jRepository,
) -> None:
    """KR-23: the old base that reaches a line after the first comparing pass is not news — each listing
    marks a listing's worth of it compared, silently, hands none of it out, and raises no pair."""
    late = HEADROOM * OLD_ENTRIES_REACHING_A_LINE_IN_ONE_PASS_LARGEST
    await _world(graph)
    # The entries of the main line waiting for their writer's commit at the first pass (R-KR-54).
    await graph.query(
        "MATCH (k:KnowledgeEntry)-[a:ANCHORED_IN]->(:Branch {fqn: $main}) WITH a ORDER BY k.fqn LIMIT $late "
        "SET a.anchor_state = 'pending'",
        main=MAIN, late=late,
    )
    first = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
    await graph.query(
        "MATCH (:KnowledgeEntry)-[a:ANCHORED_IN]->(:Branch {fqn: $main}) WHERE a.anchor_state = 'pending' "
        "SET a.anchor_state = 'anchored'",
        main=MAIN,
    )

    listings, timings, handed_out, more = 0, [], 0, True
    while more:
        started = time.monotonic()
        items, more = await entries_to_pair(graph, project_id=PID, quiet_window=timedelta(0))
        timings.append(time.monotonic() - started)
        listings += 1
        handed_out += len(items)
        assert listings <= -(-late // PAIR_ENTRIES_PER_LISTING) + 1, f"{listings} listings for {late} entries"
    rows = await graph.query(
        "MATCH (:KnowledgeEntry)-[s:PAIR_SCANNED]->(:Branch {fqn: $main}) "
        "RETURN count(CASE WHEN s.silent THEN 1 END) AS silent, count(CASE WHEN NOT s.silent THEN 1 END) AS aloud",
        main=MAIN,
    )

    print(f"\nlate {late}: {listings} listings, slowest {max(timings):.1f} s")  # noqa: T201
    assert first.pairs_initialised == ENTRIES - late, "an anchor waiting for its commit is not on the line"
    assert handed_out == 0, "the old base reaching its line late was handed out as new"
    assert (rows[0]["silent"], rows[0]["aloud"]) == (ENTRIES, 0), "the base line reads every entry, all old"
    assert max(timings) < PAIRS_BOUND_S


async def _documents(repo: Neo4jRepository) -> None:
    """Every entry documents functions at the measured mean; the first ``SCRIPT_ENTRIES`` also two
    scripts each, entry 0 ``WIDEST`` of them. The scripts carry no fingerprint yet: written before the
    inventory measured files."""
    await repo._ensure_label_index("File")  # noqa: SLF001 — the product's own index path
    await repo.query("CALL db.awaitIndexes(300)")
    await repo.query(
        "UNWIND range(0, $n - 1) AS j "
        "MERGE (f:File {fqn: $pid + '::file/repo/s' + toString(j) + '.sh'}) "
        "SET f:Entity, f:BaseEntity, f.project_id = $pid, f.path = 'repo/s' + toString(j) + '.sh', "
        "    f.extension = '.sh'",
        n=SCRIPTS, pid=PID,
    )
    for start in range(0, ENTRIES, 1_000):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MATCH (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
            "UNWIND range(0, $per - 1) AS d "
            "MATCH (fn:Function {fqn: $pid + '::python_function/m' + toString(((i + d * 7) % $functions) / $fpf) "
            "                          + '.f' + toString((i + d * 7) % $functions)}) "
            "MERGE (k)-[:DOCUMENTS]->(fn)",
            start=start, end=min(start + 1_000, ENTRIES), pid=PID, per=FUNCTIONS_DOCUMENTED,
            functions=FUNCTIONS, fpf=FUNCTIONS_PER_FILE,
        )
    await repo.query(
        "UNWIND range(0, $n - 1) AS i "
        "MATCH (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/' + toString(i)}) "
        "UNWIND CASE WHEN i = 0 THEN range(0, $widest - 1) ELSE [i % $scripts, (i + 1) % $scripts] END AS j "
        "MATCH (f:File {fqn: $pid + '::file/repo/s' + toString(j) + '.sh'}) "
        "MERGE (k)-[:DOCUMENTS]->(f)",
        n=SCRIPT_ENTRIES, pid=PID, widest=WIDEST, scripts=SCRIPTS,
    )


async def _sweep_until(graph: Neo4jRepository, field: str, total: int, *, passes_at_most: int) -> list[float]:
    done, timings = 0, []
    while done < total:
        started = time.monotonic()
        report = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
        timings.append(time.monotonic() - started)
        assert timings[-1] < PASS_BOUND_S, f"pass {len(timings)} took {timings[-1]:.1f} s"
        assert report.baselined + report.baselines_retaken <= BASELINE_ENTRIES_PER_PASS
        assert report.raised == 0, "nothing moved: a script measured is no change of it"
        done += getattr(report, field)
        assert len(timings) <= passes_at_most, f"{done} of {total} {field} after {len(timings)} passes"
    assert done == total, f"{field}: {done} of {total}"
    return timings


async def test_scripts_measured_after_the_base_was_positioned_are_taken_once_over_bounded_passes(
    graph: Neo4jRepository,
) -> None:
    await _world(graph)
    await _documents(graph)
    _sweep_passes = -(-ENTRIES // BASELINE_ENTRIES_PER_PASS)
    await _sweep_until(graph, "baselined", ENTRIES, passes_at_most=_sweep_passes)

    await graph.query(
        "MATCH (f:File {project_id: $pid}) SET f.content_fingerprint = 'cf-' + f.path", pid=PID,
    )
    retake = await _sweep_until(
        graph, "baselines_retaken", SCRIPT_ENTRIES,
        passes_at_most=-(-SCRIPT_ENTRIES // BASELINE_ENTRIES_PER_PASS),
    )

    started = time.monotonic()
    rest = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
    rest_s = time.monotonic() - started
    assert (rest.baselined, rest.baselines_retaken, rest.raised) == (0, 0, 0), "a file is taken once"
    assert rest_s < PASS_BOUND_S
    widest = await graph.query(
        "MATCH (:KnowledgeEntry {fqn: $k})-[:HAS_CLAIM]->(c:KnowledgeClaim) "
        "RETURN size(c.baseline_files) AS files, c.verified_fingerprints AS prints",
        k=f"{PID}::knowledge/note/0",
    )
    assert widest[0]["files"] == WIDEST
    assert str(widest[0]["prints"]).count("file/repo/s") == WIDEST

    await graph.query(
        "MATCH (f:File {fqn: $f}) SET f.content_fingerprint = 'cf-moved'", f=f"{PID}::file/repo/s1.sh",
    )
    moved = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
    documenting = await graph.query(
        "MATCH (k:KnowledgeEntry)-[:DOCUMENTS]->(:File {fqn: $f}) RETURN count(DISTINCT k) AS n",
        f=f"{PID}::file/repo/s1.sh",
    )
    assert moved.found == {REASON_CODE_CHANGED: documenting[0]["n"]}
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nscripts {SCRIPTS} on {SCRIPT_ENTRIES} entries (widest {WIDEST}): retaken in {len(retake)} "
        f"passes, slowest {max(retake):.1f} s; a pass at rest {rest_s:.1f} s",
    )


async def _whole_parts(repo: Neo4jRepository) -> None:
    """``WHOLE_PART_ENTRIES`` entries on the base line naming no code: entry 0 bound to two directories
    holding ``WIDE_DIRECTORY_FILES`` source files between them, in directories of four — each half past
    `WIDE_FILES_PER_ENTRY` on its own, so the cut of one binding and the cut of the entry are both taken;
    each other entry bound to one of the small directories — together past ten times the files measured
    under a project's such entries."""
    await repo._ensure_label_index("File")  # noqa: SLF001 — the product's own index path
    await repo._ensure_label_index("Directory")  # noqa: SLF001
    await repo.query("CALL db.awaitIndexes(300)")
    small = WIDE_DIRECTORY_FILES // SMALL_DIRECTORY_FILES
    await repo.query(
        "UNWIND ['a', 'b'] AS half "
        "MERGE (w:Directory {fqn: $pid + '::directory/repo/wide/' + half}) "
        "SET w:Entity, w:BaseEntity, w.project_id = $pid, w.path = 'repo/wide/' + half "
        "WITH w, half UNWIND range(0, $small - 1) AS d "
        "WITH w, d WHERE (d < $small / 2) = (half = 'a') "
        "MERGE (s:Directory {fqn: $pid + '::directory/repo/wide/d' + toString(d)}) "
        "SET s:Entity, s:BaseEntity, s.project_id = $pid, s.path = 'repo/wide/d' + toString(d) "
        "MERGE (w)-[:CONTAINS]->(s) "
        "WITH s, d UNWIND range(0, $per - 1) AS j "
        "MERGE (f:File {fqn: $pid + '::file/repo/wide/d' + toString(d) + '/m' + toString(j) + '.py'}) "
        "SET f:Entity, f:BaseEntity, f.project_id = $pid, f.extension = '.py', "
        "    f.path = 'repo/wide/d' + toString(d) + '/m' + toString(j) + '.py', "
        "    f.file_fingerprint = 'ff-' + toString(d) + '-' + toString(j) "
        "MERGE (s)-[:CONTAINS]->(f)",
        pid=PID, small=small, per=SMALL_DIRECTORY_FILES,
    )
    await repo.query(
        "UNWIND range(0, $n - 1) AS i "
        "MERGE (k:KnowledgeEntry {fqn: $pid + '::knowledge/note/whole-' + toString(i)}) "
        "SET k:Entity, k.project_id = $pid, k.title = 'part ' + toString(i), k.type = 'note', "
        "    k.content_hash = 'h1', k.updated_at = datetime() - duration('P2D'), "
        "    k.content = 'the tools here answer what agents ask of the base' "
        "WITH k, i "
        "MATCH (home:Branch {fqn: $main}) "
        "MERGE (k)-[a:ANCHORED_IN]->(home) SET a.anchor_state = 'anchored', a.commit_sha = 'c1' "
        "WITH k, i "
        "UNWIND CASE WHEN i = 0 THEN [$pid + '::directory/repo/wide/a', $pid + '::directory/repo/wide/b'] "
        "            ELSE [$pid + '::directory/repo/wide/d' + toString(i % $small)] END AS bound "
        "MATCH (d:Directory {fqn: bound}) "
        "MERGE (k)-[:DOCUMENTS]->(d)",
        n=WHOLE_PART_ENTRIES, pid=PID, main=MAIN, small=small,
    )


async def test_entries_bound_to_whole_parts_are_measured_by_their_files_within_the_pass_bound(
    graph: Neo4jRepository,
) -> None:
    """R-KR-57 at ten times: the stand-ins are taken with the rest of the base inside the pass bound,
    the widest binding is cut at `WIDE_FILES_PER_ENTRY`, nothing is taken twice, and a change of one
    file raises exactly the entries it measures."""
    assert WIDE_DIRECTORY_FILES // 2 > WIDE_FILES_PER_ENTRY, "each binding of the widest must reach the cut"
    assert (WHOLE_PART_ENTRIES - 1) * SMALL_DIRECTORY_FILES + WIDE_DIRECTORY_FILES >= (
        HEADROOM * WHOLE_PART_FILES_LARGEST
    )
    await _world(graph)
    await _whole_parts(graph)
    total = ENTRIES + WHOLE_PART_ENTRIES

    timings = await _sweep_until(
        graph, "baselined", total, passes_at_most=-(-total // BASELINE_ENTRIES_PER_PASS),
    )

    started = time.monotonic()
    rest = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
    rest_s = time.monotonic() - started
    assert (rest.baselined, rest.baselines_retaken, rest.raised) == (0, 0, 0), "taken once"
    widest = await graph.query(
        "MATCH (:KnowledgeEntry {fqn: $k})-[:HAS_CLAIM]->(c:KnowledgeClaim) "
        "RETURN c.verified_fingerprints AS prints, c.baseline_wide AS wide",
        k=f"{PID}::knowledge/note/whole-0",
    )
    prints = str(widest[0]["prints"])
    assert prints.count("file/repo/wide/") == WIDE_FILES_PER_ENTRY, "the widest binding is cut"
    assert sorted(widest[0]["wide"]) == [f"{PID}::directory/repo/wide/a", f"{PID}::directory/repo/wide/b"]
    measured = await graph.query(
        "MATCH (k:KnowledgeEntry)-[:HAS_CLAIM]->(c:KnowledgeClaim) WHERE k.fqn STARTS WITH $prefix "
        "RETURN count(CASE WHEN c.verified_fingerprints <> '{}' THEN 1 END) AS measured",
        prefix=f"{PID}::knowledge/note/whole-",
    )
    assert measured[0]["measured"] == WHOLE_PART_ENTRIES

    moved_file = "file/repo/wide/d1/m2.py"
    await graph.query(
        "MATCH (f:File {fqn: $f}) SET f.file_fingerprint = 'ff-moved'", f=f"{PID}::{moved_file}",
    )
    moved = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
    holding = await graph.query(
        "MATCH (k:KnowledgeEntry)-[:HAS_CLAIM]->(c:KnowledgeClaim) WHERE c.verified_fingerprints CONTAINS $f "
        "RETURN count(DISTINCT k) AS n", f=f'"{moved_file}"',
    )
    small_holders = -(-(WHOLE_PART_ENTRIES - 1 - 1) // (WIDE_DIRECTORY_FILES // SMALL_DIRECTORY_FILES))
    assert holding[0]["n"] >= small_holders, "every entry bound to d1 holds its files"
    assert moved.found == {REASON_CODE_CHANGED: holding[0]["n"]}
    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nwhole-part entries {WHOLE_PART_ENTRIES} beside {ENTRIES} (widest {WIDE_DIRECTORY_FILES} files, "
        f"cut at {WIDE_FILES_PER_ENTRY}): {len(timings)} passes, slowest {max(timings):.1f} s; "
        f"a pass at rest {rest_s:.1f} s; one file moved asked {holding[0]['n']} entries",
    )


@pytest.mark.requirement("R-KR-42", "R-KR-50")
async def test_ten_times_the_largest_pair_queue_is_read_once_and_only_the_older_side_is_turned(
    graph: Neo4jRepository,
) -> None:
    """``PENDING_PAIR_REQUESTS_LARGEST`` x ``HEADROOM`` waiting pair tasks, half asked about the older
    of their two entries — as any raised before 2026-10-15 could be: one sweep reads the queue in one
    statement and turns exactly that half towards the newer entry."""
    count = HEADROOM * PENDING_PAIR_REQUESTS_LARGEST
    for label in ("KnowledgeEntry", "ClaimReviewRequest"):
        await graph._ensure_label_index(label)  # noqa: SLF001 — what the write path creates
    await graph.query(
        "UNWIND range(0, $n - 1) AS i "
        "CREATE (old:KnowledgeEntry:Entity {fqn: $pid + '::knowledge/note/old-' + toString(i), project_id: $pid, "
        "  title: 'old', type: 'note', content: 'old', content_hash: 'h-old', updated_at: datetime($t0)}) "
        "CREATE (new:KnowledgeEntry:Entity {fqn: $pid + '::knowledge/note/new-' + toString(i), project_id: $pid, "
        "  title: 'new', type: 'note', content: 'new', content_hash: 'h-new', "
        "  updated_at: datetime($t0) + duration('PT1S')}) "
        "WITH i, CASE WHEN i % 2 = 0 THEN [old, new] ELSE [new, old] END AS side "
        "CREATE (:ClaimReviewRequest:Entity {fqn: $pid + '::claim-review/scale-' + toString(i), project_id: $pid, "
        "  status: 'pending', task: 'pair', entry_fqn: side[0].fqn, entry_hash: side[0].content_hash, "
        "  other_entry_fqn: side[1].fqn, line_fqn: $main, incarnation: '1', reasons: ['similar_entry'], "
        "  not_before: '', event_at: $t0, raised_at: $t0})",
        n=count, pid=PID, main=MAIN, t0="2026-10-07T12:00:00+00:00",
    )
    asked: list[str] = []
    real_query = graph.query

    async def counting(cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        asked.append(cypher)
        return await real_query(cypher, **params)

    graph.query = counting  # type: ignore[method-assign]
    started = time.monotonic()
    report = await sweep_claim_reviews(graph, project_id=PID, quiet_window=timedelta(0))
    took = time.monotonic() - started
    graph.query = real_query  # type: ignore[method-assign]

    print(f"\n{count} waiting pair tasks swept in {took:.1f} s")  # noqa: T201
    assert report.pairs_reoriented == count // 2
    assert asked.count(PENDING_PAIRS_CYPHER) == 1, "the waiting pair tasks were read one at a time"
    rows = await graph.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid, status: 'pending', task: 'pair'}) "
        "RETURN count(r) AS n, sum(CASE WHEN r.entry_fqn CONTAINS '/new-' THEN 1 ELSE 0 END) AS newer",
        pid=PID,
    )
    assert (rows[0]["n"], rows[0]["newer"]) == (count, count), "a task still asks about its older entry"
    assert took < PAIRS_BOUND_S
