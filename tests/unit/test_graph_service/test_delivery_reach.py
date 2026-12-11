"""`linked_count: 0` cannot say whose problem it is, so the write operation says it.

Two entries both report zero links and need opposite repairs:

* the author gave **no anchors** — a missing field on a form, fixed by whoever wrote it;
* the author gave anchors and the guard **refused every one** — a pattern to narrow, fixed by
  reading which pattern matched how much.

Found by session 0d, and the reason it belongs to the operation rather than to a surface: the
pattern-inference helper and the "no anchors" warning were built inside `knowledge_tool.py`, so
they exist for MCP and for nothing else. Measured — `_infer_patterns_from_content` appears in
exactly one file in the repository. A person creating an entry through the UI fills in title and
body, never touches the anchor field (`CreateKnowledgeDialog` defaults it to `[]`, and the form
counts itself valid on title and body alone), and receives an entry no hook will ever deliver.

Nothing tells them. And the warning matters more there than in MCP: an agent reads its own tool
output and can fix the entry in the same turn; a person sees "saved" and leaves.

Every new surface would reopen the hole. A verdict returned by the operation cannot be forgotten
by a caller that renders what it is given.
"""
from __future__ import annotations

import pytest
from graph_service.domain.knowledge.delivery_report import (
    REACH_ALL_REFUSED,
    REACH_DELIVERABLE,
    REACH_UNANCHORED,
    _delivery_reach,
)


def test_no_anchors_is_its_own_verdict() -> None:
    """The case the UI produces by default, and the one nobody was told about."""
    assert _delivery_reach([], 0) == REACH_UNANCHORED
    assert _delivery_reach(None, 0) == REACH_UNANCHORED


def test_anchors_that_all_got_refused_are_a_different_verdict() -> None:
    """Same zero, different repair: here there IS something to narrow."""
    assert _delivery_reach(["servicer"], 0) == REACH_ALL_REFUSED


def test_the_two_zero_cases_do_not_collapse() -> None:
    """The whole point. If these ever compare equal the distinction is gone again."""
    assert _delivery_reach([], 0) != _delivery_reach(["servicer"], 0)


def test_a_bound_entry_says_so() -> None:
    assert _delivery_reach(["graph_service.domain.knowledge"], 2) == REACH_DELIVERABLE


def test_every_write_path_states_the_verdict() -> None:
    """Derived from the functions themselves, not from a list to keep in sync.

    Counting occurrences module-wide was the first attempt and it worked — it caught
    ``update_knowledge``, the path a REST caller reaches, still reporting only
    ``linked_count``. But a count is brittle against read paths that legitimately report
    ``linked_count`` without a verdict (the listing projection is one). So the subjects are the
    write functions, read off the module: a fourth one added later fails here by name.
    """

    from tests.knowledge_modules import knowledge_namespace, knowledge_road_dicts

    names = knowledge_namespace()
    writers = [
        name for name in names
        if name in {"create_knowledge", "update_knowledge", "store_knowledge_entry"}
        and callable(names.get(name))
    ]
    assert len(writers) >= 2, f"expected the write paths to be findable, got {writers}"

    reporting = 0
    for name in writers:
        # Each ANSWER on the writer's road, not its text: a writer cut into steps (RF-2.7) answers
        # from a step, and `create_knowledge` answers twice (a new entry, a found one) — a key in
        # one of the two said nothing about the other.
        for where, keys in knowledge_road_dicts(name):
            if "linked_count" not in keys:
                continue
            reporting += 1
            assert "delivery_reach" in keys, (
                f"{name} ({where}) reports linked_count without saying what it means — a caller "
                "cannot tell an unanchored entry from one whose anchors were all refused"
            )
    assert reporting >= len(writers), f"fewer answers reporting linked_count than writers: {reporting}"


class TestInferenceRunsForEveryCaller:
    """The rescue must belong to the operation, not to the surface that thought of it.

    ``_infer_patterns_from_content`` lived in ``mcp_server/tools/knowledge_tool.py`` and
    appeared in exactly one file in the repository, so an entry created through REST or the UI
    got no inference and no warning. It moved to ``ai_council_shared.pattern_inference`` and is
    called by the write operation, which every surface goes through.
    """

    def test_the_heuristic_is_no_longer_private_to_one_surface(self) -> None:
        from ai_council_shared.pattern_inference import infer_patterns_from_text

        found = infer_patterns_from_text(
            "Rebind is slow",
            "the fix lives in graph_service.domain.knowledge and KnowledgeRepository",
        )
        assert any("graph_service" in p for p in found)
        assert any("KnowledgeRepository" in p for p in found)

    def test_the_write_operation_calls_it(self) -> None:
        """Derived from the function, not from a note saying it should.

        If a refactor drops the call, entries created without anchors go silent again — and
        the only sign would be `delivery_reach: unanchored` on entries whose text clearly
        names code.
        """
        from tests.knowledge_modules import knowledge_road_calls

        # A CALL on the write's road, not the name in its text: the road also explains
        # `infer_patterns_from_text` in a comment, which stayed true with the call removed.
        assert knowledge_road_calls("create_knowledge", "infer_patterns_from_text"), (
            "the write path no longer guesses anchors — only MCP would rescue an entry again"
        )

    def test_a_guessed_anchor_is_declared_as_guessed(self) -> None:
        """An anchor the author did not write is one they should look at.

        Silent inference would be its own defect: the entry looks anchored, the author never
        chose those anchors, and nobody can tell which entries need review.
        """
        from tests.knowledge_modules import knowledge_road_source

        assert '"patterns_inferred"' in knowledge_road_source("create_knowledge")


class TestAReSeedRepairsInsteadOfSkipping:
    """A taken slot holding an anchorless draft is not a finished job.

    The historical seed wrote ``changed_files=[]`` for every unit, believing the working stand
    was gone. It is not — 41 forge clones carry full history, and one real merge in this
    project's own clone yields 17 files through ``git show --first-parent`` (0 without the
    flag). Sessions 0d and f2 measured the backlog: **380 of the 500 anchorless entries on this
    install are recoverable from exactly this key**.

    So the second seed run repairs. What makes that safe without asking whether a human edited
    the entry meanwhile is that it can only ADD: an entry with no anchors reaches no file, so
    filling them in cannot take delivery away, and nothing else about the entry is touched.
    """

    @pytest.mark.asyncio
    async def test_an_anchorless_draft_gets_anchors(self) -> None:
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge import anchoring as knowledge_anchoring

        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=[
            [{"affected_patterns": "[]"}],   # the draft has none
            [],                              # SET affected_patterns
            [{"idx": 0, "cnt": 1}],          # guard count
            [{"linked": 1}],                 # link — the existing edges go inside it (ADR-193)
            [],                              # store bindings
        ])

        linked = await knowledge_anchoring._anchor_an_orphaned_draft(
            repo, "proj", "proj::knowledge/note/x", ["services/api/main.py"],
        )

        assert linked >= 0
        written = [c for c in repo.query.await_args_list if "SET k.affected_patterns" in c.args[0]]
        assert written, "the draft's anchors were never written"

    @pytest.mark.asyncio
    async def test_calling_twice_repairs_once(self) -> None:
        """The guard, checked by USING it — the only form that catches a name mismatch.

        The first version of this test handed the fake a row keyed ``affected_patterns`` and
        asserted "no write call happened". It passed. Production returned the row keyed
        ``patterns`` (the Cypher said ``AS patterns``), so the read was always ``None``,
        ``_parse_tags(None)`` was ``[]``, and the guard could never fire: the function
        overwrote author-chosen anchors on EVERY call. Session 0d found it by running the
        function twice against a real graph — the second call must return 0 and returned 17.

        So the fake here answers the query the way the store does — from what the query asked
        for — and the assertion is behavioural: repair once, then leave it alone.
        """
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge import anchoring as knowledge_anchoring
        from graph_service.domain.knowledge import linking as knowledge_linking
        from graph_service.domain.knowledge import queries as knowledge_queries

        stored: dict[str, str] = {"affected_patterns": "[]"}

        async def query(cypher: str, **params: object) -> list[dict[str, object]]:
            if cypher in (
                knowledge_linking.LINK_DOCUMENTS_CYPHER, knowledge_linking.LINK_DOCUMENTS_NO_LITERAL_CYPHER,
                knowledge_queries.RELEASE_DOCUMENTS_CYPHER,
            ):
                # The statements that replace the entry's links answer with what it links now.
                return [{"linked": 1}]
            if cypher.startswith("MATCH (k:KnowledgeEntry {fqn:") and "RETURN" in cypher:
                # Neo4j keys a row by the RETURN alias, not by the property name.
                alias = cypher.split(" AS ", 1)[1].split('"', 1)[0].strip().rstrip(",")
                return [{alias: stored["affected_patterns"]}]
            if "SET k.affected_patterns" in cypher:
                stored["affected_patterns"] = str(params.get("patterns"))
                return []
            if "linked" in cypher:
                return [{"linked": 1}]
            return []

        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=query)

        await knowledge_anchoring._anchor_an_orphaned_draft(repo, "proj", "fqn", ["a/b.py"])
        await knowledge_anchoring._anchor_an_orphaned_draft(repo, "proj", "fqn", ["other/c.py"])

        # Counted, not inferred from the return value. The first version of this assertion
        # compared the returned link count and passed vacuously: with this fake the link path
        # yields 0 both times, so `second == 0` was true whether the guard fired or not.
        writes = [
            c for c in repo.query.await_args_list
            if "SET k.affected_patterns" in c.args[0]
        ]
        assert len(writes) == 1, (
            f"anchors were written {len(writes)} times for two calls — the guard is not "
            "firing, usually because the RETURN alias and the key read have drifted apart"
        )
        assert stored["affected_patterns"] != str(["other/c.py"]), (
            "the second call replaced the anchors written by the first"
        )

    def test_the_query_alias_matches_the_key_it_is_read_by(self) -> None:
        """The same defect stated structurally, so it fails even if the fake is generous.

        A row comes back keyed by the RETURN alias. Reading it by the property name works only
        while the two happen to be spelled the same, and nothing in the language enforces that.
        """
        import inspect

        from graph_service.domain.knowledge import anchoring as knowledge_anchoring

        src = inspect.getsource(knowledge_anchoring._anchor_an_orphaned_draft)
        assert 'AS affected_patterns' in src, "the alias must match the key read below it"
        assert 'rows[0].get("affected_patterns")' in src

    @pytest.mark.asyncio
    async def test_a_caller_with_no_files_changes_nothing(self) -> None:
        """The seed still cannot always find files; that stays a no-op, not an empty write."""
        from unittest.mock import AsyncMock

        from graph_service.domain.knowledge import anchoring as knowledge_anchoring

        repo = AsyncMock()
        repo.query = AsyncMock()

        assert await knowledge_anchoring._anchor_an_orphaned_draft(repo, "proj", "fqn", []) == 0
        assert await knowledge_anchoring._anchor_an_orphaned_draft(repo, "proj", "fqn", None) == 0
        repo.query.assert_not_called()
