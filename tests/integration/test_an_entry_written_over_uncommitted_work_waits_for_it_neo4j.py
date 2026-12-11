"""On a real Neo4j: an entry written over work its writer had not committed waits for that work
(R-KR-55, R-KR-54, KC-2.22).

The writer's hook reports its tree right after the write: the commit it stood on and the paths git
called dirty. graph-service keeps, on the entry, the dirty files the entry is about — with the
fingerprint its line had for each then — and the sweep lifts the mark when the line's copy of every
one of them moved. While it waits the entry's code is not checked; a week later the reviewer is
asked.

WHAT TURNS THESE RED: a dirty file the entry is not about kept on it; a file it documents through a
symbol, or only cites, missed; a new file it cites dropped; a clean tree that leaves an old mark; a
truncated reading that finds nothing called "read"; the mark lifted while the line's copy is unchanged,
or kept after it moved; an unmeasured copy taken for a moved one; an entry overdue before seven days,
or still named after its work landed; another project's entry written to; a file the writing session
only touched (provenance_basis "session_window", or no basis at all) taken for one the entry is about,
and a sweep that keeps such a file on a mark written before the basis existed; `awaits_its_work` true
for an entry whose tree was not read or kept no files, or with no answer for one — its readers ask NOT.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from itertools import product
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from graph_service.domain.provenance import BASIS_CITED, BASIS_SESSION_WINDOW
from graph_service.domain.uncommitted import (
    STATE_LANDED,
    STATE_OVERDUE,
    STATE_READ,
    STATE_UNKNOWN,
    OverdueWork,
    TreeState,
    awaits_its_work,
    landed_work,
    record_written_over,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-55")]

PID = "p-uncommitted"
ROOT = "/home/dev/checkout"
REPO = "ai-council"
NOW = datetime(2026, 10, 8, 12, 0, tzinfo=UTC)


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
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


async def _file(repo: Neo4jRepository, path: str, fingerprint: str | None, pid: str = PID) -> str:
    fqn = f"{pid}::file/{REPO}/{path}"
    await repo.query(
        "CREATE (f:Entity:File {fqn: $fqn, project_id: $pid, path: $path, name: $name}) "
        "SET f.file_fingerprint = $fp",
        fqn=fqn, pid=pid, path=f"{REPO}/{path}", name=path.rsplit("/", 1)[-1], fp=fingerprint,
    )
    return fqn


async def _fingerprint(repo: Neo4jRepository, path: str, fingerprint: str | None) -> None:
    await repo.query(
        "MATCH (f:File {fqn: $fqn}) SET f.file_fingerprint = $fp", fqn=f"{PID}::file/{REPO}/{path}", fp=fingerprint,
    )


async def _entry(
    repo: Neo4jRepository, name: str, *, documents: tuple[str, ...] = (), cites: tuple[str, ...] = (),
    pid: str = PID, basis: str | None = BASIS_CITED,
) -> str:
    """An entry, its documented targets and its provenance files; ``basis`` is how those files were
    obtained — None writes the shape every entry had before the basis was recorded."""
    fqn = f"{pid}::knowledge/note/{name}"
    await repo.query(
        "CREATE (k:Entity:KnowledgeEntry {fqn: $fqn, project_id: $pid, title: $name, type: 'note', "
        "content: 'body', content_hash: 'h'}) SET k.provenance_files = $cited, k.provenance_basis = $basis",
        fqn=fqn, pid=pid, name=name, cited=json.dumps(list(cites)), basis=basis,
    )
    for target in documents:
        await repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $k}), (t:Entity {fqn: $t}) MERGE (k)-[:DOCUMENTS]->(t)",
            k=fqn, t=target,
        )
    return fqn


async def _state(repo: Neo4jRepository, fqn: str) -> dict[str, Any]:
    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.uncommitted_state AS state, "
        "k.uncommitted_over AS over, k.uncommitted_files AS files, "
        f"{awaits_its_work('k')} AS waits",
        fqn=fqn,
    )
    row = dict(rows[0])
    row["files"] = json.loads(row["files"]) if row["files"] else None
    return row


def _read(*dirty: str, truncated: bool = False, work: dict[str, str] | None = None) -> TreeState:
    return TreeState(
        state=STATE_READ, head="abc1234", root=ROOT, dirty=dirty, truncated=truncated, fingerprints=work or {},
    )


async def _record(repo: Neo4jRepository, fqn: str, tree: TreeState, *, at: datetime = NOW) -> bool:
    return await record_written_over(
        repo, project_id=PID, entry_fqn=fqn, tree=tree, repo_roots=(REPO,), now=at,
    )


async def test_a_dirty_file_the_entry_documents_is_kept_with_the_line_s_fingerprint(graph: Neo4jRepository) -> None:
    doc = await _file(graph, "scripts/install.sh", "fp-1")
    await _file(graph, "README.md", "fp-r")
    entry = await _entry(graph, "install", documents=(doc,))

    await _record(graph, entry, _read("scripts/install.sh", "README.md"))

    got = await _state(graph, entry)
    assert got["state"] == STATE_READ and got["over"] == "abc1234"
    assert got["files"] == {f"{REPO}/scripts/install.sh": {"was": "fp-1", "work": None}}, (
        "README.md is not this entry's business"
    )
    assert got["waits"] is True


async def test_a_symbol_s_file_and_a_cited_file_are_the_entry_s_too(graph: Neo4jRepository) -> None:
    await _file(graph, "svc/app.py", "fp-a")
    await _file(graph, "svc/util.py", "fp-u")
    symbol = f"{PID}::python_function/svc.app.run"
    await graph.query(
        "CREATE (:Entity:Function {fqn: $f, project_id: $pid, name: 'run', file_path: $p})",
        f=symbol, pid=PID, p=f"{REPO}/svc/app.py",
    )
    entry = await _entry(graph, "run", documents=(symbol,), cites=("svc/util.py",))

    await _record(graph, entry, _read("svc/app.py", "svc/util.py"))

    assert (await _state(graph, entry))["files"] == {
        f"{REPO}/svc/app.py": {"was": "fp-a", "work": None}, f"{REPO}/svc/util.py": {"was": "fp-u", "work": None},
    }


async def test_a_new_file_the_entry_cites_waits_as_absent_and_one_it_does_not_is_dropped(
    graph: Neo4jRepository,
) -> None:
    entry = await _entry(graph, "new", cites=("svc/new_module.py",))

    await _record(graph, entry, _read("svc/new_module.py", "svc/other_new.py"))

    assert (await _state(graph, entry))["files"] == {"svc/new_module.py": {"was": "", "work": None}}


async def test_files_the_writing_session_touched_are_not_what_the_entry_is_about(graph: Neo4jRepository) -> None:
    """2026-10-28: a note on branch visibility documented a clean module, and its provenance held two
    documents its session had edited for another task. The mark said the note described uncommitted
    work in those documents."""
    doc = await _file(graph, "svc/visibility.py", "fp-v")
    await _file(graph, "docs/review.md", "fp-d")
    window = await _entry(
        graph, "window", documents=(doc,), cites=("docs/review.md",), basis=BASIS_SESSION_WINDOW,
    )
    cited = await _entry(graph, "cited", documents=(doc,), cites=("docs/review.md",), basis=BASIS_CITED)

    await _record(graph, window, _read("docs/review.md"))
    await _record(graph, cited, _read("docs/review.md"))

    got = await _state(graph, window)
    assert got["state"] == STATE_READ and got["files"] == {} and got["waits"] is False
    assert (await _state(graph, cited))["files"] == {f"{REPO}/docs/review.md": {"was": "fp-d", "work": None}}, (
        "control: the same file cited by the author is what the entry is about"
    )


async def test_files_of_an_unknown_basis_are_not_what_the_entry_is_about(graph: Neo4jRepository) -> None:
    """Entries written before the basis was recorded cannot say who named their files, and the hook
    filled most of them from the session: a mark needs a ground, and an unknown one is none."""
    await _file(graph, "docs/review.md", "fp-d")
    legacy = await _entry(graph, "legacy", cites=("docs/review.md",), basis=None)

    await _record(graph, legacy, _read("docs/review.md"))

    assert (await _state(graph, legacy))["files"] == {}


async def test_the_sweep_drops_a_waiting_file_the_entry_is_not_about(graph: Neo4jRepository) -> None:
    """A mark written before the basis counted keeps waiting for files the entry is not about — the
    sweep heals it: such a file leaves the record, a documented one stays, and an entry left with
    nothing has landed."""
    doc = await _file(graph, "svc/visibility.py", "fp-v")
    await _file(graph, "docs/review.md", "fp-d")
    mixed = await _entry(graph, "mixed", documents=(doc,), cites=("docs/review.md",), basis=BASIS_SESSION_WINDOW)
    only_window = await _entry(graph, "only", cites=("docs/review.md",), basis=None)
    for fqn, files in (
        (mixed, {f"{REPO}/svc/visibility.py": {"was": "fp-v", "work": None},
                 f"{REPO}/docs/review.md": {"was": "fp-d", "work": None}}),
        (only_window, {f"{REPO}/docs/review.md": {"was": "fp-d", "work": None}}),
    ):
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.uncommitted_state = $state, k.uncommitted_files = $files, "
            "k.uncommitted_at = $at, k.uncommitted_over = 'abc1234'",
            fqn=fqn, state=STATE_READ, files=json.dumps(files), at=NOW.isoformat(),
        )

    swept = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=1))

    assert (await _state(graph, mixed))["files"] == {f"{REPO}/svc/visibility.py": {"was": "fp-v", "work": None}}
    got = await _state(graph, only_window)
    assert got["state"] == STATE_LANDED and got["waits"] is False
    assert swept.landed == 1


async def test_a_clean_tree_lifts_an_earlier_mark(graph: Neo4jRepository) -> None:
    doc = await _file(graph, "scripts/install.sh", "fp-1")
    entry = await _entry(graph, "install", documents=(doc,))
    await _record(graph, entry, _read("scripts/install.sh"))

    await _record(graph, entry, _read())

    got = await _state(graph, entry)
    assert got["state"] == STATE_READ and got["files"] == {} and got["waits"] is False


async def test_a_truncated_reading_that_found_none_of_its_files_says_unknown(graph: Neo4jRepository) -> None:
    doc = await _file(graph, "scripts/install.sh", "fp-1")
    entry = await _entry(graph, "install", documents=(doc,))
    control = await _entry(graph, "control", documents=(doc,))

    await _record(graph, entry, _read("README.md", truncated=True))
    await _record(graph, control, _read("scripts/install.sh", truncated=True))

    assert (await _state(graph, entry))["state"] == STATE_UNKNOWN
    assert (await _state(graph, control))["state"] == STATE_READ, "found its file: what it found is read"


async def test_an_unreadable_tree_is_unknown_and_waits_for_nothing(graph: Neo4jRepository) -> None:
    entry = await _entry(graph, "x")

    await _record(graph, entry, TreeState(state=STATE_UNKNOWN))

    got = await _state(graph, entry)
    assert got["state"] == STATE_UNKNOWN and got["over"] == "" and got["waits"] is False


async def test_another_project_s_entry_is_not_written(graph: Neo4jRepository) -> None:
    foreign = await _entry(graph, "foreign", pid="p-other")

    assert await _record(graph, foreign, _read("README.md")) is False
    assert (await _state(graph, foreign))["state"] is None


async def test_the_mark_lifts_when_the_line_s_copy_moves_and_not_before(graph: Neo4jRepository) -> None:
    doc = await _file(graph, "scripts/install.sh", "fp-1")
    other = await _file(graph, "scripts/other.sh", "fp-o")
    entry = await _entry(graph, "install", documents=(doc, other))
    await _record(graph, entry, _read("scripts/install.sh", "scripts/other.sh"))

    first = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=1))
    assert (first.looked, first.landed) == (1, 0), "nothing moved: nothing landed"

    await _fingerprint(graph, "scripts/install.sh", "fp-2")
    second = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=2))
    got = await _state(graph, entry)
    assert second.landed == 0 and got["files"] == {f"{REPO}/scripts/other.sh": {"was": "fp-o", "work": None}}
    assert got["waits"]

    await _fingerprint(graph, "scripts/other.sh", "fp-o2")
    third = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=3))
    got = await _state(graph, entry)
    assert third.landed == 1 and got["state"] == STATE_LANDED and got["waits"] is False


async def test_a_cited_new_file_lands_when_it_appears(graph: Neo4jRepository) -> None:
    entry = await _entry(graph, "new", cites=("svc/new_module.py",))
    await _record(graph, entry, _read("svc/new_module.py"))

    await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=1))
    assert (await _state(graph, entry))["waits"] is True

    await _file(graph, "svc/new_module.py", "fp-n")
    await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=2))
    assert (await _state(graph, entry))["state"] == STATE_LANDED


async def test_an_unmeasured_copy_is_measured_from_its_first_fingerprint_not_taken_for_a_move(
    graph: Neo4jRepository,
) -> None:
    """A line analysed before `file_fingerprint` existed holds the file unmeasured: its first
    fingerprint is the baseline, and only a later move lands the work."""
    doc = await _file(graph, "scripts/install.sh", None)
    entry = await _entry(graph, "install", documents=(doc,))
    await _record(graph, entry, _read("scripts/install.sh"))
    assert (await _state(graph, entry))["files"] == {f"{REPO}/scripts/install.sh": {"was": None, "work": None}}

    await _fingerprint(graph, "scripts/install.sh", "fp-first")
    await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=1))
    assert (await _state(graph, entry))["files"] == {f"{REPO}/scripts/install.sh": {"was": "fp-first", "work": None}}

    await _fingerprint(graph, "scripts/install.sh", "fp-next")
    await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=2))
    assert (await _state(graph, entry))["state"] == STATE_LANDED


async def test_work_off_the_line_for_seven_days_is_named_overdue_until_it_lands_and_checked_again(
    graph: Neo4jRepository,
) -> None:
    doc = await _file(graph, "scripts/install.sh", "fp-1")
    entry = await _entry(graph, "install", documents=(doc,))
    await _record(graph, entry, _read("scripts/install.sh"))

    early = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(days=6, hours=23))
    assert early.overdue == ()

    due = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(days=7, minutes=1))
    assert due.overdue == (OverdueWork(entry, "", "abc1234", (f"{REPO}/scripts/install.sh",)),)
    got = await _state(graph, entry)
    assert got["state"] == STATE_OVERDUE and got["waits"] is False, "the reviewer looks; its code is checked again"

    again = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(days=8))
    assert again.overdue == due.overdue, "named while it waits: the sweep's request key keeps it one request"

    await _fingerprint(graph, "scripts/install.sh", "fp-2")
    late = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(days=9))
    assert late.landed == 1 and (await _state(graph, entry))["state"] == STATE_LANDED, "late work still lands"
    assert late.overdue == ()


async def test_a_file_the_line_already_holds_as_the_writer_has_it_is_not_waited_for(graph: Neo4jRepository) -> None:
    """A line read from the working tree — a local project whose files are re-analysed as they are
    edited — may hold the work before it is committed: nothing waits for what is already there."""
    doc = await _file(graph, "scripts/install.sh", "fp-work")
    other = await _file(graph, "scripts/other.sh", "fp-o")
    entry = await _entry(graph, "install", documents=(doc, other))

    await _record(graph, entry, _read(
        "scripts/install.sh", "scripts/other.sh", work={"scripts/install.sh": "fp-work", "scripts/other.sh": "fp-o2"},
    ))

    got = await _state(graph, entry)
    assert got["files"] == {f"{REPO}/scripts/other.sh": {"was": "fp-o", "work": "fp-o2"}}
    assert got["waits"], "the other file's line copy is not the writer's"


async def test_an_unmeasured_copy_that_turns_out_to_be_the_work_lands_at_once(graph: Neo4jRepository) -> None:
    """The line held the file unmeasured; its first fingerprint is the writer's working copy — the work
    is there, so it is not taken as a baseline to wait from."""
    doc = await _file(graph, "scripts/install.sh", None)
    entry = await _entry(graph, "install", documents=(doc,))
    await _record(graph, entry, _read("scripts/install.sh", work={"scripts/install.sh": "fp-work"}))
    assert (await _state(graph, entry))["waits"] is True

    await _fingerprint(graph, "scripts/install.sh", "fp-work")
    report = await landed_work(graph, project_id=PID, repo_roots=(REPO,), now=NOW + timedelta(hours=1))

    assert report.landed == 1 and (await _state(graph, entry))["state"] == STATE_LANDED


# --- what the entry was written against (KC-2.29) -----------------------------------------------


async def _against(repo: Neo4jRepository, fqn: str) -> dict[str, str | None]:
    rows = await repo.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.written_against AS a", fqn=fqn)
    return json.loads(rows[0]["a"] or "{}")


async def test_every_file_the_entry_is_about_is_kept_as_the_entry_saw_it(graph: Neo4jRepository) -> None:
    """KC-2.29: a known answer «this entry holds» needs the code the entry was written against —
    every file it is about, clean or dirty, not only the dirty ones `uncommitted_files` keeps. A clean
    file is what the line has; a dirty one is what the writer had."""
    await _file(graph, "svc/app.py", "fp-a")
    await _file(graph, "svc/util.py", "fp-u")
    await _file(graph, "svc/elsewhere.py", "fp-e")
    symbol = f"{PID}::python_function/svc.app.run"
    await graph.query(
        "CREATE (:Entity:Function {fqn: $f, project_id: $pid, name: 'run', file_path: $p})",
        f=symbol, pid=PID, p=f"{REPO}/svc/app.py",
    )
    entry = await _entry(graph, "run", documents=(symbol,), cites=("svc/util.py",))

    await _record(graph, entry, _read("svc/util.py", "svc/elsewhere.py", work={"svc/util.py": "fp-u-2"}))

    assert await _against(graph, entry) == {f"{REPO}/svc/app.py": "fp-a", f"{REPO}/svc/util.py": "fp-u-2"}, (
        "the documented file as the line has it, the cited dirty one as the writer had it; "
        "a dirty file the entry is not about is not its business"
    )


async def test_a_file_the_line_never_measured_is_kept_as_unknown(graph: Neo4jRepository) -> None:
    doc = await _file(graph, "scripts/install.sh", None)
    entry = await _entry(graph, "install", documents=(doc,))

    await _record(graph, entry, _read())

    assert await _against(graph, entry) == {f"{REPO}/scripts/install.sh": None}, (
        "an unmeasured copy is no fingerprint to compare with later — kept as unknown, never as a value"
    )


async def test_a_reading_that_is_not_read_keeps_nothing_it_was_written_against(graph: Neo4jRepository) -> None:
    doc = await _file(graph, "scripts/install.sh", "fp-1")
    entry = await _entry(graph, "install", documents=(doc,))
    await _record(graph, entry, _read())
    assert await _against(graph, entry) != {}

    await _record(graph, entry, TreeState(state=STATE_UNKNOWN, head="", root=ROOT, dirty=(), truncated=False,
                                          fingerprints={}))

    assert await _against(graph, entry) == {}, "an unread tree cannot say what the entry was written against"


#: What a stored entry holds in `uncommitted_state` and `uncommitted_files`, the absent value included.
_STORED_STATES = (None, STATE_READ, STATE_UNKNOWN, STATE_LANDED, STATE_OVERDUE)
_STORED_FILES = (None, "{}", json.dumps({f"{REPO}/svc/app.py": {"was": "fp-a", "work": None}}))


async def test_an_entry_waits_only_while_its_tree_was_read_and_kept_files(graph: Neo4jRepository) -> None:
    waits: dict[str, bool] = {}
    for i, (state, files) in enumerate(product(_STORED_STATES, _STORED_FILES)):
        fqn = await _entry(graph, f"case-{i}")
        await graph.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.uncommitted_state = $state, k.uncommitted_files = $files",
            fqn=fqn, state=state, files=files,
        )
        waits[fqn] = state == STATE_READ and files not in (None, "{}")
    waiting = {fqn for fqn, value in waits.items() if value}
    assert len(waiting) == 1, "one case of the table waits; every other one is a way to answer wrongly"

    async def kept(condition: str) -> set[str]:
        rows = await graph.query(
            f"MATCH (k:KnowledgeEntry {{project_id: $pid}}) WHERE {condition} RETURN k.fqn AS fqn", pid=PID,
        )
        return {row["fqn"] for row in rows}

    rows = await graph.query(
        f"MATCH (k:KnowledgeEntry {{project_id: $pid}}) RETURN k.fqn AS fqn, {awaits_its_work('k')} AS waits", pid=PID,
    )
    assert {row["fqn"]: row["waits"] for row in rows} == waits, "true or false for every entry, never no answer"
    assert await kept(awaits_its_work("k")) == waiting
    assert await kept(f"NOT {awaits_its_work('k')}") == set(waits) - waiting, (
        "the review's readers ask NOT of it: an entry it has no answer for would be checked by none of them"
    )
