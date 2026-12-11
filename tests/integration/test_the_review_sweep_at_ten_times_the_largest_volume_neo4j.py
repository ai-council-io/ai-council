"""The knowledge-review sweep at ten times the largest measured volume, against a real Neo4j
(ADR-195, KC-2.3).

What grows, from `tests/scale_profile.py`:

- the lines a base line reads: every branch merged into it (huge-crm: 2 599; here 25 990, written by the
  sweep's own writer `sync_branches`), each an overlay scope in `visibility.read_layers`;
- the positions one line holds, and the code they were checked on: 2 520 positions (ten times the
  most entries one reader was shown in a day), each checked on its own function.

The sweep reads the base line's code for every identity its positions name. Asked of every layer
the line reads, that is 25 991 layers by 2 520 identities — 65 million addresses — and it was, until
`claims.line_layers` dropped the layers that hold no node. That version is red here: it does not
finish inside the bound, if it does not run out of memory first.

The carry (KR-12) grows with the same positions: every one of the 2 520 may read a verdict whose
unread code moved, so one pass may offer every one of them. Its own bound is
`CARRY_CANDIDATES_PER_PASS` (2 500) — a bound of the product, not a measurement: no carry had run on
a real installation when it was set.

The completion of checks a line outran (KR-14) grows with the same positions: any of them may hold a
verdict recorded after its line moved on. Listed, completed against the files git says changed, and
swept after — each inside its own bound.

The confirmation of raises by git (KR-17) grows with what one pass raises: every one of the 2 520
positions may be raised at once. Its bound is `UNCONFIRMED_RAISES_PER_PASS` (2 500), the carry's; what
stands past it is named and judged by the next pass, and the carry reads only what git confirmed.

Which lines a pass serves (KR-16) grows with the lines a project keeps beside its base and the tasks
standing on them: 25 990 live lines here (ten times huge-crm's branches, none merged) and 115 130 standing
tasks (ten times the largest queue, `REVIEW_REQUESTS_LARGEST`), half of each on lines nobody worked on
inside the activity window. Judging a line is arithmetic, and closing what stands on the idle ones is
one statement — a statement per idle line is what makes the pass slower than one serving every line.

How a pass is judged against its control (KR-21). Not by seconds: a warmed pass over this world took
0.6 s or 2 s on the same code (2026-10-28), and the ratio of two such passes was noise at any slack.
By the work the database counts — `tests/neo4j_work.py`, `PROFILE` on every statement the repository
issues: the arm runs no more statements than its control (no round trip per position, line or
identity) and reads no more than a stated multiple of its store accesses (no read per position inside
a statement). Time stays only as the absolute ceiling every pass must stay under, `SWEEP_BOUND_S`.

Why arms are compared inside one run, never with a number written down: an access count is the count
of the plan the statement ran on, and the plan has followed two things that are not the code. The
store's statistics — `claim-reviews:replaced-from`, `raise` and `close-out-of-scope` scanned on some
runs and sought on others until KR-22 pinned their seeks (`USING INDEX SEEK`). And the schema: this
world was written with bare Cypher, so a label's fqn index existed only if an earlier test file had
written the label through the product's write path, and one pass cost 38 476 717 accesses in a run of
its own against about 356 000 after other files (2026-10-28, KR-24). The world's nodes are written
inside `write_transaction(<their labels>)` now, which indexes each label as the product does, and
`counting(PID)` refuses a world whose node type has no fqn index (`tests/neo4j_work.py`).
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.branches import BranchSpec, MergeSpec, branch_fqn, sync_branches
from graph_service.domain.claim_carry import CARRY_CANDIDATES_PER_PASS, CARRY_HOLDOUT_EVERY
from graph_service.domain.claim_carrying import CarryFinding, carry_claim_reviews, list_carry_candidates
from graph_service.domain.claim_confirming import (
    UNCONFIRMED_RAISES_PER_PASS,
    RaiseFinding,
    confirm_raises,
    list_unconfirmed_raises,
)
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_measuring import CheckFinding, complete_pending_checks, list_pending_checks
from graph_service.domain.claim_reviews import (
    DEFAULT_CODE_QUIET_WINDOW,
    NO_ACTIVITY_WINDOW,
    REASON_CODE_CHANGED,
    REQUEST_LABEL,
    STATE_LABEL,
    RequestSpec,
    Serving,
    SweepReport,
    _request_props,
    request_fqn,
    review_state_fqn,
    sweep_claim_reviews,
)
from graph_service.domain.claims import (
    UNKNOWN_FINGERPRINT,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Ground,
    apply_claim_delta,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

from tests.neo4j_work import Work, WorkCountingRepository
from tests.scale_profile import HEADROOM, HUGE_CRM, REVIEW_REQUESTS_LARGEST, WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "aaaaaaaa-1111-2222-3333-444444444444"
REPO = "bbbbbbbb-1111-2222-3333-444444444444"
LINES = HEADROOM * HUGE_CRM.branches
POSITIONS = HEADROOM * WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY
FUNCTIONS_PER_FILE = 10
MOVED = 25
#: Of the symbols moved, the ones under a position code checks — the even indices (R-KR-58).
CHECKED_MOVED = len(range(0, MOVED, 2))

#: Seconds. A sweep of this world took well under this on a development machine (2026-10-01); a
#: sweep asking every layer about every identity does not end inside it.
SWEEP_BOUND_S = 120

#: The most store accesses the pass may make with the code quiet window on, as a multiple of the pass
#: with it off (KR-6). The window is arithmetic on the requests a pass RAISES — 25 here against 2 520
#: positions read — so it should add no statement and next to no read; a read per position inside a
#: statement is what this catches. 1.5 was the item's slack in seconds and is kept as the share of
#: extra work allowed; both counts are printed so the real cost is readable.
WINDOW_WORK_CEILING = 1.5

#: Seconds for one call carrying every candidate of the largest pass — the per-call bound of the
#: neighbouring volume tests of review writes.
CARRY_BOUND_S = 60
#: The most store accesses a pass offering every shift to the carry may make, as a multiple of a pass
#: over the same world raising the same number of requests with nothing to carry. The carry adds one
#: read per pass and arithmetic per position; a statement per candidate (2 520 more round trips) is
#: what the statement count catches, a read per candidate inside a statement what this catches.
CARRY_WORK_CEILING = 1.25

#: Tasks standing across the live lines of the lines world (KR-16).
STANDING = HEADROOM * REVIEW_REQUESTS_LARGEST
#: The activity window graph-service ships (`settings.branch_overlay_active_days`).
ACTIVE_DAYS = 30
#: The most store accesses a pass with half the lines idle may make, as a multiple of the same world
#: with every line worked on (KR-16). Serving fewer lines is no more work: judging a line is arithmetic,
#: so a statement or a read per idle line is the regression — the carry's share, for the same reason.
IDLE_LINES_WORK_CEILING = 1.25

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-42")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[WorkCountingRepository, None]:
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = WorkCountingRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


def _identity(i: int) -> str:
    return f"python_function/m{i // FUNCTIONS_PER_FILE}.f{i}"


async def _counted(
    repo: WorkCountingRepository, *, code_quiet_window: timedelta = timedelta(0),
    serving: Serving = NO_ACTIVITY_WINDOW,
) -> tuple[float, Work, SweepReport]:
    """One pass of the sweep: how long it took, the work it cost the database, and what it said."""
    async with repo.counting(PID) as work:
        started = time.monotonic()
        report = await sweep_claim_reviews(
            repo, project_id=PID, code_quiet_window=code_quiet_window, serving=serving,
        )
        seconds = time.monotonic() - started
    return seconds, work, report


def _costs_no_more(arm: Work, control: Work, *, ceiling: float, what: str) -> None:
    """The arm runs no statement more than its control and reads at most ``ceiling`` times its store."""
    assert arm.statements <= control.statements, (
        f"{what} ran {arm.statements - control.statements} statement(s) more than its control: "
        f"{arm} against {control}; more of {arm.statements_beyond(control)}"
    )
    assert arm.db_hits <= control.db_hits * ceiling, (
        f"{what} read the store {arm.db_hits / control.db_hits:.2f}x as often as its control "
        f"(at most {ceiling}x): {arm} against {control}; grown most in {arm.hits_beyond(control)}"
    )


async def _base_code(repo: Neo4jRepository) -> None:
    """The base graph the analysis writes: one file per ten functions, each function stamped."""
    files = POSITIONS // FUNCTIONS_PER_FILE
    async with repo.write_transaction("File", "Function") as tx:
        await tx.query(
            "UNWIND range(0, $files - 1) AS i "
            "MERGE (f:File {fqn: $pid + '::file/repo/m' + toString(i) + '.py'}) "
            "SET f:Entity, f:BaseEntity, f.project_id = $pid, f.path = 'repo/m' + toString(i) + '.py'",
            files=files, pid=PID,
        )
        await tx.query(
            "UNWIND range(0, $n - 1) AS i "
            "MERGE (n:Function {fqn: $pid + '::python_function/m' + toString(i / $per) + '.f' + toString(i)}) "
            "SET n:Entity, n:BaseEntity, n.project_id = $pid, n.name = 'f' + toString(i), "
            "    n.file_path = 'repo/m' + toString(i / $per) + '.py', n.ast_fingerprint = 'fp-' + toString(i)",
            n=POSITIONS, per=FUNCTIONS_PER_FILE, pid=PID,
        )


async def _knowledge_entries(repo: Neo4jRepository, project_id: str) -> list[str]:
    """``POSITIONS`` knowledge entries of ``project_id``, written a day ago; their fqns."""
    entries = [f"{project_id}::knowledge/note/{i}" for i in range(POSITIONS)]
    async with repo.write_transaction("KnowledgeEntry") as tx:
        await tx.query(
            "UNWIND $fqns AS fqn MERGE (k:KnowledgeEntry {fqn: fqn}) "
            "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1', k.updated_at = datetime() - duration('P1D')",
            fqns=entries, pid=project_id,
        )
    return entries


async def test_a_base_line_with_every_branch_merged_is_swept_inside_the_bound(
    graph: WorkCountingRepository,
) -> None:
    features = [f"feat/{i}" for i in range(LINES)]
    stats = await sync_branches(
        graph, project_id=PID, repo_id=REPO,
        branches=[
            BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
            *(BranchSpec(name=name, status="merged", parent="main") for name in features),
        ],
        merges=[MergeSpec(source=name, target="main") for name in features],
    )
    assert not stats.refused, stats.refused
    await _base_code(graph)
    entries = await _knowledge_entries(graph, PID)
    outcome = await apply_claim_delta(graph, line=ReviewLine(PID, REPO, "main"), ops=[
        ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(
                # Half the positions are decisions (R-KR-58): on stable 2026-10-20 decisions were
                # 971 of 2 315 live positions, and the rule reads every one of them before any
                # signature is computed — so the pass must not get slower for having them.
                kind="code_description" if i % 2 == 0 else "decision",
                check=CodeCheck(commit="c1", fingerprints={_identity(i): f"fp-{i}"}),
            ),
        )
        for i, entry in enumerate(entries)
    ])
    assert (len(outcome.applied), outcome.refused) == (POSITIONS, [])
    await sweep_claim_reviews(graph, project_id=PID)
    await graph.query(
        "UNWIND range(0, $moved - 1) AS i "
        "MATCH (n:Function {fqn: $pid + '::python_function/m' + toString(i / $per) + '.f' + toString(i)}) "
        "SET n.ast_fingerprint = 'moved-' + toString(i)",
        moved=MOVED, per=FUNCTIONS_PER_FILE, pid=PID,
    )

    plain_s, plain_work, report = await _counted(graph)
    # The same world again, now with the shipped code window (KR-6). The requests are already
    # raised, so this pass finds the same states and merges onto the same keys — the only
    # difference is the window's arithmetic.
    windowed_s, windowed_work, windowed = await _counted(graph, code_quiet_window=DEFAULT_CODE_QUIET_WINDOW)

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nlines {LINES + 1}, positions {POSITIONS}: sweep with no code window {plain_work}, "
        f"{plain_s:.1f} s; with it {windowed_work}, {windowed_s:.1f} s; found {report.found}, "
        f"kind_exempt {report.kind_exempt}",
    )
    assert report.found == {REASON_CODE_CHANGED: CHECKED_MOVED}
    assert report.raised == CHECKED_MOVED
    assert report.kind_exempt == POSITIONS // 2, (
        "every decision is passed over, whether its code moved or not"
    )
    assert windowed.found == {REASON_CODE_CHANGED: CHECKED_MOVED}, (
        "the window decides WHEN a request is taken, never whether it is raised"
    )
    assert windowed.already == CHECKED_MOVED, "the same states, merged onto the same keys"
    assert plain_s < SWEEP_BOUND_S, f"the sweep took {plain_s:.1f} s"
    assert windowed_s < SWEEP_BOUND_S, f"the windowed sweep took {windowed_s:.1f} s"
    _costs_no_more(windowed_work, plain_work, ceiling=WINDOW_WORK_CEILING, what="the code window")


async def _carry_world(repo: Neo4jRepository, project_id: str, *, moved_read: bool) -> None:
    """``POSITIONS`` code verdicts on one line at ``c1``, each having READ ``f(2i)`` and quoted it,
    over code that also holds ``f(2i + 1)`` it did not read; then ``main`` moves to ``c2`` and every
    read function moves (``moved_read``) or every unread one does."""
    await sync_branches(repo, project_id=project_id, repo_id=REPO, branches=[
        BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
    ], merges=[])
    async with repo.write_transaction("Function") as tx:
        await tx.query(
            "UNWIND range(0, $n - 1) AS i "
            "MERGE (n:Function {fqn: $pid + '::python_function/m' + toString(i / $per) + '.f' + toString(i)}) "
            "SET n:Entity, n:BaseEntity, n.project_id = $pid, n.name = 'f' + toString(i), "
            "    n.file_path = 'repo/m' + toString(i / $per) + '.py', n.ast_fingerprint = 'fp-' + toString(i)",
            n=2 * POSITIONS, per=FUNCTIONS_PER_FILE, pid=project_id,
        )
    entries = await _knowledge_entries(repo, project_id)
    outcome = await apply_claim_delta(repo, line=ReviewLine(project_id, REPO, "main"), ops=[
        ClaimOp(op="add", entry_fqn=entry, entry_hash_read="h1", content=ClaimContent(
            kind="code_description", written_at="2026-10-20T00:00:00+00:00",
            code_committed_at="2026-10-21T10:00:00+00:00", checked_whole=True,
            check=CodeCheck(commit="c1", fingerprints={
                _identity(2 * i): f"fp-{2 * i}", _identity(2 * i + 1): f"fp-{2 * i + 1}",
            }),
            checked_symbols=(_identity(2 * i),),
            grounds=(Ground("code", f"m{2 * i // FUNCTIONS_PER_FILE}.py", f"def f{2 * i}():"),),
        ))
        for i, entry in enumerate(entries)
    ])
    assert (len(outcome.applied), outcome.refused) == (POSITIONS, [])
    await repo.query(
        "UNWIND range(0, $n - 1) AS i "
        "MATCH (n:Function {fqn: $pid + '::python_function/m' + toString((2 * i + $odd) / $per) + '.f' "
        "      + toString(2 * i + $odd)}) "
        "SET n.ast_fingerprint = 'moved-' + n.ast_fingerprint",
        n=POSITIONS, odd=0 if moved_read else 1, per=FUNCTIONS_PER_FILE, pid=project_id,
    )
    await repo.query(
        "MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c2', b.tip_committed_at = '2026-10-22T08:00:00+00:00'",
        b=f"{project_id}::branch/{REPO}/main",
    )


#: Every file of the carry world — git's answer when each holds a function that moved.
CARRY_FILES = tuple(f"repo/m{k}.py" for k in range(2 * POSITIONS // FUNCTIONS_PER_FILE))


async def _git_judges(repo: Neo4jRepository, changed: tuple[str, ...]) -> list[tuple[float, int, float, int]]:
    """The orchestrator's half, pass after pass until nothing stands: per pass, how long the listing
    took, how many stood past it, how long the confirmation took, and how many it closed."""
    passes = []
    while True:
        started = time.monotonic()
        raises, standing = await list_unconfirmed_raises(repo, project_id=PID)
        listed_s = time.monotonic() - started
        if not raises:
            return passes
        started = time.monotonic()
        report = await confirm_raises(repo, project_id=PID, findings=[
            RaiseFinding(r.request_fqn, r.from_sha, r.to_sha, changed_paths=changed) for r in raises
        ])
        passes.append((listed_s, standing, time.monotonic() - started, report.closed))
        assert report.confirmed + report.unconfirmed == len(raises), "every listed raise is judged"


async def _swept(repo: WorkCountingRepository, *, moved_read: bool) -> tuple[float, Work, SweepReport]:
    """A fresh carry world swept once — how long the pass took, its work, and what it said."""
    await repo.query("MATCH (n) DETACH DELETE n")
    await _carry_world(repo, PID, moved_read=moved_read)
    return await _counted(repo)


async def test_the_largest_line_s_carries_are_offered_listed_and_written_inside_their_bounds(
    graph: WorkCountingRepository,
) -> None:
    # Each side twice, alternating, each on a world of its own: a pass over a world that already
    # holds the other side's requests does other work (measured 2026-10-22 in seconds: 2.3x one way,
    # 1.6x the other). The second round of each side is the count's own repeat.
    asked_runs, offered_runs = [], []
    for _ in range(2):
        asked_runs.append(await _swept(graph, moved_read=True))
        offered_runs.append(await _swept(graph, moved_read=False))
    _, asked_work, control = asked_runs[-1]
    _, offered_work, report = offered_runs[-1]
    judged = await _git_judges(graph, CARRY_FILES)
    started = time.monotonic()
    candidates, standing = await list_carry_candidates(graph, project_id=PID)
    listed_s = time.monotonic() - started
    _, past = await list_carry_candidates(graph, project_id=PID, limit=1_000)
    started = time.monotonic()
    written = await carry_claim_reviews(
        graph, project_id=PID, findings=[CarryFinding(c.request_fqn, True, "") for c in candidates],
    )
    carry_s = time.monotonic() - started

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\npositions {POSITIONS}: sweep with nothing to carry {[str(w) for _, w, _ in asked_runs]}, offering "
        f"{report.carry_candidates} + {report.carry_holdouts} holdouts {[str(w) for _, w, _ in offered_runs]} "
        f"(seconds {[round(t, 1) for t, _, _ in asked_runs]} / {[round(t, 1) for t, _, _ in offered_runs]}); "
        f"listed {len(candidates)} in {listed_s:.1f} s; carried {written.carried} in {carry_s:.1f} s; git judged in "
        f"passes {[(round(listed, 1), past, round(confirmed, 1)) for listed, past, confirmed, _ in judged]}",
    )
    assert [past_bound for _, past_bound, _, _ in judged] == [POSITIONS - UNCONFIRMED_RAISES_PER_PASS, 0], (
        "one pass judges at most its bound, and names what stands past it"
    )
    assert all(listed < CARRY_BOUND_S and confirmed < CARRY_BOUND_S for listed, _, confirmed, _ in judged)
    assert sum(closed for *_, closed in judged) == 0, "every file git named changed: nothing is closed"
    assert (control.raised, control.carry_candidates, control.carry_holdouts) == (POSITIONS, 0, 0), (
        "a move of what each verdict read is asked, never offered"
    )
    assert report.raised == POSITIONS
    assert report.carry_candidates + report.carry_holdouts == POSITIONS
    assert POSITIONS // CARRY_HOLDOUT_EVERY // 2 < report.carry_holdouts < 2 * POSITIONS // CARRY_HOLDOUT_EVERY
    assert (len(candidates), standing) == (report.carry_candidates, 0)
    assert report.carry_candidates <= CARRY_CANDIDATES_PER_PASS
    assert past == report.carry_candidates - 1_000, "what stands past the bound is named"
    assert (written.carried, written.refused, written.stale) == (report.carry_candidates, 0, 0)
    slowest = max(seconds for seconds, _, _ in asked_runs + offered_runs)
    assert slowest < SWEEP_BOUND_S, f"a pass took {slowest:.1f} s"
    _costs_no_more(offered_work, asked_work, ceiling=CARRY_WORK_CEILING, what="offering to the carry")
    assert listed_s < CARRY_BOUND_S, f"listing took {listed_s:.1f} s"
    assert carry_s < CARRY_BOUND_S, f"carrying took {carry_s:.1f} s"


#: The symbols a verdict QUOTED that join its check beside the one its entry names (KR-13). Three — the
#: item's figure for a position of the profile; on stable 2026-10-22 an answered code task quoted a
#: median of 3 code grounds (6 818 over 2 083 answers).
QUOTED_PER_POSITION = 3
#: The most store accesses a pass over checks that hold the quoted symbols may make, as a multiple of
#: the same world without them. Not a slack: each position legitimately reads its quoted identities
#: beside its own, so the ceiling is derived from the world — one identity a position becomes
#: ``1 + QUOTED_PER_POSITION``. A read per identity inside a statement stays under it; the regression
#: it catches is reading more than the identities the checks hold, or a statement per identity.
QUOTED_WORK_CEILING = 1 + QUOTED_PER_POSITION


def _quoted(i: int) -> list[str]:
    """The symbols position ``i``'s verdict quoted: its file's next three functions, never its own."""
    first = i // FUNCTIONS_PER_FILE * FUNCTIONS_PER_FILE
    return [_identity(first + (i + k) % FUNCTIONS_PER_FILE) for k in range(1, QUOTED_PER_POSITION + 1)]


async def _quoted_sweep(repo: WorkCountingRepository, *, quoted: bool) -> tuple[float, Work, SweepReport]:
    """A fresh world of ``POSITIONS`` checks — each on its own function, with the three it quoted when
    ``quoted`` — swept once after ``MOVED`` functions moved."""
    await repo.query("MATCH (n) DETACH DELETE n")
    await sync_branches(repo, project_id=PID, repo_id=REPO, branches=[
        BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
    ], merges=[])
    await _base_code(repo)
    entries = await _knowledge_entries(repo, PID)
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[
        ClaimOp(op="add", entry_fqn=entry, entry_hash_read="h1", content=ClaimContent(
            kind="code_description",
            check=CodeCheck(commit="c1", fingerprints={
                identity: f"fp-{identity.rsplit('.f', 1)[1]}"
                for identity in (_identity(i), *(_quoted(i) if quoted else ()))
            }),
        ))
        for i, entry in enumerate(entries)
    ])
    assert (len(outcome.applied), outcome.refused) == (POSITIONS, [])
    await repo.query(
        "UNWIND range(0, $moved - 1) AS i "
        "MATCH (n:Function {fqn: $pid + '::python_function/m' + toString(i / $per) + '.f' + toString(i)}) "
        "SET n.ast_fingerprint = 'moved-' + toString(i)",
        moved=MOVED, per=FUNCTIONS_PER_FILE, pid=PID,
    )
    return await _counted(repo)


async def test_the_largest_pass_s_raises_git_did_not_confirm_are_closed_inside_their_bounds(
    graph: WorkCountingRepository,
) -> None:
    """Every read function moved in the graph and git names no file: each raise is a phantom, and every
    one is closed — the pass's write of its closures is the volume here."""
    _, _, report = await _swept(graph, moved_read=True)

    judged = await _git_judges(graph, ())

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nraised {report.raised}; git judged in passes "
        f"{[(round(listed, 1), past, round(confirmed, 1), closed) for listed, past, confirmed, closed in judged]}",
    )
    assert report.raised == POSITIONS
    assert [closed for *_, closed in judged] == [UNCONFIRMED_RAISES_PER_PASS, POSITIONS - UNCONFIRMED_RAISES_PER_PASS]
    assert all(listed < CARRY_BOUND_S and confirmed < CARRY_BOUND_S for listed, _, confirmed, _ in judged)
    assert await list_carry_candidates(graph, project_id=PID) == ([], 0), "nothing closed is offered to the carry"


async def test_checks_holding_what_their_verdicts_quoted_are_swept_inside_the_bound(
    graph: WorkCountingRepository,
) -> None:
    """KR-13 makes every check larger: the code a verdict quoted joins the code its entry names, so a
    pass reads four identities a position where it read one. The pass must not pay per identity."""
    plain_runs, quoted_runs = [], []
    for _ in range(2):
        plain_runs.append(await _quoted_sweep(graph, quoted=False))
        quoted_runs.append(await _quoted_sweep(graph, quoted=True))
    _, plain_work, plain = plain_runs[-1]
    _, quoted_work, report = quoted_runs[-1]

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\npositions {POSITIONS}, +{QUOTED_PER_POSITION} quoted symbols each: sweep without them "
        f"{[str(w) for _, w, _ in plain_runs]}, with them {[str(w) for _, w, _ in quoted_runs]} (seconds "
        f"{[round(t, 1) for t, _, _ in plain_runs]} / {[round(t, 1) for t, _, _ in quoted_runs]}); "
        f"raised {plain.raised} / {report.raised}",
    )
    moved = {_identity(i) for i in range(MOVED)}
    assert plain.raised == MOVED
    assert report.raised == sum(
        1 for i in range(POSITIONS) if moved & {_identity(i), *_quoted(i)}
    ), "a move of a quoted symbol is seen like a move of the named one"
    slowest = max(seconds for seconds, _, _ in plain_runs + quoted_runs)
    assert slowest < SWEEP_BOUND_S, f"a sweep took {slowest:.1f} s"
    _costs_no_more(quoted_work, plain_work, ceiling=QUOTED_WORK_CEILING, what="the quoted symbols")


#: KR-14: the share of positions whose verdict came back after the line moved on — 18 of 2 240 answered
#: code tasks over 14 days on stable (2026-10-23, 0.8 %); five per cent here, every one on one line.
PENDING_EVERY = 20
PENDING = len(range(0, POSITIONS, PENDING_EVERY))
#: Seconds: listing every pending check of the largest line, and completing all of them in one call.
PENDING_LIST_BOUND_S = 5
PENDING_COMPLETE_BOUND_S = 10
#: The most store accesses the detection after a completion may make, as a multiple of the same world
#: that never held an unknown fingerprint — the carry's share. A completed check reads as the code it
#: was checked on, so the two should cost the same; re-reading what was completed is what this catches.
PENDING_WORK_CEILING = 1.25


async def _pending_world(repo: Neo4jRepository, *, pending: bool) -> None:
    """``POSITIONS`` checks on ``main`` at ``c1``, each on its own function; every ``PENDING_EVERY``-th
    recorded after the line moved on (its code unknown) when ``pending``. ``main`` stands on ``c2``."""
    await repo.query("MATCH (n) DETACH DELETE n")
    await sync_branches(repo, project_id=PID, repo_id=REPO, branches=[
        BranchSpec(name="main", is_default=True, is_base=True, parent_inferred=False),
    ], merges=[])
    await _base_code(repo)
    entries = await _knowledge_entries(repo, PID)
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[
        ClaimOp(op="add", entry_fqn=entry, entry_hash_read="h1", content=ClaimContent(
            kind="code_description", check=CodeCheck(commit="c1", fingerprints={
                _identity(i): UNKNOWN_FINGERPRINT if pending and i % PENDING_EVERY == 0 else f"fp-{i}",
            }),
        ))
        for i, entry in enumerate(entries)
    ])
    assert (len(outcome.applied), outcome.refused) == (POSITIONS, [])
    await repo.query(
        "MATCH (b:Branch {fqn: $b}) SET b.tip_sha = 'c2', b.tip_committed_at = '2026-10-22T18:12:50+00:00'",
        b=f"{PID}::branch/{REPO}/main",
    )


async def _warmed_sweep(repo: WorkCountingRepository) -> tuple[float, Work, SweepReport]:
    """One pass not measured, then the measured one (KR-21). The world is rebuilt before each arm, and
    the arm after a completion ran behind the listing and the completion, which read the same nodes:
    it met a warm store and the other arm a cold one. The work counted does not depend on it; the time
    the ceiling judges does."""
    await sweep_claim_reviews(repo, project_id=PID, code_quiet_window=timedelta(0))
    return await _counted(repo)


async def test_the_largest_line_s_pending_checks_are_listed_and_completed_inside_their_bounds(
    graph: WorkCountingRepository,
) -> None:
    """KR-14: a pass lists every position whose check names unknown code, completes them from the files
    git says did not change — every odd file changed here, none a pending position's — and the
    detection after it costs what a pass over checks that were never unknown costs."""
    changed = tuple(f"repo/m{k}.py" for k in range(1, POSITIONS // FUNCTIONS_PER_FILE, 2))
    plain_runs, completed_runs, listed_s, complete_s, listings, reports = [], [], [], [], [], []
    for _ in range(2):
        await _pending_world(graph, pending=False)
        plain_runs.append(await _warmed_sweep(graph))
        await _pending_world(graph, pending=True)
        started = time.monotonic()
        listings.append(await list_pending_checks(graph, project_id=PID))
        listed_s.append(time.monotonic() - started)
        started = time.monotonic()
        reports.append(await complete_pending_checks(graph, project_id=PID, findings=[
            CheckFinding(c.claim_fqn, c.from_sha, c.to_sha, changed_paths=changed) for c in listings[-1][0]
        ]))
        complete_s.append(time.monotonic() - started)
        completed_runs.append(await _warmed_sweep(graph))
    (checks, standing), report = listings[-1], reports[-1]
    _, plain_work, plain = plain_runs[-1]
    _, completed_work, after = completed_runs[-1]
    plain_s = max(seconds for seconds, _, _ in plain_runs)
    completed_s = max(seconds for seconds, _, _ in completed_runs)

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\npositions {POSITIONS}, {PENDING} pending: listed in {[round(t, 1) for t in listed_s]} s, completed in "
        f"{[round(t, 1) for t in complete_s]} s against {len(changed)} changed files; sweep after "
        f"{[str(w) for _, w, _ in completed_runs]}, never pending {[str(w) for _, w, _ in plain_runs]}; "
        f"warmed seconds after {[round(t, 2) for t, _, _ in completed_runs]}, never pending "
        f"{[round(t, 2) for t, _, _ in plain_runs]}",
    )
    assert (len(checks), standing) == (PENDING, 0)
    assert (report.measured, report.still_pending, report.stale) == (PENDING, 0, 0)
    assert plain.found == after.found == {}, "a completed check reads as the code it was checked on"
    assert max(listed_s) < PENDING_LIST_BOUND_S, f"listing took {listed_s} s"
    assert max(complete_s) < PENDING_COMPLETE_BOUND_S, f"completing took {complete_s} s"
    assert plain_s < SWEEP_BOUND_S, f"the sweep never pending took {plain_s:.1f} s"
    assert completed_s < SWEEP_BOUND_S, f"the sweep after took {completed_s:.1f} s"
    _costs_no_more(completed_work, plain_work, ceiling=PENDING_WORK_CEILING, what="the sweep after a completion")


def _stored(moment: datetime) -> str:
    """An instant as the branch sweep stores a commit's time."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _feature(i: int) -> str:
    return f"feat/{i}"


async def _lines_world(repo: Neo4jRepository) -> None:
    """``LINES`` live lines beside the base, every one committed yesterday — written by the branch sweep's
    own writer — and ``STANDING`` code tasks across them, raised through the review's own writer. An
    established project: its first comparing pass is long behind it. Every line was cut at one commit and
    committed to since: two sweeps, the first recording the tip each line was born at — a line still at it
    is a snapshot nobody works on (KR-19), and these are lines somebody works on."""
    yesterday = _stored(datetime.now(UTC) - timedelta(days=1))
    for tip in ("cut", "t"):
        stats = await sync_branches(repo, project_id=PID, repo_id=REPO, branches=[
            BranchSpec(name="main", tip_sha="c1", is_default=True, is_base=True, parent_inferred=False),
            *(
                BranchSpec(name=_feature(i), tip_sha=f"{tip}{i}", tip_committed_at=yesterday, parent="main")
                for i in range(LINES)
            ),
        ], merges=[])
        assert not stats.refused, stats.refused
    async with repo.write_transaction(STATE_LABEL) as tx:
        await tx.query(
            "MERGE (s:KnowledgeReviewState {fqn: $fqn}) "
            "SET s:Entity, s.project_id = $pid, s.enabled_at = $at, s.pairs_since = $at",
            fqn=review_state_fqn(PID), pid=PID, at="2026-01-01T00:00:00+00:00",
        )
    # Written as a raise writes a new request (`_request_props`), a page per transaction — not through one
    # `_raise`: its search for an older state of each row reads every request written before it in the same
    # transaction, which no index holds yet, and years of passes are not one transaction.
    stamp = datetime.now(UTC).isoformat()
    specs = [
        RequestSpec(
            entry_fqn=f"{PID}::knowledge/note/{i}", line_fqn=branch_fqn(PID, REPO, _feature(i % LINES)),
            incarnation="1", entry_hash="h1", code_signature=f"s{i}", reasons=(REASON_CODE_CHANGED,),
            not_before="",
        )
        for i in range(STANDING)
    ]
    for start in range(0, STANDING, 10_000):
        async with repo.write_transaction(REQUEST_LABEL) as tx:
            await tx.query(
                "UNWIND $rows AS row CREATE (r:ClaimReviewRequest:Entity:BaseEntity) "
                "SET r = row.props, r.fqn = row.fqn, r.status = 'pending', r.raised_at = $now",
                rows=[
                    {"fqn": request_fqn(PID, spec), "props": _request_props(PID, spec, stamp)}
                    for spec in specs[start:start + 10_000]
                ],
                now=stamp,
            )


async def _odd_lines_idle(repo: Neo4jRepository, *, idle: bool) -> None:
    """Every odd line last committed two months ago — or yesterday again; what an idle pass closed stands
    again, so each run judges the same world."""
    moment = datetime.now(UTC) - (timedelta(days=60) if idle else timedelta(days=1))
    await repo.query(
        "MATCH (b:Branch {project_id: $pid}) WHERE b.name STARTS WITH 'feat/' "
        "AND toInteger(split(b.name, '/')[1]) % 2 = 1 SET b.tip_committed_at = $at",
        pid=PID, at=_stored(moment),
    )
    await repo.query(
        "MATCH (r:ClaimReviewRequest {project_id: $pid}) WHERE r.status = 'obsolete' "
        "SET r.status = 'pending' REMOVE r.cause, r.cause_at, r.obsoleted_at",
        pid=PID,
    )


async def test_a_pass_with_half_the_lines_idle_costs_no_more_than_one_serving_every_line(
    graph: WorkCountingRepository,
) -> None:
    """Three passes, twice each on the same world: every line served; half of them idle with their tasks
    still standing — the pass after the rollout, which closes them; and half idle with nothing left there —
    every pass after it. Measured 2026-10-27: matching the idle lines' tasks costs 0.1-0.2 s, writing
    57 565 closures 1.2-2.2 s — a one-time cost, bounded here and printed, not compared."""
    await _lines_world(graph)
    serving = Serving(active_days=ACTIVE_DAYS)

    async def shipped_pass() -> tuple[float, Work, SweepReport]:
        return await _counted(graph, code_quiet_window=DEFAULT_CODE_QUIET_WINDOW, serving=serving)

    runs: dict[str, list[tuple[float, Work, SweepReport]]] = {"served": [], "closing": [], "idle": []}
    for _ in range(2):
        await _odd_lines_idle(graph, idle=False)
        runs["served"].append(await shipped_pass())
        await _odd_lines_idle(graph, idle=True)
        runs["closing"].append(await shipped_pass())
        runs["idle"].append(await shipped_pass())
    on_idle = sum(1 for i in range(STANDING) if (i % LINES) % 2 == 1)

    print(  # noqa: T201 — the measurement this test exists to take, read with -s
        f"\nlines {LINES + 1}, standing {STANDING}: "
        + "; ".join(
            f"{kind} {[str(w) for _, w, _ in timed]} in {[round(t, 1) for t, _, _ in timed]} s"
            for kind, timed in runs.items()
        )
        + f"; the closing pass closes {on_idle} tasks",
    )
    assert [(r.lines_inactive, r.closed_line_inactive) for _, _, r in runs["served"]] == [(0, 0), (0, 0)]
    assert [(r.lines, r.lines_inactive, r.closed_line_inactive) for _, _, r in runs["closing"]] == [
        (LINES + 1, LINES // 2, on_idle), (LINES + 1, LINES // 2, on_idle),
    ]
    assert [(r.lines_inactive, r.closed_line_inactive) for _, _, r in runs["idle"]] == [(LINES // 2, 0)] * 2
    for kind, timed in runs.items():
        slowest = max(seconds for seconds, _, _ in timed)
        assert slowest < SWEEP_BOUND_S, f"the {kind} pass took {slowest:.1f} s"
    _costs_no_more(
        runs["idle"][-1][1], runs["served"][-1][1], ceiling=IDLE_LINES_WORK_CEILING,
        what="serving half the lines",
    )
