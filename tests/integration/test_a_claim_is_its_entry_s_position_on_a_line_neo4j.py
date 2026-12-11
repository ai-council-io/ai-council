"""Knowledge claims against a real Neo4j (ADR-195, KC-2.2): a position per entry and line, read
for the line a reader stands on.

What only a real graph settles: that the branch traversal, the incarnation clause, the relation
edges and the compare-and-set inside one transaction do what the module assumes — a fake would
return what the author believes the graph returns.

WHAT TURNS THESE RED:
- reading positions without the line filter, or without distances — a feature branch's position
  or replacement then shows on main ("the status of one branch seen on another");
- dropping the SUPERSEDES half of the read — a replaced entry is delivered as current;
- writing without the compare-and-set — an entry edited after the review gets the old verdict;
- answering a symbol from the base when the branch changed its file — a function the branch
  deleted still reads as present;
- hashing what a verdict read (KR-10) into the state, or leaving the undone verdict's reading on the
  position an undo restores.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain.branches import (
    record_merge,
    set_branch_parent,
    upsert_branch,
)
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claims import (
    REFUSED_CLAIM_CHANGED,
    REFUSED_ENTRY_CHANGED,
    REFUSED_ENTRY_NOT_REVIEWABLE,
    REFUSED_LINE_UNKNOWN,
    REFUSED_TARGET_NOT_POSITION,
    UNDO_REFUSED_CHANGED,
    UNDO_REFUSED_REFERENCED,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    DeltaOutcome,
    Dispute,
    Ground,
    Provenance,
    ReaderClaim,
    Supersession,
    apply_claim_delta,
    claims_for_reader,
    code_check_on_line,
    fingerprints_on_line,
    label_for,
    resolve_names_on_line,
    undo_claim_delta,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "44444444-4444-4444-4444-444444444444"
REPO = "55555555-5555-5555-5555-555555555555"
FEAT_OVERLAY = overlay_project_id(PID, branch_overlay_key(REPO, "feat"))

pytestmark = [pytest.mark.integration, pytest.mark.asyncio, pytest.mark.requirement("R-KR-21", "R-KR-25", "R-KR-33")]


@pytest_asyncio.fixture
async def graph(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    """Real repository, a clean keyspace at both ends, and the lines ``main`` ← ``feat``."""
    driver = AsyncGraphDatabase.driver(
        neo4j_container.get_connection_url(), auth=("neo4j", "password"),
    )
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            await upsert_branch(
                repo, project_id=PID, repo_id=REPO, name="main", is_default=True, is_base=True,
            )
            await upsert_branch(repo, project_id=PID, repo_id=REPO, name="feat")
            await set_branch_parent(repo, project_id=PID, repo_id=REPO, child="feat", parent="main")
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


async def _entry(repo: Neo4jRepository, name: str, *, content_hash: str = "h1", **props: str) -> str:
    fqn = f"{PID}::knowledge/note/{name}"
    await repo.upsert_node(
        "KnowledgeEntry", fqn, {"project_id": PID, "title": name, "content_hash": content_hash, **props},
    )
    return fqn


def _content(text: str) -> ClaimContent:
    """A position told apart by the commit it was checked on — a position restates nothing
    (KC-2.19), so the commit is what says which version of it a reader got."""
    return ClaimContent(kind="code_description", check=CodeCheck(commit=text))


def _add(
    entry: str, text: str, *,
    supersedes: tuple[Supersession, ...] = (), disputes: tuple[Dispute, ...] = (),
) -> ClaimOp:
    return ClaimOp(
        op="add", entry_fqn=entry, entry_hash_read="h1", content=_content(text),
        provenance=Provenance(review_run="run-1", model="model-x"),
        supersedes=supersedes, disputes=disputes,
    )


async def _apply(repo: Neo4jRepository, branch: str, *ops: ClaimOp) -> DeltaOutcome:
    return await apply_claim_delta(repo, line=ReviewLine(PID, REPO, branch), ops=list(ops))


async def _read(repo: Neo4jRepository, branch: str, *entries: str) -> dict[str, ReaderClaim]:
    return await claims_for_reader(
        repo, project_id=PID, repo_id=REPO, branch=branch, entry_fqns=list(entries),
    )


async def _text(repo: Neo4jRepository, branch: str, entry: str) -> str:
    """Which position the reader on ``branch`` got — the commit `_content` told it apart by."""
    claim = (await _read(repo, branch, entry))[entry].claim
    return claim.check.commit if claim else ""


async def _hash(repo: Neo4jRepository, branch: str, entry: str) -> str:
    claim = (await _read(repo, branch, entry))[entry].claim
    assert claim is not None
    return claim.state_hash


async def _count(repo: Neo4jRepository, label: str) -> int:
    rows = await repo.query(f"MATCH (n:{label} {{project_id: $pid}}) RETURN count(n) AS n", pid=PID)
    return int(rows[0]["n"])


class TestAPositionBelongsToItsLine:
    async def test_a_child_line_reads_its_parent_s_position_until_it_holds_its_own(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        assert not (await _apply(graph, "main", _add(entry, "on main"))).refused

        seen = (await _read(graph, "feat", entry))[entry]
        assert (seen.standing, seen.hops, await _text(graph, "feat", entry)) == ("current", 1, "on main")

        assert not (await _apply(graph, "feat", _add(entry, "on feat"))).refused
        assert (await _read(graph, "feat", entry))[entry].hops == 0
        assert await _text(graph, "feat", entry) == "on feat"
        assert await _text(graph, "main", entry) == "on main", (
            "the feature branch's position is visible on main — one branch's status on another"
        )

    async def test_the_nearer_line_wins_over_a_newer_verdict_farther_away(
        self, graph: Neo4jRepository,
    ) -> None:
        """Distance before time: main re-reviewed AFTER feat holds its own position must not take
        feat's place — feat's code is what feat's position was checked on."""
        entry = await _entry(graph, "a")
        await _apply(graph, "main", _add(entry, "on main"))
        main_hash = await _hash(graph, "main", entry)
        await _apply(graph, "feat", _add(entry, "on feat"))
        await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=entry, entry_hash_read="h1", claim_hash_read=main_hash,
            content=_content("main, re-reviewed later"),
        ))

        assert await _text(graph, "feat", entry) == "on feat"

    async def test_a_merged_line_sits_at_the_reader_s_distance_and_the_latest_verdict_wins(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        await _apply(graph, "main", _add(entry, "on main"))
        main_hash = await _hash(graph, "main", entry)
        await _apply(graph, "feat", _add(entry, "on feat"))
        await record_merge(graph, project_id=PID, repo_id=REPO, source="feat", target="main")

        merged = (await _read(graph, "main", entry))[entry]
        assert (merged.hops, await _text(graph, "main", entry)) == (0, "on feat")

        outcome = await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=entry, entry_hash_read="h1", claim_hash_read=main_hash,
            content=_content("main reviewed after the merge"),
        ))
        assert not outcome.refused, outcome.refused
        assert await _text(graph, "main", entry) == "main reviewed after the merge"

    async def test_a_reused_branch_name_does_not_inherit_the_dead_line_s_positions(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        await _apply(graph, "feat", _add(entry, "on the first feat"))
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="feat", status="deleted")
        await upsert_branch(graph, project_id=PID, repo_id=REPO, name="feat")
        await set_branch_parent(graph, project_id=PID, repo_id=REPO, child="feat", parent="main")

        assert (await _read(graph, "feat", entry))[entry].standing == "unchecked"
        outcome = await _apply(graph, "feat", _add(entry, "on the second feat"))
        assert not outcome.refused, "the new incarnation holds no position, so an add is right"

    async def test_a_reader_naming_no_branch_reads_the_default(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _apply(graph, "main", _add(entry, "on main"))
        await _apply(graph, "feat", _add(entry, "on feat"))

        assert await _text(graph, "", entry) == "on main"

    async def test_every_line_at_once_is_refused(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        with pytest.raises(ValueError, match="names every line"):
            await _read(graph, "*", entry)


class TestReplacementAndDispute:
    async def test_a_replacement_decided_on_a_branch_hides_the_old_entry_there_only(
        self, graph: Neo4jRepository,
    ) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        old_claim = (await _apply(graph, "main", _add(old, "the old way"))).applied[0].claim_fqn
        outcome = await _apply(graph, "feat", _add(
            new, "the new way", supersedes=(Supersession(old_claim, "c2"),),
        ))
        assert not outcome.refused, outcome.refused

        on_feat = await _read(graph, "feat", old, new)
        assert on_feat[old].standing == "superseded", "a replaced entry is delivered as current"
        assert [r.claim.entry_fqn for r in on_feat[old].superseded_by] == [new]
        assert [(r.claim.fqn, r.since_commit) for r in on_feat[new].replaces] == [(old_claim, "c2")]

        on_main = await _read(graph, "main", old, new)
        assert on_main[old].standing == "current", (
            "a replacement decided on the feature branch hides the entry on main"
        )
        assert on_main[new].standing == "unchecked"

    async def test_a_replacing_claim_found_false_stops_replacing(self, graph: Neo4jRepository) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        old_claim = (await _apply(graph, "main", _add(old, "the old way"))).applied[0].claim_fqn
        await _apply(graph, "feat", _add(new, "the new way", supersedes=(Supersession(old_claim, "c2"),)))

        retire = ClaimOp(
            op="retire", entry_fqn=new, entry_hash_read="h1",
            claim_hash_read=await _hash(graph, "feat", new), reason="the new way was never built",
        )
        assert not (await _apply(graph, "feat", retire)).refused

        seen = await _read(graph, "feat", old, new)
        assert (seen[old].standing, seen[new].standing) == ("current", "archived")
        assert label_for(seen[new], {}).archive_reason == "the new way was never built"

    async def test_a_dispute_is_read_from_both_sides_with_its_words(self, graph: Neo4jRepository) -> None:
        one, two = await _entry(graph, "one"), await _entry(graph, "two")
        one_claim = (await _apply(graph, "main", _add(one, "the cache lives a day"))).applied[0].claim_fqn
        await _apply(graph, "main", _add(
            two, "the cache lives an hour", disputes=(Dispute(one_claim, "a day against an hour"),),
        ))

        seen = await _read(graph, "main", one, two)
        assert [(r.claim.entry_fqn, r.wording) for r in seen[one].disputes] == [
            (two, "a day against an hour"),
        ]
        assert [r.claim.entry_fqn for r in seen[two].disputes] == [one]
        assert seen[one].standing == seen[two].standing == "current"

    async def test_a_relation_stands_only_between_the_positions_the_reader_sees(
        self, graph: Neo4jRepository,
    ) -> None:
        """A position carries its relations. ``new`` replaced ``old`` on main; re-checked on feat
        WITHOUT restating it, ``new``'s position there replaces nothing — so on feat ``old`` is
        current, and the main position's replacement does not reach past the nearer one."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        old_claim = (await _apply(graph, "main", _add(old, "the old way"))).applied[0].claim_fqn
        await _apply(graph, "main", _add(new, "the new way", supersedes=(Supersession(old_claim, "c2"),)))
        await _apply(graph, "feat", _add(new, "the new way, re-checked on feat"))

        assert (await _read(graph, "main", old))[old].standing == "superseded"
        on_feat = await _read(graph, "feat", old, new)
        assert on_feat[old].standing == "current", (
            "a relation from a position the reader does not see still hides the entry"
        )
        assert on_feat[new].replaces == ()

    async def test_a_relation_reaches_only_the_position_the_line_reads(
        self, graph: Neo4jRepository,
    ) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        old_on_main = (await _apply(graph, "main", _add(old, "old, on main"))).applied[0].claim_fqn
        await _apply(graph, "feat", _add(old, "old, re-checked on feat"))

        outcome = await _apply(graph, "feat", _add(
            new, "replaces the main position", supersedes=(Supersession(old_on_main, "c3"),),
        ))
        assert [r.reason for r in outcome.refused] == [REFUSED_TARGET_NOT_POSITION]
        assert "not its entry's position on this line" in outcome.refused[0].detail

    async def test_a_position_on_a_branch_the_delta_does_not_reach_is_not_a_target(
        self, graph: Neo4jRepository,
    ) -> None:
        """The unmerged feature branch is not main's to relate to — and the refusal says so,
        rather than reaching the same answer for another reason."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        on_feat = (await _apply(graph, "feat", _add(old, "old, only on feat"))).applied[0].claim_fqn

        outcome = await _apply(graph, "main", _add(
            new, "replaces a feature position", supersedes=(Supersession(on_feat, "c4"),),
        ))
        assert [r.reason for r in outcome.refused] == [REFUSED_TARGET_NOT_POSITION]
        assert "not a position on a line this one reaches" in outcome.refused[0].detail

    async def test_an_entry_s_newer_position_on_an_unreached_branch_does_not_move_its_position_here(
        self, graph: Neo4jRepository,
    ) -> None:
        """``old`` holds a position on main and a NEWER one on feat. On main its position is still
        main's: a relation decided on main reaches it."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        on_main = (await _apply(graph, "main", _add(old, "old, on main"))).applied[0].claim_fqn
        await _apply(graph, "feat", _add(old, "old, re-checked later on feat"))

        outcome = await _apply(graph, "main", _add(
            new, "replaces the main position", supersedes=(Supersession(on_main, "c5"),),
        ))
        assert not outcome.refused, outcome.refused
        assert (await _read(graph, "main", old))[old].standing == "superseded"
        assert (await _read(graph, "feat", old))[old].standing == "current"

    async def test_a_verdict_superseded_by_another_entry_is_written_from_the_replacing_position(
        self, graph: Neo4jRepository,
    ) -> None:
        """«E is superseded by X»: the edge leaves X's position and enters E's, so E reads as
        history of X and X reads as replacing E (R-KR-25) — the same standing «X supersedes E»
        gives, decided on E's review."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        new_claim = (await _apply(graph, "main", _add(new, "the new way"))).applied[0].claim_fqn
        outcome = await _apply(graph, "main", ClaimOp(
            op="add", entry_fqn=old, entry_hash_read="h1", content=_content("the old way"),
            superseded_by=(Supersession(new_claim, "c3"),),
        ))
        assert not outcome.refused, outcome.refused

        read = await _read(graph, "main", old, new)
        assert read[old].standing == "superseded"
        assert [(r.claim.fqn, r.since_commit) for r in read[old].superseded_by] == [(new_claim, "c3")]
        assert [r.claim.entry_fqn for r in read[new].replaces] == [old]

    async def test_undoing_a_superseded_by_takes_the_edge_into_the_position_with_it(
        self, graph: Neo4jRepository,
    ) -> None:
        """The edge the delta made enters the position it added: undoing that add is not blocked
        by it, and nothing of the relation is left behind."""
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        new_claim = (await _apply(graph, "main", _add(new, "the new way"))).applied[0].claim_fqn
        added = (await _apply(graph, "main", ClaimOp(
            op="add", entry_fqn=old, entry_hash_read="h1", content=_content("the old way"),
            superseded_by=(Supersession(new_claim, "c3"),),
        ))).applied[0]

        undo = await undo_claim_delta(graph, project_id=PID, delta_fqn=added.delta_fqn, actor="u-1")
        assert not undo.refused, undo.refused
        read = await _read(graph, "main", old, new)
        assert read[old].standing == "unchecked"
        assert read[new].replaces == ()
        rows = await graph.query(
            "MATCH (d:ClaimDelta {fqn: $f}) RETURN d.applied_by AS by, d.op AS op", f=undo.undone_by,
        )
        assert rows == [{"by": "u-1", "op": "undo"}], "the journal says who undid it"

    async def test_an_entry_cannot_be_superseded_by_what_it_replaces(
        self, graph: Neo4jRepository,
    ) -> None:
        a, b = await _entry(graph, "a"), await _entry(graph, "b")
        a_claim = (await _apply(graph, "main", _add(a, "a"))).applied[0].claim_fqn
        b_claim = (
            await _apply(graph, "main", _add(b, "b", supersedes=(Supersession(a_claim, "c"),)))
        ).applied[0].claim_fqn
        del b_claim

        outcome = await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=b, entry_hash_read="h1",
            claim_hash_read=await _hash(graph, "main", b),
            content=_content("b again"), superseded_by=(Supersession(a_claim, "c"),),
        ))
        assert [r.reason for r in outcome.refused] == [REFUSED_TARGET_NOT_POSITION]
        assert "would hide each other" in outcome.refused[0].detail

    async def test_two_entries_cannot_replace_each_other(self, graph: Neo4jRepository) -> None:
        a, b = await _entry(graph, "a"), await _entry(graph, "b")
        a_claim = (await _apply(graph, "main", _add(a, "a"))).applied[0].claim_fqn
        b_claim = (
            await _apply(graph, "main", _add(b, "b", supersedes=(Supersession(a_claim, "c"),)))
        ).applied[0].claim_fqn

        outcome = await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=a, entry_hash_read="h1",
            claim_hash_read=await _hash(graph, "main", a),
            content=_content("a again"), supersedes=(Supersession(b_claim, "c"),),
        ))
        assert [r.reason for r in outcome.refused] == [REFUSED_TARGET_NOT_POSITION]


class TestCompareAndSet:
    async def test_an_entry_edited_since_it_was_read_gets_no_verdict(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a", content_hash="h2")
        outcome = await _apply(graph, "main", _add(entry, "judged on h1"))

        assert [r.reason for r in outcome.refused] == [REFUSED_ENTRY_CHANGED]
        assert (await _count(graph, "KnowledgeClaim"), await _count(graph, "ClaimDelta")) == (0, 0)

    async def test_a_position_changed_since_it_was_read_is_not_overwritten(
        self, graph: Neo4jRepository,
    ) -> None:
        entry = await _entry(graph, "a")
        await _apply(graph, "main", _add(entry, "first"))
        outcome = await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=entry, entry_hash_read="h1", claim_hash_read="stale",
            content=_content("second"),
        ))

        assert [r.reason for r in outcome.refused] == [REFUSED_CLAIM_CHANGED]
        assert await _text(graph, "main", entry) == "first"

    async def test_an_add_onto_a_held_position_is_a_changed_position(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _apply(graph, "main", _add(entry, "first"))
        outcome = await _apply(graph, "main", _add(entry, "first again"))
        assert [r.reason for r in outcome.refused] == [REFUSED_CLAIM_CHANGED]

    @pytest.mark.parametrize(
        "stamp",
        [{"is_draft": "true"}, {"deleted_at": "2026-10-01"}, {"archived_at": "2026-10-01"},
         {"provisional_until": "2026-10-02"}],
        ids=["draft", "deleted", "archived", "provisional"],
    )
    async def test_an_entry_delivery_shows_nobody_gets_no_claim(
        self, graph: Neo4jRepository, stamp: dict[str, str],
    ) -> None:
        entry = await _entry(graph, "a", **stamp)
        outcome = await _apply(graph, "main", _add(entry, "not reviewable"))
        assert [r.reason for r in outcome.refused] == [REFUSED_ENTRY_NOT_REVIEWABLE]

    async def test_an_unknown_line_refuses_every_operation(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        outcome = await _apply(graph, "never-pushed", _add(entry, "x"))
        assert [r.reason for r in outcome.refused] == [REFUSED_LINE_UNKNOWN]

    async def test_each_operation_is_judged_on_its_own(self, graph: Neo4jRepository) -> None:
        fresh, edited = await _entry(graph, "fresh"), await _entry(graph, "edited", content_hash="h2")
        outcome = await _apply(graph, "main", _add(fresh, "fresh"), _add(edited, "edited"))

        assert [a.entry_fqn for a in outcome.applied] == [fresh]
        assert [r.entry_fqn for r in outcome.refused] == [edited]
        assert outcome.mismatched == []
        assert await _count(graph, "ClaimDelta") == 1

    async def test_the_journal_holds_before_after_and_the_hash_read(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        delta = (await _apply(graph, "main", ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1", content=_content("first"),
            verdict={"position": "holds"}, evidence=({"quote": "def f", "source": "m.py"},),
        ))).applied[0].delta_fqn

        rows = await graph.query("MATCH (d:ClaimDelta {fqn: $f}) RETURN properties(d) AS d", f=delta)
        stored = rows[0]["d"]
        assert (stored["op"], stored["before"], stored["entry_hash_read"]) == ("add", "", "h1")
        claim = (await _read(graph, "main", entry))[entry].claim
        assert claim is not None and claim.entry_hash == "h1", "the position records the body it read"
        after = json.loads(stored["after"])
        assert after["verified_commit"] == "first" and "text" not in after, "a position restates nothing"
        assert after["outdated"] == "false"
        assert '"quote": "def f"' in stored["evidence"]


def _read_by(commit: str, symbol: str, quote: str) -> ClaimContent:
    """A position checked on ``commit`` by a verdict that read ``symbol`` and quoted ``quote`` (KR-10)."""
    return ClaimContent(
        kind="code_description", check=CodeCheck(commit=commit, fingerprints={symbol: "fp"}),
        checked_symbols=(symbol,), grounds=(Ground("code", "m.py", quote),),
    )


class TestWhatAVerdictRead:
    """KR-10 on a real graph: what the verdict that set a position's check read lands on the node,
    leaves the state hash as it was, and goes back with the check when the delta is undone."""

    async def test_an_applied_verdict_leaves_what_it_read_on_the_position(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        content = _read_by("c1", "python_function/m.f", "def f")
        applied = (await _apply(graph, "main", ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1", content=content,
        ))).applied[0]

        rows = await graph.query(
            "MATCH (c:KnowledgeClaim {fqn: $f}) RETURN properties(c) AS c", f=applied.claim_fqn,
        )
        node = rows[0]["c"]
        assert json.loads(node["checked_symbols"]) == ["python_function/m.f"]
        assert json.loads(node["grounds_json"]) == [{"source": "code", "ref": "m.py", "quote": "def f"}]
        assert node["grounds_cut"] == "false"
        claim = (await _read(graph, "main", entry))[entry].claim
        assert claim is not None
        assert (claim.checked_symbols, claim.grounds) == (("python_function/m.f",), (Ground("code", "m.py", "def f"),))
        without = await _apply(graph, "feat", ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(kind="code_description", check=CodeCheck(commit="c1", fingerprints={
                "python_function/m.f": "fp",
            })),
        ))
        other = (await _read(graph, "feat", entry))[entry].claim
        assert not without.refused and other is not None
        assert other.state_hash == claim.state_hash, (
            "the same verdict without what it read hashes alike: reading is not state"
        )

    async def test_undo_takes_back_what_the_undone_verdict_read(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        await _apply(graph, "main", ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1", content=_read_by("c1", "python_function/m.f", "def f"),
        ))
        changed = (await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=entry, entry_hash_read="h1", claim_hash_read=await _hash(graph, "main", entry),
            content=_read_by("c2", "python_function/m.g", "def g"),
        ))).applied[0]

        assert not (await undo_claim_delta(graph, project_id=PID, delta_fqn=changed.delta_fqn)).refused

        claim = (await _read(graph, "main", entry))[entry].claim
        assert claim is not None and claim.check.commit == "c1"
        assert (claim.checked_symbols, claim.grounds) == (("python_function/m.f",), (Ground("code", "m.py", "def f"),))

    async def test_undo_of_a_delta_journalled_before_kr10_leaves_no_reading_of_the_verdict_it_undid(
        self, graph: Neo4jRepository,
    ) -> None:
        """A journal row written before KR-10 has no reading in its ``before``: the position it goes
        back to read nothing, so nothing of the undone verdict's reading may stay beside it."""
        entry = await _entry(graph, "a")
        await _apply(graph, "main", ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(kind="code_description", check=CodeCheck(commit="c1")),
        ))
        changed = (await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=entry, entry_hash_read="h1", claim_hash_read=await _hash(graph, "main", entry),
            content=_read_by("c2", "python_function/m.g", "def g"),
        ))).applied[0]
        rows = await graph.query("MATCH (d:ClaimDelta {fqn: $f}) RETURN d.before AS before", f=changed.delta_fqn)
        old_before = {
            k: v for k, v in json.loads(rows[0]["before"]).items()
            if k not in ("checked_symbols", "grounds_json", "grounds_cut")
        }
        await graph.query(
            "MATCH (d:ClaimDelta {fqn: $f}) SET d.before = $before", f=changed.delta_fqn, before=json.dumps(old_before),
        )

        assert not (await undo_claim_delta(graph, project_id=PID, delta_fqn=changed.delta_fqn)).refused

        claim = (await _read(graph, "main", entry))[entry].claim
        assert claim is not None and claim.check.commit == "c1"
        assert (claim.checked_symbols, claim.grounds, claim.grounds_cut) == ((), (), False)


class TestUndo:
    async def test_undo_walks_back_one_delta_at_a_time(self, graph: Neo4jRepository) -> None:
        entry = await _entry(graph, "a")
        added = (await _apply(graph, "main", _add(entry, "first"))).applied[0]
        first_hash = await _hash(graph, "main", entry)
        changed = (await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=entry, entry_hash_read="h1", claim_hash_read=first_hash,
            content=_content("second"),
        ))).applied[0]

        early = await undo_claim_delta(graph, project_id=PID, delta_fqn=added.delta_fqn)
        assert early.refused == UNDO_REFUSED_CHANGED, "an add undone under a later change"

        assert not (await undo_claim_delta(graph, project_id=PID, delta_fqn=changed.delta_fqn)).refused
        assert (await _text(graph, "main", entry), await _hash(graph, "main", entry)) == ("first", first_hash)

        assert not (await undo_claim_delta(graph, project_id=PID, delta_fqn=added.delta_fqn)).refused
        assert (await _read(graph, "main", entry))[entry].standing == "unchecked"
        rows = await graph.query(
            "MATCH (d:ClaimDelta) RETURN d.op AS op, d.undone_at <> '' AS undone ORDER BY d.applied_at",
        )
        assert [(r["op"], r["undone"]) for r in rows] == [
            ("add", True), ("change", True), ("undo", False), ("undo", False),
        ]

    async def test_undoing_a_change_removes_the_relations_it_made_and_only_them(
        self, graph: Neo4jRepository,
    ) -> None:
        one, two = await _entry(graph, "one"), await _entry(graph, "two")
        one_claim = (await _apply(graph, "main", _add(one, "a day"))).applied[0].claim_fqn
        await _apply(graph, "main", _add(two, "an hour"))
        disputed = (await _apply(graph, "main", ClaimOp(
            op="change", entry_fqn=two, entry_hash_read="h1",
            claim_hash_read=await _hash(graph, "main", two),
            content=_content("an hour, says the config"), disputes=(Dispute(one_claim, "day vs hour"),),
        ))).applied[0]

        assert (await _read(graph, "main", one))[one].disputes
        assert not (await undo_claim_delta(graph, project_id=PID, delta_fqn=disputed.delta_fqn)).refused
        assert not (await _read(graph, "main", one))[one].disputes
        assert await _text(graph, "main", two) == "an hour"

    async def test_an_add_another_claim_relates_to_is_not_undone(self, graph: Neo4jRepository) -> None:
        old, new = await _entry(graph, "old"), await _entry(graph, "new")
        added = (await _apply(graph, "main", _add(old, "old"))).applied[0]
        await _apply(graph, "main", _add(new, "new", supersedes=(Supersession(added.claim_fqn, "c"),)))

        undo = await undo_claim_delta(graph, project_id=PID, delta_fqn=added.delta_fqn)
        assert undo.refused == UNDO_REFUSED_REFERENCED


class TestTheCodeOnALine:
    """``m.py`` holds ``f`` and ``g`` in the base; ``feat`` changed ``f`` and deleted ``g``.
    ``n.py`` holds ``h`` and ``feat`` did not touch it. ``dup`` is a name two modules use."""

    @pytest_asyncio.fixture
    async def code(self, graph: Neo4jRepository) -> Neo4jRepository:
        for layer in (PID, FEAT_OVERLAY):
            await graph.upsert_node("File", f"{layer}::file/ai-council/m.py", {
                "project_id": layer, "path": "ai-council/m.py", "name": "m.py",
            })
        await graph.upsert_node("File", f"{PID}::file/ai-council/n.py", {
            "project_id": PID, "path": "ai-council/n.py", "name": "n.py",
        })
        symbols = [
            (PID, "m.f", "f", "ai-council/m.py", "fp-base"),
            (PID, "m.g", "g", "ai-council/m.py", "fp-g"),
            (PID, "n.h", "h", "ai-council/n.py", "fp-h"),
            (PID, "n.dup", "dup", "ai-council/n.py", "fp-d1"),
            (PID, "m.dup", "dup", "ai-council/m.py", "fp-d2"),
            (FEAT_OVERLAY, "m.f", "f", "ai-council/m.py", "fp-feat"),
            (FEAT_OVERLAY, "m.dup", "dup", "ai-council/m.py", "fp-d2"),
        ]
        for layer, dotted, name, path, fingerprint in symbols:
            await graph.upsert_node("Function", f"{layer}::python_function/{dotted}", {
                "project_id": layer, "name": name, "file_path": path, "ast_fingerprint": fingerprint,
            })
        return graph

    async def test_a_symbol_reads_from_the_layer_that_holds_its_file(self, code: Neo4jRepository) -> None:
        wanted = ["python_function/m.f", "python_function/m.g", "python_function/n.h"]
        on_main = await fingerprints_on_line(
            code, project_id=PID, repo_id=REPO, branch="main", identities=wanted,
        )
        on_feat = await fingerprints_on_line(
            code, project_id=PID, repo_id=REPO, branch="feat", identities=wanted,
        )

        assert on_main == {
            "python_function/m.f": "fp-base", "python_function/m.g": "fp-g",
            "python_function/n.h": "fp-h",
        }
        assert on_feat == {"python_function/m.f": "fp-feat", "python_function/n.h": "fp-h"}, (
            "a function the branch deleted from a file it changed must read as absent"
        )

    async def test_a_symbol_without_a_stamp_is_present_and_unmeasured(self, code: Neo4jRepository) -> None:
        await code.upsert_node("Function", f"{PID}::python_function/n.old", {
            "project_id": PID, "name": "old", "file_path": "ai-council/n.py",
        })
        found = await fingerprints_on_line(
            code, project_id=PID, repo_id=REPO, branch="main", identities=["python_function/n.old"],
        )
        assert found == {"python_function/n.old": None}

    async def test_names_resolve_to_one_symbol_several_or_none(self, code: Neo4jRepository) -> None:
        resolution = await resolve_names_on_line(
            code, project_id=PID, repo_id=REPO, branch="feat", names=["f", "m.dup", "dup", "nope"],
        )
        assert dict(resolution.resolved) == {
            "f": "python_function/m.f", "m.dup": "python_function/m.dup",
        }, "one symbol in two layers is one identity"
        assert dict(resolution.ambiguous) == {
            "dup": ("python_function/m.dup", "python_function/n.dup"),
        }
        assert resolution.unresolved == ("nope",)

    async def test_a_check_compares_what_its_names_and_anchors_hold_on_the_line(
        self, code: Neo4jRepository,
    ) -> None:
        check = await code_check_on_line(
            code, project_id=PID, repo_id=REPO, branch="feat", commit="c9",
            text="`f` calls `g`, and `dup` is everywhere", anchors=["python_function/n.h"],
        )
        assert dict(check.fingerprints) == {
            "python_function/m.f": "fp-feat", "python_function/n.h": "fp-h",
        }
        assert check.unresolved_names == ("dup", "g"), "g is gone on feat; dup names two symbols"

    async def test_a_claim_checked_on_main_reads_as_other_code_on_the_branch_that_changed_it(
        self, code: Neo4jRepository,
    ) -> None:
        entry = await _entry(code, "a")
        check = await code_check_on_line(
            code, project_id=PID, repo_id=REPO, branch="main", commit="c1", text="`f` adds one",
        )
        await _apply(code, "main", ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(kind="code_description", check=check),
        ))

        labels = {}
        for branch in ("main", "feat"):
            seen = (await _read(code, branch, entry))[entry]
            assert seen.claim is not None
            line = await fingerprints_on_line(
                code, project_id=PID, repo_id=REPO, branch=branch,
                identities=list(seen.claim.check.fingerprints),
            )
            labels[branch] = label_for(seen, line)
        assert (labels["main"].kind, labels["main"].commit) == ("verified_on_code", "c1")
        assert labels["feat"].kind == "verified_on_other_code"
        assert labels["feat"].differs == ("python_function/m.f",)
