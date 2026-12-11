"""The defect register's counts and rows come from one narrow read, and they are the listing's (ADR-234, DF-7.7).

`list_defects`, the project tile and the Defects page counted the register from the full listing
`GET …/knowledge?tags=defect` — every entry enriched and given its review position (`ed69bc8d`): 1.3–3.8 s and
866 KB on ai_council for a tile of five numbers. `GetDefectRegister` reads the listing's own selection with no
enrichment and counts in graph-service with one function (`defect_tags.register_counts`).

The world, written by the product's writer where it may and planted where the write invariant refuses (an entry
no write has touched since the register began): open blocker, open major, in-progress minor, fixed, wontfix,
duplicate; planted — no status, two statuses, open with no severity, in-progress with two severities; and three
that are not counted — an entry tagged `defects` (a tag that contains the name), a deleted defect, another
project's defect.

The known answer is written below by hand, and it must also be what the MCP tool's own copy of the groups
(`defects_tool.DefectTags`) counts over the listing's rows in the same world — two independent readings.

Each row also carries when the text its reader sees was last written (DF-8.3: the Defects page orders closed
defects by it): the head's `updated_at`, or the creation of the revision a branch reader is given.

WHAT TURNS THESE RED: the RPC missing (the old code); a status or severity counted by a different rule; a
deleted, foreign or `defects`-tagged entry counted; a row that is not the listing's; rows sent when not asked;
a row with no `updated_at`, or the head's where the reader is given a revision.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest, DefectRegisterRequest, ListKnowledgeRequest
from graph_service.domain import reachability_cache, visibility
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.branches import BranchSpec, sync_branches
from graph_service.domain.knowledge import defect_register
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.domain.knowledge.revisions import LineText, RevisionAnchor, write_revision
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from mcp_server.tools import defects_tool as dt
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "71717171-7777-4777-8777-777777777777"
OTHER = "17171717-7777-4777-8777-777777777777"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000077"

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


def _defect(status: str, severity: str, component: str = "ui") -> list[str]:
    return ["defect", f"defect-status-{status}", f"defect-severity-{severity}", f"defect-component-{component}"]


#: Written by the product's writer: whole.
_WRITTEN: list[tuple[str, list[str]]] = [
    ("open blocker", _defect("open", "blocker")),
    ("open major", _defect("open", "major", "graph-service")),
    ("in progress minor", _defect("in-progress", "minor")),
    ("fixed major", _defect("fixed", "major")),
    ("wontfix minor", _defect("wontfix", "minor")),
    ("duplicate major", _defect("duplicate", "major")),
    ("not a defect", ["defects", "note"]),
]
#: Planted after the write: what the invariant refuses today and an untouched old entry may still carry.
_PLANTED: list[tuple[str, list[str]]] = [
    ("no status", ["defect", "defect-severity-major", "defect-component-ui"]),
    ("two statuses", ["defect", "defect-status-open", "defect-status-fixed", "defect-severity-minor",
                      "defect-component-ui"]),
    ("open no severity", ["defect", "defect-status-open", "defect-component-ui"]),
    ("in progress two severities", ["defect", "defect-status-in-progress", "defect-severity-minor",
                                    "defect-severity-major", "defect-component-ui"]),
]

#: When the fixed defect was last written — planted, so the row has a known answer to give.
FIXED_AT = "2026-12-01T10:00:00Z"

KNOWN = {
    "total": 10,
    "by_status": {"open": 3, "in-progress": 2, "fixed": 1, "wontfix": 1, "duplicate": 1, "none": 1, "several": 1},
    "open_by_severity": {"blocker": 1, "major": 1, "minor": 1, "none": 1, "several": 1},
}


class _Audit:
    async def emit(self, **row: Any) -> None:  # noqa: ANN401 — the emitter's keyword surface
        """Nothing to keep: this file judges the register, not the write's row."""


async def _write(impl: GraphServiceImpl, project: str, title: str, tags: list[str]) -> str:
    reply = await impl.create_knowledge(CreateKnowledgeRequest(
        project_id=project, type="note", title=title, content=f"## Symptom\n\n{title}\n",
        tags=json.dumps(tags), author_ids=json.dumps([AUTHOR]),
    ))
    return str(json.loads(reply.json_payload)["fqn"])


@pytest_asyncio.fixture
async def servicer(neo4j_container: Neo4jContainer) -> AsyncGenerator[GraphServiceImpl, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        reachability_cache.clear()
        try:
            impl = GraphServiceImpl(repository=repo, audit=_Audit())  # type: ignore[arg-type]
            for title, tags in _WRITTEN:
                await _write(impl, PID, title, tags)
            for title, tags in _PLANTED:
                fqn = await _write(impl, PID, title, ["planted"])
                await repo.query(
                    "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.tags = $tags",
                    fqn=fqn, tags=json.dumps(tags, ensure_ascii=False),
                )
            deleted = await _write(impl, PID, "deleted open", _defect("open", "major"))
            await repo.query(
                "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.deleted_at = '2026-12-07T00:00:00Z'", fqn=deleted,
            )
            await _write(impl, OTHER, "another project's open", _defect("open", "blocker"))
            await repo.query(
                "MATCH (k:KnowledgeEntry {project_id: $pid, title: 'fixed major'}) SET k.updated_at = datetime($at)",
                pid=PID, at=FIXED_AT,
            )
            yield impl
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


async def _register(servicer: GraphServiceImpl, *, rows: bool) -> dict[str, Any]:
    reply = await servicer.get_defect_register(DefectRegisterRequest(project_id=PID, rows=rows))
    return json.loads(reply.json_payload)


async def _listing_rows(servicer: GraphServiceImpl) -> list[dict[str, Any]]:
    reply = await servicer.list_knowledge(ListKnowledgeRequest(project_id=PID, tags=["defect"]))
    return [e for e in json.loads(reply.json_payload)["entries"] if "defect" in (e.get("tags") or [])]


def _counted_by_the_tool(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """The MCP tool's own copy of the groups over the listing's rows — the second, independent reading."""
    tagged = [dt.DefectTags.of(r.get("tags") or []) for r in rows]
    by_status = Counter(t.status_label for t in tagged)
    by_severity = Counter(t.severity for t in tagged if t.status in dt.ACTIVE)
    return {
        "total": len(tagged),
        "by_status": {s: by_status.get(s, 0) for s in (*dt.STATUSES, "none", "several")},
        "open_by_severity": {s: by_severity.get(s, 0) for s in (*dt.SEVERITIES, "none", "several")},
    }


async def test_the_counts_are_the_known_answer(servicer: GraphServiceImpl) -> None:
    register = await _register(servicer, rows=False)
    assert register["counts"] == KNOWN


async def test_the_counts_are_what_the_tool_counts_over_the_listing(servicer: GraphServiceImpl) -> None:
    register = await _register(servicer, rows=False)
    assert register["counts"] == _counted_by_the_tool(await _listing_rows(servicer))


async def test_the_rows_are_the_listing_s(servicer: GraphServiceImpl) -> None:
    register = await _register(servicer, rows=True)
    listing = await _listing_rows(servicer)

    def keyed(rows: list[dict[str, Any]]) -> set[tuple[str, str, tuple[str, ...], str, str]]:
        return {(r["fqn"], r["title"], tuple(r["tags"]), str(r["created_at"]), str(r["updated_at"])) for r in rows}

    assert keyed(register["rows"]) == keyed(listing)
    assert register["counts"] == KNOWN, "the rows do not change the counts"
    stamps = [r["created_at"] for r in register["rows"]]
    assert stamps == sorted(stamps, reverse=True), "newest first, as list_defects prints them"


async def test_each_row_says_when_its_text_was_last_written(servicer: GraphServiceImpl) -> None:
    rows = {r["title"]: r for r in (await _register(servicer, rows=True))["rows"]}
    assert _instant(rows["fixed major"]["updated_at"]) == _instant(FIXED_AT)
    assert all(r["updated_at"] for r in rows.values()), "every row carries the time of its text"


def _instant(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


async def test_no_rows_unless_asked(servicer: GraphServiceImpl) -> None:
    register = await _register(servicer, rows=False)
    assert "rows" not in register


# --- the reader's line -----------------------------------------------------------------------------------------

REPO = "71717171-aaaa-4bbb-8ccc-dddddddddddd"


@pytest_asyncio.fixture
async def branches(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """`stable` (default) and `fix/other` cut from it: an open major and a fixed defect on `stable`, an open blocker
    only on `fix/other`."""
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        reachability_cache.clear()
        try:
            await sync_branches(
                repo, project_id=PID, repo_id=REPO, merges=[],
                branches=[
                    BranchSpec(name="stable", tip_sha="tip-stable", is_default=True, is_base=True),
                    BranchSpec(name="fix/other", tip_sha="tip-fix/other", parent="stable"),
                ],
            )
            reachability_cache.clear()
            for title, tags, branch in [
                ("open major on stable", _defect("open", "major"), "stable"),
                ("fixed on stable", _defect("fixed", "minor"), "stable"),
                ("open blocker on the branch", _defect("open", "blocker"), "fix/other"),
            ]:
                await knowledge_entries.create_knowledge(
                    repo, PID, "note", title, f"## Symptom\n\n{title}\n", tags=tags,
                    anchors=[BranchAnchor(repo_id=REPO, branch=branch, commit_sha=f"tip-{branch}")],
                )
            reachability_cache.clear()
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


LINES = {
    "stable": visibility.ReaderLine(branch="stable", repo_id=REPO),
    "fix/other": visibility.ReaderLine(branch="fix/other", repo_id=REPO),
    "every branch": visibility.ReaderLine(branch="*"),
}


@pytest.mark.parametrize("name", list(LINES))
async def test_each_line_counts_what_its_listing_lists(branches: Neo4jRepository, name: str) -> None:
    ask = defect_register.register_ask(PID, "", LINES[name], branch_scoped=True)
    register = await defect_register.read_defect_register(branches, ask, rows=True)
    listed = await knowledge_listing.list_knowledge(branches, **ask.arguments())
    rows = [e for e in listed["entries"] if "defect" in (e.get("tags") or [])]
    assert sorted(r["fqn"] for r in register["rows"]) == sorted(r["fqn"] for r in rows), name
    assert register["counts"] == _counted_by_the_tool(rows), name


async def test_a_defect_on_another_branch_is_not_counted_on_stable(branches: Neo4jRepository) -> None:
    """The known answer the listing must give as well: the branch's blocker is not open on `stable`."""
    ask = defect_register.register_ask(PID, "", LINES["stable"], branch_scoped=True)
    counts = (await defect_register.read_defect_register(branches, ask, rows=False))["counts"]
    assert counts["total"] == 2
    assert counts["open_by_severity"]["blocker"] == 0
    wide = defect_register.register_ask(PID, "", LINES["every branch"], branch_scoped=True)
    assert (await defect_register.read_defect_register(branches, wide, rows=False))["counts"]["total"] == 3


async def _revision_on_the_branch(repo: Neo4jRepository) -> tuple[str, str]:
    """The open major on `stable`, fixed on `fix/other` as a revision of that line — as an edit from `fix/other`
    records it. Returns the entry and the revision's creation."""
    found = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid}) WHERE k.title IN ['open major on stable', "
        "'open blocker on the branch'] MATCH (k)-[a:ANCHORED_IN]->(b:Branch) "
        "RETURN k.title AS title, k.fqn AS fqn, k.content_hash AS hash, b.fqn AS branch, properties(a) AS anchor",
        pid=PID,
    )
    by_title = {row["title"]: row for row in found}
    entry, there = by_title["open major on stable"], by_title["open blocker on the branch"]
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.updated_at = datetime('2026-11-01T00:00:00Z')", fqn=entry["fqn"],
    )
    written = await write_revision(
        repo, project_id=PID, entry_fqn=str(entry["fqn"]),
        source=LineText(
            anchors=(RevisionAnchor(branch_fqn=str(there["branch"]), properties=dict(there["anchor"])),),
            based_on=(str(entry["hash"]),), title="open major on stable", content="fixed here",
            fmt="markdown", tags=tuple(_defect("fixed", "major")), content_hash="h-fixed-on-the-branch",
        ),
    )
    assert written is not None
    created = await repo.query("MATCH (r:KnowledgeRevision {fqn: $fqn}) RETURN r.created_at AS at", fqn=written.fqn)
    return str(entry["fqn"]), str(created[0]["at"])


async def test_a_branch_reader_s_row_is_dated_by_the_revision_it_is_given(branches: Neo4jRepository) -> None:
    """Known answers on both lines: `fix/other` sees the revision — fixed, dated by its creation; `stable` sees the
    head — open, dated by the head's last write."""
    fqn, revised_at = await _revision_on_the_branch(branches)
    reachability_cache.clear()

    async def row_on(line: str) -> dict[str, Any]:
        ask = defect_register.register_ask(PID, "", LINES[line], branch_scoped=True)
        rows = (await defect_register.read_defect_register(branches, ask, rows=True))["rows"]
        return next(r for r in rows if r["fqn"] == fqn)

    on_branch = await row_on("fix/other")
    assert "defect-status-fixed" in on_branch["tags"], on_branch
    assert _instant(on_branch["updated_at"]) == _instant(revised_at)
    on_stable = await row_on("stable")
    assert "defect-status-open" in on_stable["tags"], on_stable
    assert _instant(on_stable["updated_at"]) == _instant("2026-11-01T00:00:00Z")
