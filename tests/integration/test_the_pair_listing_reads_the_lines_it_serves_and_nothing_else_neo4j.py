"""The pair listing finds the lines it serves through an index, against a real Neo4j (KR-40, ADR-117).

`entries_to_pair` asks one of two statements — every active line of the project where no pass has written
the lines it serves (`claim-reviews:to-pair`), the lines named where one has
(`claim-reviews:to-pair-served`) — and both answer what one listing answered.

WHAT TURNS THESE RED: a form that answers other entries than the lines it was given hold; a named line of
another project, or one deleted since it was served, answering; a quiet window one form forgot; a listing
that reads more of the store once the installation holds other projects' lines and the project holds code —
a head that finds lines by their label reads the first, one that finds them among the project's nodes the
second.

WHAT THIS DOES NOT SEE: the plan under stale statistics
(`test_a_sweep_statement_seeks_whatever_the_statistics_say_neo4j.py` holds each statement to its index), and
what a listing costs past its head — the walk of each line's anchors grows with the project's own lines and
entries (`test_new_entries_at_ten_times_the_largest_base_neo4j.py`).
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.anchors import BranchAnchor, anchor_entry
from graph_service.domain.branches import (
    BRANCH_LABEL,
    BRANCH_STATUS_ACTIVE,
    BRANCH_STATUS_DELETED,
    branch_fqn,
    upsert_branch,
)
from graph_service.domain.claim_pairs import (
    entries_to_pair,
)
from graph_service.domain.claim_reviews import (
    DEFAULT_QUIET_WINDOW,
    PAIRS_SINCE_CYPHER,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    SERVED_LINES_CYPHER,
    review_state_fqn,
    sweep_claim_reviews,
)
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import Work, WorkCountingRepository
from tests.scale_profile import BRANCHES_ON_THE_INSTALLATION, FIXTURE_PROJECT_NODES_LARGEST, HEADROOM

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "40404040-4040-4040-4040-404040404040"
REPO = "41414141-4141-4141-4141-414141414141"
OTHER_PID = "42424242-4242-4242-4242-424242424242"
OTHER_REPO = "43434343-4343-4343-4343-434343434343"
TIP = "c1"
#: The project's active lines; each holds `ENTRIES_PER_LINE` entries written since the first comparing pass.
LINES = ("main", "feat/a", "feat/b")
ENTRIES_PER_LINE = 2
#: A line of the project deleted after its entries were written.
GONE = "gone"
#: What a project's review state names as served, by the statement that reads it: nothing — no pass since
#: KR-16 has written the state — or every active line.
FORMS: dict[str, list[str] | None] = {
    "every line": None,
    "the lines served": [branch_fqn(PID, REPO, name) for name in LINES],
}
#: Lines of other projects beside the listed one — ten times an installation's.
FOREIGN_LINES = HEADROOM * BRANCHES_ON_THE_INSTALLATION
#: Code of the listed project beside its lines — as many nodes as the largest project index holds. Not ten
#: times it: the listing must cost the SAME with them, and one node read would already differ.
OWN_CODE = FIXTURE_PROJECT_NODES_LARGEST
#: Nodes written or deleted per statement.
PAGE = 50_000

pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-01", "R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = WorkCountingRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await _wipe(repo)
        try:
            yield repo
        finally:
            await _wipe(repo)
            await repo.close()


async def _wipe(repo: WorkCountingRepository) -> None:
    while (await repo.query("MATCH (n) WITH n LIMIT $page DETACH DELETE n RETURN count(*) AS n", page=PAGE))[0]["n"]:
        pass


async def _line(
    repo: WorkCountingRepository, project_id: str, repo_id: str, name: str, status: str = BRANCH_STATUS_ACTIVE,
) -> str:
    return await upsert_branch(
        repo, project_id=project_id, repo_id=repo_id, name=name, tip_sha=TIP, status=status,
        is_default=name == "main", is_base=name == "main",
    )


def _entry_fqn(line: str, i: int) -> str:
    return f"{PID}::knowledge/note/{line.replace('/', '-')}-{i}"


async def _written_on(repo: WorkCountingRepository, project_id: str, repo_id: str, line: str, fqn: str) -> None:
    """An entry anchored on ``line`` at its tip, the way `store_knowledge` anchors one."""
    await repo.upsert_node(
        "KnowledgeEntry", fqn, {"project_id": project_id, "title": fqn, "content_hash": "h1", "content": fqn},
    )
    anchor = BranchAnchor(repo_id=repo_id, branch=line, commit_sha=TIP)
    anchored = await anchor_entry(repo, project_id=project_id, entry_fqn=fqn, anchors=[anchor])
    assert anchored.written == 1, anchored


async def _world(repo: WorkCountingRepository) -> None:
    """A project with three active lines and one deleted, another project with a line, and entries on every
    one of them — written after the project's first comparing pass: an entry older than that pass is the old
    base, marked compared silently (KR-23), and a listing of it says nothing."""
    for name in (*LINES, GONE):
        await _line(repo, PID, REPO, name)
    await _line(repo, OTHER_PID, OTHER_REPO, "main")
    await sweep_claim_reviews(repo, project_id=PID, quiet_window=timedelta(0))
    for name in (*LINES, GONE):
        for i in range(ENTRIES_PER_LINE):
            await _written_on(repo, PID, REPO, name, _entry_fqn(name, i))
    await _written_on(repo, OTHER_PID, OTHER_REPO, "main", f"{OTHER_PID}::knowledge/note/theirs")
    await _line(repo, PID, REPO, GONE, BRANCH_STATUS_DELETED)


async def _serving(repo: WorkCountingRepository, served: list[str] | None) -> None:
    """The project's review state as a pass leaves it, serving ``served`` — written by the pass's own
    statement — or, for ``None``, as a state no pass since KR-16 has written. Read back as the listing reads it."""
    fqn = review_state_fqn(PID)
    if served is None:
        await repo.query("MATCH (s:KnowledgeReviewState {fqn: $fqn}) REMOVE s.lines_worked_on", fqn=fqn)
    else:
        await repo.query(
            SERVED_LINES_CYPHER, fqn=fqn, pid=PID, served=sorted(served), idle=[], pending=REQUEST_PENDING,
            obsolete=REQUEST_OBSOLETE, cause="", now=datetime.now(UTC).isoformat(),
        )
    state = await repo.query(PAIRS_SINCE_CYPHER, fqn=fqn)
    assert state and state[0]["pairs_since"], "the project has not compared yet, so no listing lists anything"
    assert state[0]["served"] == (None if served is None else sorted(served)), state


async def _listed(
    repo: WorkCountingRepository, quiet_window: timedelta = timedelta(0), now: datetime | None = None,
) -> list[tuple[str, str]]:
    items, _ = await entries_to_pair(repo, project_id=PID, quiet_window=quiet_window, now=now)
    return sorted((item.entry_fqn, item.line_fqn) for item in items)


def _news(*lines: str) -> list[tuple[str, str]]:
    """Every entry written on ``lines`` since the first comparing pass, with its line."""
    return sorted(
        (_entry_fqn(line, i), branch_fqn(PID, REPO, line)) for line in lines for i in range(ENTRIES_PER_LINE)
    )


async def test_a_project_whose_served_lines_no_pass_has_written_is_listed_on_every_active_line(
    graph: WorkCountingRepository,
) -> None:
    await _world(graph)
    await _serving(graph, None)

    assert await _listed(graph) == _news(*LINES)


async def test_of_the_lines_a_pass_served_only_the_project_s_active_ones_are_listed(
    graph: WorkCountingRepository,
) -> None:
    """The state names what the last pass served; a line deleted since, and one that is not the project's,
    answer nothing — and neither does a line the pass did not serve."""
    await _world(graph)
    await _serving(graph, [
        branch_fqn(PID, REPO, "feat/a"), branch_fqn(PID, REPO, GONE), branch_fqn(OTHER_PID, OTHER_REPO, "main"),
    ])

    assert await _listed(graph) == _news("feat/a")


async def test_a_pass_that_served_no_line_leaves_nothing_to_list(graph: WorkCountingRepository) -> None:
    await _world(graph)
    await _serving(graph, [])
    nothing = await _listed(graph)
    await _serving(graph, FORMS["the lines served"])

    assert (nothing, await _listed(graph)) == ([], _news(*LINES)), "the same world lists once lines are served"


@pytest.mark.parametrize("form", list(FORMS))
async def test_an_entry_edited_inside_the_quiet_window_waits_whichever_statement_lists(
    graph: WorkCountingRepository, form: str,
) -> None:
    await _world(graph)
    await _serving(graph, FORMS[form])
    after_the_window = datetime.now(UTC) + DEFAULT_QUIET_WINDOW + timedelta(minutes=1)

    waiting = await _listed(graph, DEFAULT_QUIET_WINDOW)
    listed = await _listed(graph, DEFAULT_QUIET_WINDOW, after_the_window)

    assert (waiting, listed) == ([], _news(*LINES))


async def _alike(repo: WorkCountingRepository, label: str, seed_fqn: str, stems: tuple[str, str], count: int) -> None:
    """``count`` nodes like the one the product wrote at ``seed_fqn`` — its labels and its properties — each
    under an fqn and a name of its own (``stems`` and a number), behind the label's fqn index."""
    for start in range(0, count, PAGE):
        async with repo.write_transaction(label) as tx:
            await tx.query(
                f"MATCH (seed:{label} {{fqn: $seed}}) UNWIND range($start, $end - 1) AS i "
                "CREATE (n:$(labels(seed))) SET n = properties(seed), "
                "n.fqn = $fqn + toString(i), n.name = $name + toString(i)",
                seed=seed_fqn, fqn=stems[0], name=stems[1], start=start, end=min(count, start + PAGE),
            )


async def _an_installation_around(repo: WorkCountingRepository) -> None:
    """`FOREIGN_LINES` more lines of the other project, and `OWN_CODE` functions of the listed one."""
    await _alike(
        repo, BRANCH_LABEL, branch_fqn(OTHER_PID, OTHER_REPO, "main"),
        (branch_fqn(OTHER_PID, OTHER_REPO, "line/"), "line/"), FOREIGN_LINES,
    )
    seed = f"{PID}::python_function/m.f"
    await repo.upsert_node("Function", seed, {
        "project_id": PID, "name": "f", "file_path": "repo/m.py", "ast_fingerprint": "fp-f",
    })
    await _alike(repo, "Function", seed, (f"{seed}-", "f-"), OWN_CODE)
    held = await repo.query(
        "MATCH (b:Branch) WITH count(b) AS lines MATCH (f:Function {project_id: $pid}) RETURN lines, count(f) AS code",
        pid=PID,
    )
    assert (held[0]["lines"], held[0]["code"]) == (len(LINES) + 2 + FOREIGN_LINES, OWN_CODE + 1), held


async def _counted(repo: WorkCountingRepository, served: list[str] | None) -> tuple[Work, list[tuple[str, str]]]:
    await _serving(repo, served)
    async with repo.counting(PID) as work:
        listed = await _listed(repo)
    return work, listed


async def test_a_listing_reads_the_store_no_more_once_other_lines_and_the_project_s_code_stand_beside_it(
    graph: WorkCountingRepository,
) -> None:
    await _world(graph)
    alone = {form: await _counted(graph, served) for form, served in FORMS.items()}
    await _an_installation_around(graph)
    crowded = {form: await _counted(graph, served) for form, served in FORMS.items()}

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nforeign lines {FOREIGN_LINES}, own code {OWN_CODE}: "
        + "; ".join(f"{form}: alone {alone[form][0]}, crowded {crowded[form][0]}" for form in FORMS),
    )
    for form in FORMS:
        (before, listed), (after, listed_after) = alone[form], crowded[form]
        assert listed == listed_after == _news(*LINES), f"{form}: the listing no longer answers the project's news"
        assert (after.statements, after.db_hits) == (before.statements, before.db_hits), (
            f"{form}: the listing read the store {after.db_hits} times beside {FOREIGN_LINES} lines of another "
            f"project and {OWN_CODE} functions of its own, {before.db_hits} without them; grown most in "
            f"{after.hits_beyond(before)}"
        )
